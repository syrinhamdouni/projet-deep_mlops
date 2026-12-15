import asyncio
from io import BytesIO

import pytest
from backend.app.main import engine, health, monitoring_metrics, predict, prediction_monitor
from fastapi import HTTPException, Response, UploadFile
from PIL import Image
from starlette.datastructures import Headers


def _image_bytes():
    buffer = BytesIO()
    Image.new("RGB", (8, 8), color=(34, 139, 34)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_health_contract():
    status = Response()
    health_response = asyncio.run(health(status))
    assert status.status_code == (200 if engine.loaded else 503)
    assert health_response.status in {"ok", "degraded"}
    assert health_response.model_version


def test_health_returns_service_unavailable_without_model(monkeypatch):
    monkeypatch.setattr(engine, "session", None)
    status = Response()

    health_response = asyncio.run(health(status))

    assert status.status_code == 503
    assert health_response.status == "degraded"
    assert health_response.model_loaded is False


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
        BytesIO(_image_bytes()),
        filename="plant.jpg",
        headers=Headers({"content-type": "application/octet-stream"}),
    )

    response = asyncio.run(predict(upload))

    assert response.predicted_class == "Tomato_healthy"
    assert response.confidence == 0.95
    assert response.gradcam_base64 == "cG5n"


def test_rejects_invalid_image_bytes(monkeypatch, caplog):
    monkeypatch.setattr(engine, "session", object())
    recorded_errors = []
    monkeypatch.setattr(prediction_monitor, "record_error", recorded_errors.append)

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
    assert recorded_errors == ["invalid_image"]
    assert '"event": "prediction_failed"' in caplog.text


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
        BytesIO(_image_bytes()),
        filename="plant.jpg",
        headers=Headers({"content-type": "image/png"}),
    )

    response = asyncio.run(predict(upload))

    assert response.latency_ms >= 0
    assert isinstance(response.latency_ms, float)


def test_prometheus_endpoint_returns_metrics_text():
    from backend.app.main import prometheus_metrics

    response = asyncio.run(prometheus_metrics())

    assert response.media_type.startswith("text/plain")
    assert "farmpulse_predictions_total" in response.body.decode()


def test_health_stays_responsive_during_prediction(monkeypatch):
    """Inference runs in a worker thread: the event loop keeps serving /health."""
    import time

    monkeypatch.setattr(engine, "session", object())

    def slow_predict(image_bytes):
        time.sleep(0.5)
        return [{"label": "Tomato_healthy", "confidence": 0.9}], "cG5n"

    monkeypatch.setattr(engine, "predict", slow_predict)
    monkeypatch.setattr(prediction_monitor, "record", lambda *args: None)

    async def scenario():
        upload = UploadFile(
            BytesIO(_image_bytes()),
            filename="plant.png",
            headers=Headers({"content-type": "image/png"}),
        )
        prediction = asyncio.create_task(predict(upload))
        await asyncio.sleep(0.05)
        started = time.perf_counter()
        status = Response()
        await health(status)
        health_seconds = time.perf_counter() - started
        assert not prediction.done()
        return health_seconds, await prediction

    health_seconds, response = asyncio.run(scenario())

    assert health_seconds < 0.2
    assert response.predicted_class == "Tomato_healthy"
