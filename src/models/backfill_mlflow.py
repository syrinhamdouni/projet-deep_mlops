"""Consolidate the existing FarmPulse trainings into per-model MLflow experiments.

The 10-epoch trainings were tracked before the experiment/tag conventions of
``src.utils.tracking`` existed: they live in the ``Default`` experiment and their
held-out test evaluation is in separate runs. Retraining would take hours on CPU
(DenseNet121 took 21.5 h), so this script builds, for each architecture, one
consolidated run in its own experiment using only values that were really recorded:

* per-epoch metrics copied from the original training run (same steps and timestamps);
* validation/test metrics read from the evaluation JSON files written by
  ``src.models.evaluate`` (their accuracy/F1 are checked against the MLflow
  evaluation runs before anything is logged);
* the existing checkpoint (its SHA-256 is checked against the checkpoint artifact
  of the original training run), logged as an MLflow PyTorch model;
* the ONNX export, its metadata and the DVC/params configuration.

Nothing is retrained, no metric is computed from scratch, and no new registry
version is created: the existing registry versions only receive descriptions and
traceability tags. Metrics that were never recorded (e.g. ``train_accuracy`` and
``val_loss`` for the old runs) are listed in the ``missing_metrics`` tag.

The script is idempotent: an architecture that already has a consolidated run
for the same source run is skipped.

Usage::

    python -m src.models.backfill_mlflow            # all architectures
    python -m src.models.backfill_mlflow --dry-run  # checks only
"""

from __future__ import annotations

import argparse
import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import mlflow
import torch
from mlflow.entities import Metric

from src.models.model import create_model_for_architecture
from src.utils.tracking import (
    DATASET_NAME,
    EXPERIMENT_NAMES,
    describe_model_version,
    describe_registered_model,
    file_sha256,
    log_classification_artifacts,
    log_config_files,
    log_pytorch_model,
    log_training_curves,
    mlflow_tracking_uri,
    registered_model_name,
    run_tags,
    set_architecture_experiment,
    summary_metrics_from_report,
)

# Metric names of the legacy training runs -> names used by the current code.
LEGACY_METRIC_NAMES = {
    "train_loss": "train_loss",
    "accuracy": "val_accuracy",
    "f1_weighted": "val_f1_weighted",
    "training_time_seconds": "training_time_seconds",
}
EXPECTED_EPOCH_METRICS = ("train_loss", "train_accuracy", "val_loss", "val_accuracy")


@dataclass
class Source:
    architecture: str
    training_run_id: str
    test_evaluation_run_id: str
    checkpoint: str
    checkpoint_artifact: str
    test_metrics: str
    registry_version: str
    val_metrics: str | None = None
    onnx: str | None = None
    hyperparameters: dict = field(default_factory=dict)


SOURCES = [
    Source(
        architecture="efficientnet_b0",
        training_run_id="938ebc3d0b054ed48f7598d54e67d0ad",
        test_evaluation_run_id="68c764c24957436ca323e3b1dc880cc9",
        checkpoint="models/best.pt",
        checkpoint_artifact="best.pt",
        val_metrics="models/val_metrics.json",
        test_metrics="models/test_metrics.json",
        onnx="models/model.onnx",
        registry_version="1",
        hyperparameters={"optimizer": "AdamW", "loss_function": "CrossEntropyLoss"},
    ),
    Source(
        architecture="densenet121",
        training_run_id="3edb5da886484c7ba27593ee0bac968f",
        test_evaluation_run_id="b13575530e2e4f7495b7ff7943b8e68c",
        checkpoint="models/densenet121_best.pt",
        checkpoint_artifact="densenet121_best.pt",
        val_metrics="models/densenet121_val_metrics.json",
        test_metrics="models/densenet121_test_metrics.json",
        onnx="models/densenet121.onnx",
        registry_version="1",
    ),
    Source(
        architecture="baseline_cnn",
        training_run_id="04dccef43dd0400ba9cea295f7a7ff3b",
        test_evaluation_run_id="ce4b800369a94cdaabb3b16f10c0044b",
        checkpoint="models/baseline.pt",
        checkpoint_artifact="baseline.pt",
        test_metrics="models/baseline_cnn_test_metrics.json",
        registry_version="1",
        hyperparameters={"dropout": 0.0, "weight_decay": 0.0},
    ),
]


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(f"Consistency check failed: {message}")


