"""MLflow tracking helpers shared by training, evaluation, export and backfill.

Naming conventions (one experiment and one registered model per architecture):

* Experiment ``FarmPulse-EfficientNet-B0`` -> registered model ``FarmPulse-efficientnet_b0``
* Experiment ``FarmPulse-DenseNet121``     -> registered model ``FarmPulse-densenet121``
* Experiment ``FarmPulse-Baseline-CNN``    -> registered model ``FarmPulse-baseline_cnn``
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Iterable, Mapping, Sequence

import mlflow
import torch

PROJECT_NAME = "FarmPulse"
TASK_NAME = "plant_disease_classification"
DATASET_NAME = "PlantVillage"

EXPERIMENT_NAMES = {
    "efficientnet_b0": "FarmPulse-EfficientNet-B0",
    "densenet121": "FarmPulse-DenseNet121",
    "baseline_cnn": "FarmPulse-Baseline-CNN",
}
ARCHITECTURE_LABELS = {
    "efficientnet_b0": "EfficientNet-B0",
    "densenet121": "DenseNet121",
    "baseline_cnn": "Baseline-CNN",
}


def mlflow_tracking_uri(project_root: Path) -> str:
    database_path = (project_root / "mlflow.db").resolve().as_posix()
    return f"sqlite:///{database_path}"


def registered_model_name(architecture: str) -> str:
    return f"{PROJECT_NAME}-{architecture}"


def experiment_type(architecture: str) -> str:
    return "baseline" if architecture == "baseline_cnn" else "deep_learning"


def set_architecture_experiment(architecture: str) -> str:
    """Select (and create if needed) the MLflow experiment of an architecture."""
    name = EXPERIMENT_NAMES.get(architecture, f"{PROJECT_NAME}-{architecture}")
    mlflow.set_experiment(name)
    client = mlflow.MlflowClient()
    experiment = client.get_experiment_by_name(name)
    for key, value in {
        "project": PROJECT_NAME,
        "task": TASK_NAME,
        "model_architecture": ARCHITECTURE_LABELS.get(architecture, architecture),
    }.items():
        if experiment.tags.get(key) != value:
            client.set_experiment_tag(experiment.experiment_id, key, value)
    return name


def run_tags(architecture: str, **extra: str) -> dict[str, str]:
    tags = {
        "project": PROJECT_NAME,
        "task": TASK_NAME,
        "framework": "PyTorch",
        "model_architecture": ARCHITECTURE_LABELS.get(architecture, architecture),
        "dataset": DATASET_NAME,
        "environment": "training",
        "export_format": "ONNX",
        "experiment_type": experiment_type(architecture),
    }
    tags.update(orchestration_tags())
    tags.update({key: str(value) for key, value in extra.items()})
    return tags


def orchestration_tags() -> dict[str, str]:
    """Tags linking an MLflow run to the Prefect flow run that launched it.

    Prefect flows in ``orchestration/mlops_flows.py`` pass these environment
    variables to the training/evaluation subprocesses.
    """
    tags = {}
    for key, env in (
        ("prefect_flow_run_id", "FARMPULSE_PREFECT_FLOW_RUN_ID"),
        ("prefect_flow_name", "FARMPULSE_PREFECT_FLOW_NAME"),
    ):
        value = os.environ.get(env)
        if value:
            tags[key] = value
    return tags


def dataset_version(processed_dir: Path) -> str:
    project_root = processed_dir.resolve().parent.parent
    digest = hashlib.sha256()
    dvc_metadata = project_root / "data" / "raw.dvc"
    if dvc_metadata.exists():
        digest.update(dvc_metadata.read_bytes())

    for name in ("classes.json", "train.csv", "val.csv", "test.csv"):
        manifest = processed_dir / name
        if not manifest.exists():
            raise FileNotFoundError(f"Required dataset manifest is missing: {manifest}")
        digest.update(name.encode("utf-8"))
        digest.update(manifest.read_bytes())

    return f"sha256:{digest.hexdigest()}"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def summary_metrics_from_report(report: Mapping, prefix: str) -> dict[str, float]:
    """Flatten a scikit-learn ``classification_report(output_dict=True)``.

    ``precision``/``recall``/``f1_score`` are macro averages; the ``weighted_*``
    metrics are support-weighted averages. Every value comes from the report.
    """
    macro = report["macro avg"]
    weighted = report["weighted avg"]
    return {
        f"{prefix}_accuracy": float(report["accuracy"]),
        f"{prefix}_precision": float(macro["precision"]),
        f"{prefix}_recall": float(macro["recall"]),
        f"{prefix}_f1_score": float(macro["f1-score"]),
        f"{prefix}_weighted_precision": float(weighted["precision"]),
        f"{prefix}_weighted_recall": float(weighted["recall"]),
        f"{prefix}_weighted_f1_score": float(weighted["f1-score"]),
    }


def classification_report_text(report: Mapping, classes: Sequence[str]) -> str:
    width = max(len(name) for name in [*classes, "weighted avg"])
    lines = [f"{'':<{width}}  precision    recall  f1-score   support", ""]
    for name in [*classes, "macro avg", "weighted avg"]:
        row = report[name]
        if name == "macro avg":
            lines.append("")
            lines.append(
                f"{'accuracy':<{width}}  {'':>9} {'':>9} {report['accuracy']:>9.4f}"
                f" {int(row['support']):>9}"
            )
        lines.append(
            f"{name:<{width}}  {row['precision']:>9.4f} {row['recall']:>9.4f}"
            f" {row['f1-score']:>9.4f} {int(row['support']):>9}"
        )
    return "\n".join(lines) + "\n"


def log_classification_artifacts(
    report: Mapping,
    matrix: Sequence[Sequence[int]],
    classes: Sequence[str],
    split: str,
    output_dir: Path,
) -> list[Path]:
    """Write and log the confusion matrix (JSON + PNG) and the classification report."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    report_json = output_dir / f"{split}_classification_report.json"
    report_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    report_txt = output_dir / f"{split}_classification_report.txt"
    report_txt.write_text(classification_report_text(report, classes), encoding="utf-8")
    matrix_json = output_dir / f"{split}_confusion_matrix.json"
    matrix_json.write_text(
        json.dumps({"classes": list(classes), "matrix": [list(row) for row in matrix]}, indent=2),
        encoding="utf-8",
    )
    written += [report_json, report_txt, matrix_json]

    figure = plot_confusion_matrix(matrix, classes, f"Confusion matrix ({split})")
    if figure is not None:
        matrix_png = output_dir / f"{split}_confusion_matrix.png"
        figure.savefig(matrix_png, dpi=120, bbox_inches="tight")
        _close(figure)
        written.append(matrix_png)

    for path in written:
        mlflow.log_artifact(str(path), artifact_path="evaluation")
    return written


