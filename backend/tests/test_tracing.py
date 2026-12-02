import io
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import mlflow
import numpy as np
import pytest
import torch
from PIL import Image

from backend.app.inference import InferenceEngine
from backend.app.tracing import is_mlflow_tracing_enabled, tracing_span


class _FakeOnnxSession:
    def run(self, _output_names, _inputs):
        return [np.array([[0.1, 2.5, 0.3]], dtype=np.float32)]


def _fake_gradcam(_input_tensor: torch.Tensor, _class_index: int) -> torch.Tensor:
    return torch.ones((1, 7, 7), dtype=torch.float32)


def _make_synthetic_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 12), color=(34, 139, 34)).save(buf, format="PNG")
    return buf.getvalue()


class _FakeSpan:
    def __init__(
        self,
        name: str,
        span_type: str,
        attributes: dict[str, Any] | None,
        parent_name: str | None,
    ) -> None:
        self.name = name
        self.span_type = span_type
        self.attributes: dict[str, Any] = dict(attributes or {})
        self.parent_name = parent_name

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = value

    def set_attributes(self, attributes: dict[str, Any]) -> None:
        self.attributes.update(attributes)


def _build_mock_engine(tmp_path: Path) -> InferenceEngine:
    engine = InferenceEngine(
        tmp_path / "missing.onnx",
        tmp_path / "missing.json",
        tmp_path / "missing.pt",
    )
    engine.classes = ["Pepper_healthy", "Tomato_healthy", "Potato_healthy"]
    engine.image_size = 16
    engine.architecture = "efficientnet_b0"
    engine.session = _FakeOnnxSession()
    engine.gradcam = _fake_gradcam
    return engine


def test_tracing_disabled_by_default_and_never_calls_start_span(
    tmp_path: Path, monkeypatch
):
    monkeypatch.delenv("MLFLOW_TRACING_ENABLED", raising=False)
    assert is_mlflow_tracing_enabled() is False

    start_span_calls: list[str] = []

    @contextmanager
    def _fail_if_called(*args, **kwargs):
        start_span_calls.append(kwargs.get("name", "unknown"))
        raise AssertionError("mlflow.start_span must not be called when tracing is disabled")
        yield  # pragma: no cover

    monkeypatch.setattr(mlflow, "start_span", _fail_if_called)

    engine = _build_mock_engine(tmp_path)
    predictions, gradcam_base64 = engine.predict(_make_synthetic_png_bytes(), top_k=2)

    assert start_span_calls == []
    assert predictions[0]["label"] == "Tomato_healthy"
    assert len(predictions) == 2
    assert gradcam_base64


