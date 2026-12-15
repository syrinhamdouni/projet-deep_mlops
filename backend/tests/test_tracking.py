import json

from backend.app.inference import InferenceEngine
from src.utils.tracking import (
    EXPERIMENT_NAMES,
    registered_model_name,
    run_tags,
    summary_metrics_from_report,
)


def _report():
    return {
        "a": {"precision": 1.0, "recall": 0.5, "f1-score": 2 / 3, "support": 2},
        "b": {"precision": 0.5, "recall": 1.0, "f1-score": 2 / 3, "support": 1},
        "accuracy": 2 / 3,
        "macro avg": {"precision": 0.75, "recall": 0.75, "f1-score": 2 / 3, "support": 3},
        "weighted avg": {"precision": 5 / 6, "recall": 2 / 3, "f1-score": 2 / 3, "support": 3},
    }


def test_summary_metrics_use_report_values_and_split_prefix():
    metrics = summary_metrics_from_report(_report(), "test")
    assert metrics == {
        "test_accuracy": 2 / 3,
        "test_precision": 0.75,
        "test_recall": 0.75,
        "test_f1_score": 2 / 3,
        "test_weighted_precision": 5 / 6,
        "test_weighted_recall": 2 / 3,
        "test_weighted_f1_score": 2 / 3,
    }


def test_experiment_and_registry_names_are_distinct_per_architecture():
    assert EXPERIMENT_NAMES["efficientnet_b0"] == "FarmPulse-EfficientNet-B0"
    assert EXPERIMENT_NAMES["densenet121"] == "FarmPulse-DenseNet121"
    assert registered_model_name("efficientnet_b0") == "FarmPulse-efficientnet_b0"
    assert registered_model_name("densenet121") == "FarmPulse-densenet121"


def test_run_tags_describe_the_training_run():
    tags = run_tags("densenet121", training_status="completed")
    assert tags["project"] == "FarmPulse"
    assert tags["task"] == "plant_disease_classification"
    assert tags["framework"] == "PyTorch"
    assert tags["model_architecture"] == "DenseNet121"
    assert tags["dataset"] == "PlantVillage"
    assert tags["export_format"] == "ONNX"
    assert tags["experiment_type"] == "deep_learning"
    assert tags["training_status"] == "completed"
    assert run_tags("baseline_cnn")["experiment_type"] == "baseline"


def test_api_model_version_comes_from_registry_metadata(tmp_path, monkeypatch):
    metadata = tmp_path / "model.json"
    metadata.write_text(
        json.dumps(
            {
                "architecture": "efficientnet_b0",
                "classes": ["a", "b"],
                "registered_model": "FarmPulse-efficientnet_b0",
                "model_version": "3",
                "mlflow_run_id": "abc",
            }
        ),
        encoding="utf-8",
    )
    model = tmp_path / "model.onnx"
    model.write_bytes(b"")

    import onnxruntime

    monkeypatch.setattr(onnxruntime, "InferenceSession", lambda *a, **kw: object())
    monkeypatch.setattr(InferenceEngine, "_load_gradcam_model", lambda self: None)
    engine = InferenceEngine(model, metadata, tmp_path / "best.pt")
    assert engine.model_version == "FarmPulse-efficientnet_b0/v3"
    assert engine.mlflow_run_id == "abc"


def test_api_model_version_falls_back_without_registry_metadata(tmp_path):
    engine = InferenceEngine(tmp_path / "missing.onnx", tmp_path / "missing.json", tmp_path / "x.pt")
    assert engine.model_version == "onnx-1"
