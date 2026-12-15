from __future__ import annotations

import io
import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from PIL import Image, ImageStat
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from google.auth.exceptions import GoogleAuthError, TransportError
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.id_token import verify_firebase_token
from starlette.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from backend.app.inference import InferenceEngine
from backend.app.monitoring import PredictionMonitor
from backend.app.schemas import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    PredictionResponse,
)
from backend.app.tracing import tracing_span

ROOT = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)
FIREBASE_PROJECT_ID = os.getenv("FIREBASE_PROJECT_ID", "farmpulse-45a83")
engine = InferenceEngine(
    ROOT / "models/model.onnx",
    ROOT / "models/model.json",
    ROOT / "models/best.pt",
)
prediction_monitor = PredictionMonitor(
    engine.training_class_distribution,
    os.getenv(
        "FARMPULSE_MONITORING_DB",
        str(ROOT / "backend" / "monitoring.db"),
    ),
)
# Inference runs in a worker thread so /health and /metrics stay responsive during a
# prediction. Grad-CAM keeps activations/gradients on a shared object, so predictions
# are serialised with a lock to keep each heatmap tied to its own image.
_inference_lock = threading.Lock()


def _predict_serialised(image_bytes: bytes):
    with _inference_lock:
        return engine.predict(image_bytes)


app = FastAPI(title="FarmPulse Plant Disease API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:5173"],
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_methods=["*"],
    allow_headers=["*"],
)


async def require_firebase_user(
    authorization: str | None = Header(default=None),
) -> dict:
    if not authorization:
        raise HTTPException(status_code=401, detail="Firebase sign-in is required.")

    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token:
        raise HTTPException(status_code=401, detail="Invalid Firebase authorization.")

    try:
        return await run_in_threadpool(
            verify_firebase_token,
            token,
            GoogleAuthRequest(),
            audience=FIREBASE_PROJECT_ID,
        )
    except TransportError as exc:
        raise HTTPException(
            status_code=503, detail="Could not verify Firebase sign-in."
        ) from exc
    except (GoogleAuthError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Firebase token is invalid or expired.") from exc


@app.get("/health", response_model=HealthResponse)
async def health(response: Response) -> HealthResponse:
    if not engine.loaded:
        response.status_code = 503
    return HealthResponse(
        status="ok" if engine.loaded else "degraded",
        model_loaded=engine.loaded,
        device="cpu",
        model_version=engine.model_version,
    )


@app.get("/model/metadata")
async def metadata() -> dict:
    return {
        "architecture": engine.architecture,
        "classes": engine.classes,
        "model_version": engine.model_version,
        "mlflow_run_id": engine.mlflow_run_id,
    }


@app.get("/monitoring/metrics")
async def monitoring_metrics() -> dict:
    return prediction_monitor.snapshot()


@app.get("/metrics", include_in_schema=False)
async def prometheus_metrics() -> PlainTextResponse:
    return PlainTextResponse(
        prediction_monitor.prometheus_metrics(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@app.get("/weather/current")
async def current_weather(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    _user: dict = Depends(require_firebase_user),
) -> dict:
    if not math.isfinite(lat) or not math.isfinite(lon):
        raise HTTPException(
            status_code=422,
            detail="Latitude and longitude must be finite numbers.",
        )

    api_key = os.getenv("OPENWEATHER_API_KEY")
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="Weather service is not configured on the API server.",
        )

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                "https://api.openweathermap.org/data/2.5/weather",
                params={
                    "lat": lat,
                    "lon": lon,
                    "appid": api_key,
                    "units": "metric",
                    "lang": "fr",
                },
            )
    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail="Weather provider request timed out.",
        ) from None
    except httpx.RequestError:
        logger.warning("Weather provider request failed")
        raise HTTPException(
            status_code=502,
            detail="Weather provider is unavailable.",
        ) from None

    if response.status_code != 200:
        logger.warning("Weather provider returned HTTP %s", response.status_code)
        raise HTTPException(
            status_code=502,
            detail="Weather provider returned an error.",
        )

    try:
        payload = response.json()
    except ValueError:
        raise HTTPException(
            status_code=502,
            detail="Weather provider returned invalid JSON.",
        ) from None

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=502,
            detail="Weather provider returned invalid data.",
        )

    return payload


