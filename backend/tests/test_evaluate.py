from contextlib import nullcontext
import json
from pathlib import Path

import pytest
import torch

import src.models.evaluate as evaluation


class FakeModel:
    def load_state_dict(self, state_dict):
        pass

    def eval(self):
        return self

    def __call__(self, images):
        return torch.tensor([
            [2.0, 0.0],
            [0.0, 2.0],
        ])


def configure_fake_evaluation(monkeypatch, mlflow_calls=None):
    payload = {
        "classes": ["healthy", "diseased"],
        "state_dict": {},
        "architecture": "baseline_cnn",
    }

    monkeypatch.setattr(evaluation.torch, "load", lambda *a, **kw: payload)
    monkeypatch.setattr(
        evaluation, "checkpoint_architecture",
        lambda payload, checkpoint: "baseline_cnn",
    )
    monkeypatch.setattr(
        evaluation, "create_model_for_architecture",
        lambda *a, **kw: FakeModel(),
    )
    monkeypatch.setattr(
        evaluation, "ManifestDataset", lambda *a, **kw: object()
    )
    monkeypatch.setattr(
        evaluation, "DataLoader",
        lambda *a, **kw: [
            (torch.zeros(2, 3, 32, 32), torch.tensor([0, 1]))
        ],
    )
    monkeypatch.setattr(
        evaluation, "dataset_version",
        lambda processed_dir: "test-dataset-version",
    )
    monkeypatch.setattr(evaluation.mlflow, "set_tracking_uri", lambda uri: None)
    monkeypatch.setattr(
        evaluation, "set_architecture_experiment", lambda architecture: architecture
    )
    monkeypatch.setattr(
        evaluation.mlflow, "start_run",
        lambda **kwargs: nullcontext(),
    )

    if mlflow_calls is None:
        mlflow_calls = {
            "params": [],
            "metrics": [],
            "artifacts": [],
        }

    monkeypatch.setattr(
        evaluation.mlflow, "log_params",
        lambda value: mlflow_calls["params"].append(value),
    )
    monkeypatch.setattr(
        evaluation.mlflow, "log_metrics",
        lambda value: mlflow_calls["metrics"].append(value),
    )
    monkeypatch.setattr(
        evaluation.mlflow, "log_artifact",
        lambda value, **kwargs: mlflow_calls["artifacts"].append(value),
    )

    return mlflow_calls


def test_evaluate_rejects_invalid_split(tmp_path):
    with pytest.raises(ValueError, match="split must be"):
        evaluation.evaluate(
            checkpoint=tmp_path / "fake.pt",
            processed_dir=tmp_path,
            output_dir=tmp_path / "output",
            split="invalid",
        )


def test_evaluate_computes_metrics_and_saves_json(monkeypatch, tmp_path):
    configure_fake_evaluation(monkeypatch)

    output_dir = tmp_path / "output"
    metrics = evaluation.evaluate(
        checkpoint=tmp_path / "fake.pt",
        processed_dir=tmp_path,
        output_dir=output_dir,
        split="test",
    )

    assert metrics["accuracy"] == 1.0
    assert metrics["f1_weighted"] == 1.0
    assert metrics["confusion_matrix"] == [[1, 0], [0, 1]]

    output_file = output_dir / "baseline_cnn_test_metrics.json"
    assert output_file.exists()

    saved_metrics = json.loads(output_file.read_text(encoding="utf-8"))
    assert saved_metrics["accuracy"] == 1.0


def test_evaluate_logs_metrics_to_mlflow(monkeypatch, tmp_path):
    calls = configure_fake_evaluation(monkeypatch)

    evaluation.evaluate(
        checkpoint=tmp_path / "fake.pt",
        processed_dir=tmp_path,
        output_dir=tmp_path / "output",
        split="test",
    )

    assert len(calls["params"]) == 1
    assert calls["params"][0]["architecture"] == "baseline_cnn"
    assert calls["params"][0]["split"] == "test"
    assert calls["params"][0]["dataset_version"] == "test-dataset-version"

    assert len(calls["metrics"]) == 1
    assert calls["metrics"][0]["accuracy"] == 1.0
    assert calls["metrics"][0]["f1_weighted"] == 1.0
    for name in (
        "test_accuracy", "test_precision", "test_recall", "test_f1_score",
        "test_weighted_precision", "test_weighted_recall", "test_weighted_f1_score",
    ):
        assert calls["metrics"][0][name] == 1.0
    logged = {Path(str(path)).name for path in calls["artifacts"]}
    assert "baseline_cnn_test_metrics.json" in logged
    assert {
        "test_classification_report.json",
        "test_classification_report.txt",
        "test_confusion_matrix.json",
    } <= logged