def plot_confusion_matrix(matrix: Sequence[Sequence[int]], classes: Sequence[str], title: str):
    plt = _pyplot()
    if plt is None:
        return None
    size = max(6, len(classes) * 0.6)
    figure, axis = plt.subplots(figsize=(size, size))
    image = axis.imshow(matrix, cmap="Blues")
    figure.colorbar(image, ax=axis, fraction=0.046, pad=0.04)
    axis.set_xticks(range(len(classes)), labels=classes, rotation=90, fontsize=7)
    axis.set_yticks(range(len(classes)), labels=classes, fontsize=7)
    axis.set_xlabel("Predicted")
    axis.set_ylabel("True")
    axis.set_title(title)
    peak = max(max(row) for row in matrix) or 1
    for i, row in enumerate(matrix):
        for j, value in enumerate(row):
            if value:
                axis.text(
                    j, i, str(value), ha="center", va="center", fontsize=6,
                    color="white" if value > peak / 2 else "black",
                )
    return figure


def plot_training_curves(history: Mapping[str, Sequence[float]], title: str):
    """Plot per-epoch curves. ``history`` maps metric name -> values by epoch."""
    plt = _pyplot()
    available = {key: values for key, values in history.items() if values}
    if plt is None or not available:
        return None
    losses = {k: v for k, v in available.items() if "loss" in k}
    scores = {k: v for k, v in available.items() if "loss" not in k}
    panels = [group for group in (losses, scores) if group]
    figure, axes = plt.subplots(1, len(panels), figsize=(6 * len(panels), 4))
    axes = axes if len(panels) > 1 else [axes]
    for axis, group in zip(axes, panels):
        for name, values in group.items():
            axis.plot(range(1, len(values) + 1), values, marker="o", label=name)
        axis.set_xlabel("epoch")
        axis.grid(alpha=0.3)
        axis.legend()
    figure.suptitle(title)
    return figure


