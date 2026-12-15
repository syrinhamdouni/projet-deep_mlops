from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import torch

from src.models.model import checkpoint_architecture, create_model_for_architecture
from src.utils.tracking import file_sha256, mlflow_tracking_uri, registered_model_name


def export(
    checkpoint: Path, output: Path, opset: int = 17, mlflow_uri: str | None = None
) -> None:
    payload = torch.load(checkpoint, map_location="cpu", weights_only=False)
    classes = payload["classes"]
    architecture = checkpoint_architecture(payload, checkpoint)
    model = create_model_for_architecture(
        architecture,
        len(classes),
        pretrained=False,
        dropout=payload.get("dropout", 0.3),
    )
    model.load_state_dict(payload["state_dict"])
    model.eval()
    dummy = torch.randn(1, 3, payload.get("image_size", 224), payload.get("image_size", 224))
    torch.onnx.export(
        model, dummy, output, input_names=["image"], output_names=["logits"],
        dynamic_axes={"image": {0: "batch"}, "logits": {0: "batch"}}, opset_version=opset,
    )
    metadata = {
        "architecture": architecture,
        "classes": classes,
        "image_size": payload.get("image_size", 224),
        "training_class_distribution": payload.get("training_class_distribution"),
        "checkpoint_sha256": file_sha256(checkpoint),
        "onnx_sha256": file_sha256(output),
    }
    run_id = payload.get("mlflow_run_id")
    if run_id:
        metadata["mlflow_run_id"] = run_id
    registry = _registry_info(architecture, run_id, mlflow_uri, checkpoint)
    metadata.update(registry)
    metadata_path = output.with_suffix(".json")
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    if registry.get("mlflow_run_id"):
        _log_onnx_to_run(registry["mlflow_run_id"], output, metadata_path)


def _registry_info(
    architecture: str, run_id: str | None, mlflow_uri: str | None, checkpoint: Path
) -> dict:
    """Find the registry version produced by the checkpoint's training run."""
    if not run_id:
        return {}
    try:
        import mlflow

        mlflow.set_tracking_uri(
            mlflow_uri or mlflow_tracking_uri(checkpoint.resolve().parent.parent)
        )
        client = mlflow.MlflowClient()
        client.get_run(run_id)
        name = registered_model_name(architecture)
        versions = [
            version
            for version in client.search_model_versions(f"name='{name}'")
            if version.run_id == run_id
        ]
    except Exception as exc:  # tracking store unavailable: export still succeeds
        print(f"MLflow lookup skipped: {exc}")
        return {}
    info = {"mlflow_run_id": run_id}
    if versions:
        latest = max(versions, key=lambda version: int(version.version))
        info["registered_model"] = name
        info["model_version"] = str(latest.version)
    return info


def _log_onnx_to_run(run_id: str, output: Path, metadata_path: Path) -> None:
    import mlflow

    with mlflow.start_run(run_id=run_id):
        mlflow.log_artifact(str(output), artifact_path="onnx")
        external_data = output.with_name(output.name + ".data")
        if external_data.exists():
            mlflow.log_artifact(str(external_data), artifact_path="onnx")
        mlflow.log_artifact(str(metadata_path), artifact_path="onnx")
        mlflow.set_tag("onnx_sha256", file_sha256(output))


def main() -> None:
    # torch.onnx prints emoji progress messages; on Windows a redirected stdout
    # (DVC, Prefect subprocess) defaults to cp1252 and the export would crash.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", type=Path, default=Path("models/best.pt"))
    parser.add_argument("--output", type=Path, default=Path("models/model.onnx"))
    parser.add_argument("--mlflow-uri")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    export(args.checkpoint, args.output, mlflow_uri=args.mlflow_uri)


if __name__ == "__main__":
    main()