def verify(source: Source, root: Path, client: mlflow.MlflowClient) -> dict:
    """Check that the local files are exactly the ones tracked in MLflow."""
    training = client.get_run(source.training_run_id)
    artifact = Path(
        mlflow.artifacts.download_artifacts(
            run_id=source.training_run_id, artifact_path=source.checkpoint_artifact
        )
    )
    checkpoint = root / source.checkpoint
    _check(
        file_sha256(checkpoint) == file_sha256(artifact),
        f"{checkpoint} differs from the checkpoint logged in run {source.training_run_id}",
    )
    test = json.loads((root / source.test_metrics).read_text(encoding="utf-8"))
    evaluation = client.get_run(source.test_evaluation_run_id).data.metrics
    for key in ("accuracy", "f1_weighted"):
        _check(
            abs(evaluation[key] - test[key]) < 1e-12,
            f"{source.test_metrics} {key} != MLflow run {source.test_evaluation_run_id}",
        )
    val = None
    if source.val_metrics:
        val = json.loads((root / source.val_metrics).read_text(encoding="utf-8"))
    payload = torch.load(checkpoint, map_location="cpu", weights_only=False)
    return {"training": training, "test": test, "val": val, "payload": payload}


def consolidate(source: Source, root: Path, dry_run: bool = False) -> str | None:
    client = mlflow.MlflowClient()
    checked = verify(source, root, client)
    training, test, val, payload = (
        checked["training"], checked["test"], checked["val"], checked["payload"],
    )
    experiment_name = EXPERIMENT_NAMES[source.architecture]
    print(f"[{source.architecture}] checks passed -> {experiment_name}")
    if dry_run:
        return None

    set_architecture_experiment(source.architecture)
    experiment = client.get_experiment_by_name(experiment_name)
    existing = client.search_runs(
        [experiment.experiment_id],
        f"tags.source_run_id = '{source.training_run_id}'",
    )
    if existing:
        print(f"[{source.architecture}] already consolidated in run {existing[0].info.run_id}")
        return existing[0].info.run_id

    classes = payload["classes"]
    image_size = int(payload.get("image_size", 224))
    legacy = training.data.params
    test_summary = summary_metrics_from_report(test["classification_report"], "test")

    history: dict[str, list[Metric]] = {}
    for legacy_key, key in LEGACY_METRIC_NAMES.items():
        points = client.get_metric_history(source.training_run_id, legacy_key)
        history[key] = [Metric(key, p.value, p.timestamp, p.step) for p in points]
    per_epoch = {key: points for key, points in history.items() if len(points) > 1}
    missing = [key for key in EXPECTED_EPOCH_METRICS if key not in per_epoch]

    params = {
        "model_name": source.architecture,
        "architecture": source.architecture,
        "epochs": legacy.get("epochs"),
        "batch_size": legacy.get("batch_size"),
        "learning_rate": legacy.get("learning_rate"),
        "optimizer": legacy.get("optimizer"),
        "loss_function": legacy.get("loss_function"),
        "dropout": legacy.get("dropout"),
        "image_size": legacy.get("image_size", image_size),
        "weight_decay": legacy.get("weight_decay"),
        "pretrained": legacy.get("pretrained"),
        "dataset_name": DATASET_NAME,
        "dataset_version": legacy.get("dataset_version"),
        "number_of_classes": len(classes),
        "random_seed": legacy.get("seed"),
        "device": legacy.get("device"),
    }
    # Values the legacy run did not log but that are fixed in the training code.
    for key, value in source.hyperparameters.items():
        if params.get(key) is None:
            params[key] = value
    params = {key: value for key, value in params.items() if value is not None}

    note = (
        f"Consolidated view of training run {source.training_run_id} "
        f"({training.info.run_name}, experiment Default) and of its test evaluation run "
        f"{source.test_evaluation_run_id}. Per-epoch metrics are copied from the training "
        f"run; test metrics come from {source.test_metrics}; the model is the checkpoint "
        f"{source.checkpoint} (SHA-256 verified against the training-run artifact). "
        f"No retraining was performed. Not recorded at training time: "
        f"{', '.join(missing) or 'none'}."
    )
    tags = run_tags(
        source.architecture,
        training_status="completed",
        model_version=source.registry_version,
        registered_model=f"{registered_model_name(source.architecture)}/versions/{source.registry_version}",
        source_run_id=source.training_run_id,
        source_test_evaluation_run_id=source.test_evaluation_run_id,
        backfilled="true",
        missing_metrics=",".join(missing) or "none",
        checkpoint_sha256=file_sha256(root / source.checkpoint),
    )
    tags["mlflow.note.content"] = note

    run_name = f"{source.architecture}-training-10ep"
    with mlflow.start_run(run_name=run_name, tags=tags) as run:
        run_id = run.info.run_id
        mlflow.log_params(params)
        metrics = [point for points in history.values() for point in points]
        for start in range(0, len(metrics), 500):
            client.log_batch(run_id, metrics=metrics[start:start + 500])
        if val is not None:
            mlflow.log_metrics(
                {
                    "best_val_accuracy": val["accuracy"],
                    "best_val_f1_weighted": val["f1_weighted"],
                    **summary_metrics_from_report(val["classification_report"], "val"),
                }
            )
        mlflow.log_metrics(test_summary)

        scratch = Path(tempfile.mkdtemp(prefix=f"farmpulse-backfill-{source.architecture}-"))
        if per_epoch:
            log_training_curves(
                {key: [p.value for p in sorted(points, key=lambda p: p.step)]
                 for key, points in per_epoch.items() if key != "training_time_seconds"},
                f"{source.architecture} training curves (recorded metrics)",
                scratch / "training_curves.png",
            )
        log_classification_artifacts(
            test["classification_report"], test["confusion_matrix"], classes, "test", scratch
        )
        mlflow.log_artifact(str(root / source.test_metrics), artifact_path="evaluation")
        if val is not None:
            log_classification_artifacts(
                val["classification_report"], val["confusion_matrix"], classes, "val", scratch
            )
            mlflow.log_artifact(str(root / source.val_metrics), artifact_path="evaluation")

        onnx_sha = None
        if source.onnx:
            onnx_path = root / source.onnx
            onnx_sha = file_sha256(onnx_path)
            for path in (
                onnx_path,
                onnx_path.with_name(onnx_path.name + ".data"),
                onnx_path.with_suffix(".json"),
            ):
                if path.exists():
                    mlflow.log_artifact(str(path), artifact_path="onnx")
            mlflow.set_tag("onnx_sha256", onnx_sha)
        classes_file = root / "data" / "processed" / "classes.json"
        if classes_file.exists():
            mlflow.log_artifact(str(classes_file), artifact_path="config")
        log_config_files(root)

        model = create_model_for_architecture(
            source.architecture, len(classes), pretrained=False,
            dropout=float(payload.get("dropout", 0.3)),
        )
        model.load_state_dict(payload["state_dict"])
        log_pytorch_model(
            model.eval(), source.architecture, legacy.get("dataset_version", ""), image_size
        )

    registered = registered_model_name(source.architecture)
    describe_registered_model(source.architecture)
    extra = {
        "consolidated_run_id": run_id,
        "test_evaluation_run_id": source.test_evaluation_run_id,
        "checkpoint_sha256": tags["checkpoint_sha256"],
        "experiment": experiment_name,
    }
    if onnx_sha:
        extra["onnx_sha256"] = onnx_sha
    describe_model_version(
        registered,
        source.registry_version,
        source.training_run_id,
        {
            "test_accuracy": test_summary["test_accuracy"],
            "test_f1_score": test_summary["test_f1_score"],
            "test_weighted_f1_score": test_summary["test_weighted_f1_score"],
        },
        extra,
    )
    client.set_tag(source.training_run_id, "consolidated_run_id", run_id)
    print(f"[{source.architecture}] consolidated run {run_id}")
    return run_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--architecture", choices=[s.architecture for s in SOURCES], action="append"
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    root = args.project_root.resolve()
    mlflow.set_tracking_uri(mlflow_tracking_uri(root))
    for source in SOURCES:
        if args.architecture and source.architecture not in args.architecture:
            continue
        consolidate(source, root, args.dry_run)


if __name__ == "__main__":
    main()