@app.post("/chat", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    _user: dict = Depends(require_firebase_user),
) -> ChatResponse:
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise HTTPException(
            status_code=503, detail="Chatbot is not configured on the API server."
        )

    messages = [
        {
            "role": "system",
            "content": (
                "Tu es Farmy, un assistant expert en agriculture biologique. "
                "Réponds de manière concise."
            ),
        },
        *(message.model_dump() for message in request.messages),
    ]
    try:
        async with httpx.AsyncClient(timeout=45) as client:
            response = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": "openai/gpt-oss-20b",
                    "messages": messages,
                    "temperature": 0.7,
                    "max_tokens": 1024,
                },
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="Groq request timed out.") from exc
    except httpx.RequestError as exc:
        logger.warning("Could not reach Groq: %s", exc)
        raise HTTPException(status_code=502, detail="Could not reach Groq.") from exc

    if response.status_code == 429:
        raise HTTPException(status_code=429, detail="Groq rate limit reached.")
    if response.is_error:
        logger.warning("Groq returned HTTP %s", response.status_code)
        raise HTTPException(
            status_code=502,
            detail="Groq rejected the request. Check the server key and model.",
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="Groq returned invalid JSON.") from exc

    choices = payload.get("choices") if isinstance(payload, dict) else None
    first_choice = choices[0] if isinstance(choices, list) and choices else None
    message = first_choice.get("message") if isinstance(first_choice, dict) else None
    reply = message.get("content") if isinstance(message, dict) else None
    if not isinstance(reply, str) or not reply.strip():
        raise HTTPException(status_code=502, detail="Groq returned an empty response.")

    return ChatResponse(reply=reply.strip())


@app.post("/predict", response_model=PredictionResponse)
async def predict(file: UploadFile = File(...)) -> PredictionResponse:
    if not engine.loaded:
        raise HTTPException(status_code=503, detail="Model is not loaded; export models/model.onnx first")
    image_bytes = await file.read()
    started = time.perf_counter()
    with tracing_span(
        name="prediction",
        span_type="CHAIN",
        attributes={
            "model_version": engine.model_version,
            "architecture": engine.architecture,
            "image_size": engine.image_size,
            "content_type": file.content_type or "unknown",
        },
    ) as root_span:
        try:
            predictions, gradcam_base64 = await run_in_threadpool(
                _predict_serialised, image_bytes
            )
        except ValueError as exc:
            root_span.set_attribute("error_type", type(exc).__name__)
            prediction_monitor.record_error("invalid_image")
            logger.warning(
                json.dumps(
                    {
                        "event": "prediction_failed",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "error_type": type(exc).__name__,
                        "reason": "invalid_image",
                    }
                )
            )
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            root_span.set_attribute("error_type", type(exc).__name__)
            prediction_monitor.record_error(type(exc).__name__)
            logger.error(
                json.dumps(
                    {
                        "event": "prediction_failed",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "error_type": type(exc).__name__,
                    }
                )
            )
            raise

        with tracing_span(
            name="prediction_response",
            span_type="UNKNOWN",
            attributes={
                "predicted_class": str(predictions[0]["label"]),
                "confidence": float(predictions[0]["confidence"]),
                "top_k": len(predictions),
                "model_version": engine.model_version,
            },
        ) as response_span:
            latency = (time.perf_counter() - started) * 1000
            with Image.open(io.BytesIO(image_bytes)) as image:
                with image.convert("RGB") as rgb_image:
                    brightness = sum(ImageStat.Stat(rgb_image).mean) / (3 * 255)
            prediction_monitor.record(
                str(predictions[0]["label"]),
                float(predictions[0]["confidence"]),
                latency,
                brightness,
            )
            logger.info(
                json.dumps(
                    {
                        "event": "prediction_succeeded",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "predicted_class": str(predictions[0]["label"]),
                        "confidence": float(predictions[0]["confidence"]),
                        "latency_ms": round(latency, 3),
                        "model_version": engine.model_version,
                    }
                )
            )
            response = PredictionResponse(
                predicted_class=str(predictions[0]["label"]),
                confidence=float(predictions[0]["confidence"]),
                top_predictions=predictions,
                latency_ms=latency,
                model_version=engine.model_version,
                gradcam_base64=gradcam_base64,
            )
            response_span.set_attribute("latency_ms", round(latency, 3))
            response_span.set_attribute("gradcam_generated", bool(gradcam_base64))
            root_span.set_attribute("predicted_class", response.predicted_class)
            root_span.set_attribute("confidence", response.confidence)
            root_span.set_attribute("latency_ms", round(latency, 3))
            return response
