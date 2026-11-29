import asyncio
from io import BytesIO

import pytest
from backend.app.main import engine, health, monitoring_metrics, predict, prediction_monitor
from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers


def test_health_contract():
    response = asyncio.run(health())
    assert response.status in {"ok", "degraded"}
    assert response.model_version


def test_accepts_image_with_generic_content_type(monkeypatch):
    monkeypatch.setattr(engine, "session", object())
    monkeypatch.setattr(
        engine,
        "predict",
        lambda image_bytes: (
            [{"label": "Tomato_healthy", "confidence": 0.95}],
            "cG5n",
        ),
    )
    monkeypatch.setattr(prediction_monitor, "record", lambda *args: None)
    upload = UploadFile(
        BytesIO(b"image bytes"),
        filename="plant.jpg",
        headers=Headers({"content-type": "application/octet-stream"}),
    )

    response = asyncio.run(predict(upload))

    assert response.predicted_class == "Tomato_healthy"
    assert response.confidence == 0.95
    assert response.gradcam_base64 == "cG5n"


def test_rejects_invalid_image_bytes(monkeypatch):
    monkeypatch.setattr(engine, "session", object())

    def reject_invalid_image(_image_bytes):
        raise ValueError("Uploaded file is not a valid image")

    monkeypatch.setattr(engine, "predict", reject_invalid_image)
    upload = UploadFile(
        BytesIO(b"not an image"),
        filename="sample.jpg",
        headers=Headers({"content-type": "application/octet-stream"}),
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(predict(upload))

    assert error.value.status_code == 400
    assert error.value.detail == "Uploaded file is not a valid image"


def test_monitoring_endpoint_reports_empty_state():
    response = asyncio.run(monitoring_metrics())
    assert response["prediction_count"] >= 0


def test_prediction_latency_is_non_negative(monkeypatch):
    monkeypatch.setattr(engine, "session", object())
    monkeypatch.setattr(
        engine,
        "predict",
        lambda image_bytes: (
            [{"label": "Tomato_healthy", "confidence": 0.95}],
            "cG5n",
        ),
    )
    monkeypatch.setattr(prediction_monitor, "record", lambda *args: None)

    upload = UploadFile(
        BytesIO(b"image bytes"),
        filename="plant.jpg",
        headers=Headers({"content-type": "image/png"}),
    )

    response = asyncio.run(predict(upload))

    assert response.latency_ms >= 0
    assert isinstance(response.latency_ms, float)