def test_tracing_enabled_emits_expected_parent_child_spans_and_safe_metadata(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("MLFLOW_TRACING_ENABLED", "true")
    assert is_mlflow_tracing_enabled() is True

    recorded_spans: list[_FakeSpan] = []
    active_stack: list[_FakeSpan] = []

    @contextmanager
    def _mock_start_span(
        name: str = "span",
        span_type: str = "UNKNOWN",
        attributes: dict[str, Any] | None = None,
    ):
        parent_name = active_stack[-1].name if active_stack else None
        span = _FakeSpan(
            name=name,
            span_type=span_type,
            attributes=attributes,
            parent_name=parent_name,
        )
        recorded_spans.append(span)
        active_stack.append(span)
        try:
            yield span
        finally:
            active_stack.pop()

    monkeypatch.setattr(mlflow, "start_span", _mock_start_span)

    engine = _build_mock_engine(tmp_path)
    predictions, gradcam_base64 = None, ""

    with tracing_span(
        name="prediction",
        span_type="CHAIN",
        attributes={
            "model_version": "onnx-1",
            "architecture": engine.architecture,
            "image_size": engine.image_size,
        },
    ) as root_span:
        predictions, gradcam_base64 = engine.predict(_make_synthetic_png_bytes(), top_k=2)
        with tracing_span(
            name="prediction_response",
            span_type="UNKNOWN",
            attributes={
                "predicted_class": str(predictions[0]["label"]),
                "confidence": float(predictions[0]["confidence"]),
                "top_k": len(predictions),
                "model_version": "onnx-1",
            },
        ) as resp_span:
            resp_span.set_attribute("gradcam_generated", bool(gradcam_base64))
        root_span.set_attribute("predicted_class", str(predictions[0]["label"]))

    assert [s.name for s in recorded_spans] == [
        "prediction",
        "image_preprocessing",
        "onnx_inference",
        "gradcam_generation",
        "prediction_response",
    ]

    assert recorded_spans[0].parent_name is None
    for child in recorded_spans[1:]:
        assert child.parent_name == "prediction"

    serialized = json.dumps([s.attributes for s in recorded_spans])
    assert gradcam_base64 not in serialized

    prep_span = recorded_spans[1]
    assert prep_span.attributes["original_width"] == 16
    assert prep_span.attributes["original_height"] == 12
    assert "duration_ms" in prep_span.attributes

    onnx_span = recorded_spans[2]
    assert onnx_span.attributes["top_label"] == "Tomato_healthy"
    assert "duration_ms" in onnx_span.attributes

    gradcam_span = recorded_spans[3]
    assert gradcam_span.attributes["overlay_width"] == 16
    assert gradcam_span.attributes["overlay_height"] == 12
    assert "base64_length" not in gradcam_span.attributes
    assert "duration_ms" in gradcam_span.attributes


def test_predict_preserves_invalid_image_error_when_tracing_disabled(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("MLFLOW_TRACING_ENABLED", "false")
    engine = _build_mock_engine(tmp_path)

    with pytest.raises(ValueError, match="Uploaded file is not a valid image"):
        engine.predict(b"not-an-image")


def _load_main_with_mocks(monkeypatch, tmp_path: Path):
    import importlib
    import sys
    from types import SimpleNamespace

    mock_engine = _build_mock_engine(tmp_path)
    recorded_monitor_calls: list[tuple[str, float, float]] = []
    recorded_monitor_errors: list[str] = []

    class _MockEngineFactory:
        def __new__(cls, *_args, **_kwargs):
            return mock_engine

    class _MockMonitorFactory:
        def __init__(self, *_args, **_kwargs):
            pass

        def record(
            self,
            label: str,
            confidence: float,
            latency_ms: float,
            input_brightness: float | None = None,
        ) -> None:
            recorded_monitor_calls.append((label, confidence, latency_ms))

        def record_error(self, error_type: str) -> None:
            recorded_monitor_errors.append(error_type)

        def snapshot(self) -> dict[str, Any]:
            return {"prediction_count": len(recorded_monitor_calls)}

    monkeypatch.setattr("backend.app.inference.InferenceEngine", _MockEngineFactory)
    monkeypatch.setattr("backend.app.monitoring.PredictionMonitor", _MockMonitorFactory)
    sys.modules.pop("backend.app.main", None)
    main_module = importlib.import_module("backend.app.main")
    return SimpleNamespace(
        module=main_module,
        engine=mock_engine,
        monitor_calls=recorded_monitor_calls,
        monitor_errors=recorded_monitor_errors,
    )


def test_predict_endpoint_tracing_disabled_makes_no_start_span_calls(
    tmp_path: Path, monkeypatch
):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("MLFLOW_TRACING_ENABLED", "false")
    env = _load_main_with_mocks(monkeypatch, tmp_path)

    @contextmanager
    def _fail_if_called(*_args, **_kwargs):
        raise AssertionError("mlflow.start_span must not be called when tracing is disabled")
        yield  # pragma: no cover

    monkeypatch.setattr(mlflow, "start_span", _fail_if_called)

    client = TestClient(env.module.app)
    response = client.post(
        "/predict",
        files={"file": ("leaf.png", _make_synthetic_png_bytes(), "image/png")},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["predicted_class"] == "Tomato_healthy"
    assert body["gradcam_base64"]
    assert len(env.monitor_calls) == 1


def test_predict_endpoint_tracing_enabled_creates_nested_spans_and_handles_invalid_image(
    tmp_path: Path, monkeypatch
):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("MLFLOW_TRACING_ENABLED", "true")
    env = _load_main_with_mocks(monkeypatch, tmp_path)

    recorded_spans: list[_FakeSpan] = []
    active_stack: list[_FakeSpan] = []

    @contextmanager
    def _mock_start_span(
        name: str = "span",
        span_type: str = "UNKNOWN",
        attributes: dict[str, Any] | None = None,
    ):
        parent_name = active_stack[-1].name if active_stack else None
        span = _FakeSpan(
            name=name,
            span_type=span_type,
            attributes=attributes,
            parent_name=parent_name,
        )
        recorded_spans.append(span)
        active_stack.append(span)
        try:
            yield span
        finally:
            active_stack.pop()

    monkeypatch.setattr(mlflow, "start_span", _mock_start_span)

    client = TestClient(env.module.app)
    ok_response = client.post(
        "/predict",
        files={"file": ("leaf.png", _make_synthetic_png_bytes(), "image/png")},
    )

    assert ok_response.status_code == 200
    body = ok_response.json()
    assert body["predicted_class"] == "Tomato_healthy"
    assert [s.name for s in recorded_spans] == [
        "prediction",
        "image_preprocessing",
        "onnx_inference",
        "gradcam_generation",
        "prediction_response",
    ]
    assert recorded_spans[0].parent_name is None
    for child in recorded_spans[1:]:
        assert child.parent_name == "prediction"

    root_attrs = recorded_spans[0].attributes
    assert "image_bytes_length" not in root_attrs
    serialized = json.dumps([s.attributes for s in recorded_spans])
    assert body["gradcam_base64"] not in serialized

    recorded_spans.clear()
    bad_payload = b"raw-secret-image-bytes"
    bad_response = client.post(
        "/predict",
        files={"file": ("bad.png", bad_payload, "image/png")},
    )

    assert bad_response.status_code == 400
    assert bad_response.json()["detail"] == "Uploaded file is not a valid image"
    assert env.monitor_errors == ["invalid_image"]
    assert [s.name for s in recorded_spans] == ["prediction", "image_preprocessing"]
    assert recorded_spans[0].attributes.get("error_type") == "ValueError"
    bad_serialized = json.dumps([s.attributes for s in recorded_spans])
    assert "raw-secret-image-bytes" not in bad_serialized