def log_training_curves(history: Mapping[str, Sequence[float]], title: str, output: Path) -> Path | None:
    figure = plot_training_curves(history, title)
    if figure is None:
        return None
    output.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output, dpi=120, bbox_inches="tight")
    _close(figure)
    mlflow.log_artifact(str(output), artifact_path="training")
    return output


def log_config_files(project_root: Path, names: Iterable[str] = ("params.yaml", "dvc.yaml", "dvc.lock")) -> None:
    for name in names:
        path = project_root / name
        if path.exists():
            mlflow.log_artifact(str(path), artifact_path="config")


def log_pytorch_model(model, architecture: str, data_version: str, image_size: int = 224):
    """Log the PyTorch model (signature + input example) in the active run."""
    input_example = torch.zeros(1, 3, image_size, image_size)
    with torch.no_grad():
        output_example = model(input_example)
    signature = mlflow.models.infer_signature(
        input_example.numpy(), output_example.numpy()
    )
    return mlflow.pytorch.log_model(
        model,
        name="model",
        tags={"architecture": architecture, "dataset_version": data_version},
        input_example=input_example.numpy(),
        signature=signature,
        serialization_format="pt2",
    )


def describe_model_version(
    registered_name: str,
    version: str,
    run_id: str | None,
    metrics: Mapping[str, float] | None = None,
    extra_tags: Mapping[str, str] | None = None,
) -> None:
    """Attach traceability tags and a description to a registry version."""
    client = mlflow.MlflowClient()
    tags: dict[str, str] = {}
    if run_id:
        tags["training_run_id"] = run_id
    for key, value in (metrics or {}).items():
        tags[key] = f"{float(value):.6f}"
    tags.update({key: str(value) for key, value in (extra_tags or {}).items()})
    for key, value in tags.items():
        client.set_model_version_tag(registered_name, version, key, value)

    lines = [f"{registered_name} version {version}."]
    if run_id:
        lines.append(f"Training run: {run_id}.")
    if metrics:
        lines.append(
            "Metrics: "
            + ", ".join(f"{key}={float(value):.4f}" for key, value in sorted(metrics.items()))
            + "."
        )
    client.update_model_version(registered_name, version, description=" ".join(lines))


def describe_registered_model(architecture: str) -> None:
    client = mlflow.MlflowClient()
    name = registered_model_name(architecture)
    label = ARCHITECTURE_LABELS.get(architecture, architecture)
    client.update_registered_model(
        name,
        description=(
            f"{label} classifier for {DATASET_NAME} plant disease detection "
            f"(15 classes, 224x224 RGB, PyTorch, exported to ONNX for the FarmPulse API). "
            f"Experiment: {EXPERIMENT_NAMES.get(architecture, name)}."
        ),
    )
    for key, value in {
        "project": PROJECT_NAME,
        "task": TASK_NAME,
        "framework": "PyTorch",
        "model_architecture": label,
        "dataset": DATASET_NAME,
        "export_format": "ONNX",
    }.items():
        client.set_registered_model_tag(name, key, value)


def register_pytorch_model(
    model,
    architecture: str,
    data_version: str,
    image_size: int = 224,
    metrics: Mapping[str, float] | None = None,
) -> str:
    """Log the model in the active run and register it as a new Staging version."""
    model_info = log_pytorch_model(model, architecture, data_version, image_size)
    registered_name = registered_model_name(architecture)
    version = mlflow.register_model(model_info.model_uri, registered_name)
    client = mlflow.MlflowClient()
    describe_registered_model(architecture)
    run = mlflow.active_run()
    describe_model_version(
        registered_name,
        str(version.version),
        run.info.run_id if run else None,
        metrics,
        {"dataset_version": data_version, "stage": "Staging"},
    )
    client.set_registered_model_alias(
        registered_name, "staging", str(version.version)
    )
    return f"{registered_name}/versions/{version.version}"


def _pyplot():
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:  # pragma: no cover - plots are optional
        return None
    return plt


def _close(figure) -> None:
    plt = _pyplot()
    if plt is not None:
        plt.close(figure)
