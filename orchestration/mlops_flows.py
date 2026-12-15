"""FarmPulse MLOps flows for Prefect.

Every flow wraps an operation that already exists in the project:

* DVC stages and data manifests (``dvc.yaml``, ``data/raw.dvc``, ``data/processed``);
* the training, evaluation and ONNX export scripts in ``src/models``;
* the FastAPI service (``/health``, ``/model/metadata``, ``/monitoring/metrics``);
* Prometheus alerts and the MLflow Model Registry.

Flows that launch ``src.models`` scripts pass the Prefect flow-run id to the
subprocess (``FARMPULSE_PREFECT_FLOW_RUN_ID``). ``src.utils.tracking`` writes it
as the ``prefect_flow_run_id`` tag of the MLflow run, and the flow publishes the
MLflow run link as a Prefect artifact: each Prefect run is linked to its MLflow run.

Only the standard library, PyYAML and Prefect are imported at module level, so
the module imports in the lightweight CI orchestration job. MLflow, PyTorch and
onnxruntime are imported inside the tasks that need them.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml
from prefect import flow, get_run_logger, task
from prefect.artifacts import create_markdown_artifact, create_table_artifact
from prefect.runtime import flow_run

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ARCHITECTURES = {
    "efficientnet_b0": {
        "checkpoint": "models/best.pt",
        "dvc_train_stage": "train",
        "experiment": "FarmPulse-EfficientNet-B0",
    },
    "densenet121": {
        "checkpoint": "models/densenet121_best.pt",
        "dvc_train_stage": "train_densenet",
        "experiment": "FarmPulse-DenseNet121",
    },
    "baseline_cnn": {
        "checkpoint": "models/baseline.pt",
        "dvc_train_stage": "train_baseline",
        "experiment": "FarmPulse-Baseline-CNN",
    },
}
DEFAULT_API_URLS = {
    "development": "http://127.0.0.1:8000",
    "staging": "http://127.0.0.1:8001",
    "production": "http://127.0.0.1:8002",
}
MLFLOW_UI = os.environ.get("FARMPULSE_MLFLOW_UI", "http://127.0.0.1:5000")


def _root(project_dir: str | None) -> Path:
    return Path(project_dir).resolve() if project_dir else PROJECT_ROOT


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _mlflow_uri(root: Path) -> str:
    return f"sqlite:///{(root / 'mlflow.db').resolve().as_posix()}"


def _artifact_key(name: str) -> str:
    return name.lower().replace("_", "-")


# --------------------------------------------------------------------------- #
# Shared tasks
# --------------------------------------------------------------------------- #


@task(name="Run project command", task_run_name="run: {label}", retries=0)
def run_project_command(
    command: list[str], label: str, project_dir: str | None = None, timeout_seconds: int = 7200
) -> dict:
    """Run a project command, stream its output to the Prefect logs, fail on non-zero exit."""
    logger = get_run_logger()
    root = _root(project_dir)
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "MLFLOW_DISABLE_AGENT_HINT": "1",
        "FARMPULSE_PREFECT_FLOW_RUN_ID": str(flow_run.get_id() or ""),
        "FARMPULSE_PREFECT_FLOW_NAME": str(flow_run.get_flow_name() or ""),
    }
    logger.info("Running in %s: %s", root, " ".join(command))
    started = time.perf_counter()
    completed = subprocess.run(
        command, cwd=root, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout_seconds,
    )
    duration = time.perf_counter() - started
    for line in completed.stdout.splitlines()[-60:]:
        logger.info("| %s", line)
    for line in completed.stderr.splitlines()[-40:]:
        if "warning" not in line.lower():
            logger.info("! %s", line)
    if completed.returncode != 0:
        raise RuntimeError(
            f"{label} failed with exit code {completed.returncode} after {duration:.1f}s: "
            f"{completed.stderr.strip().splitlines()[-1] if completed.stderr.strip() else 'no stderr'}"
        )
    logger.info("%s completed in %.1fs", label, duration)
    return {"label": label, "exit_code": 0, "duration_seconds": round(duration, 1),
            "stdout_tail": completed.stdout[-2000:]}


@task(name="HTTP GET JSON", task_run_name="GET {url}", retries=2, retry_delay_seconds=10)
def http_get_json(url: str, timeout: float = 15.0) -> dict:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
            status = response.status
    except urllib.error.HTTPError as exc:
        body = json.loads(exc.read().decode("utf-8") or "{}")
        status = exc.code
    return {"url": url, "status": status, "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "body": body}


@task(name="Find MLflow runs of this flow run", retries=2, retry_delay_seconds=5)
def find_mlflow_runs(project_dir: str | None, mlflow_uri: str | None = None) -> list[dict]:
    """Return the MLflow runs tagged with the current Prefect flow-run id."""
    import mlflow

    root = _root(project_dir)
    mlflow.set_tracking_uri(mlflow_uri or _mlflow_uri(root))
    client = mlflow.MlflowClient()
    flow_run_id = str(flow_run.get_id())
    experiments = [e.experiment_id for e in client.search_experiments()]
    found = []
    for key in ("prefect_flow_run_id", "evaluation_prefect_flow_run_id"):
        for run in client.search_runs(experiments, f"tags.{key} = '{flow_run_id}'"):
            found.append(
                {
                    "run_id": run.info.run_id,
                    "run_name": run.info.run_name,
                    "experiment_id": run.info.experiment_id,
                    "status": run.info.status,
                    "link": f"{MLFLOW_UI}/#/experiments/{run.info.experiment_id}/runs/{run.info.run_id}",
                    "metrics": {k: round(v, 4) for k, v in sorted(run.data.metrics.items())
                                if k.startswith(("test_", "val_accuracy", "best_val", "train_loss"))},
                }
            )
    return found


def _publish_mlflow_links(runs: list[dict], key: str) -> None:
    logger = get_run_logger()
    if not runs:
        logger.warning("No MLflow run is tagged with this Prefect flow run.")
        return
    lines = ["| MLflow run | Status | Key metrics |", "|---|---|---|"]
    for run in runs:
        metrics = ", ".join(f"{k}={v}" for k, v in list(run["metrics"].items())[:6])
        lines.append(f"| [{run['run_name']}]({run['link']}) | {run['status']} | {metrics} |")
        logger.info("MLflow run %s (%s): %s", run["run_id"], run["run_name"], run["link"])
    create_markdown_artifact(key=key, markdown="\n".join(lines),
                             description="MLflow runs created or updated by this flow run")


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #


@task(name="Check DVC raw-data pointer", retries=1, retry_delay_seconds=5)
def check_raw_data_pointer(project_dir: str | None) -> dict:
    root = _root(project_dir)
    pointer = yaml.safe_load((root / "data" / "raw.dvc").read_text(encoding="utf-8"))
    out = pointer["outs"][0]
    raw_dir = root / "data" / "raw"
    if not raw_dir.is_dir():
        raise FileNotFoundError(f"{raw_dir} is missing: run `dvc pull data/raw`")
    files = sum(1 for path in raw_dir.rglob("*") if path.is_file())
    result = {"expected_files": out["nfiles"], "workspace_files": files,
              "md5": out["md5"], "size_bytes": out["size"]}
    if files != out["nfiles"]:
        raise ValueError(f"data/raw has {files} files, data/raw.dvc expects {out['nfiles']}")
    return result


@task(name="Validate processed manifests", retries=0)
def validate_processed_manifests(project_dir: str | None) -> dict:
    root = _root(project_dir)
    processed = root / "data" / "processed"
    classes = json.loads((processed / "classes.json").read_text(encoding="utf-8"))
    splits: dict[str, list[dict]] = {}
    for split in ("train", "val", "test"):
        with (processed / f"{split}.csv").open(encoding="utf-8", newline="") as file:
            splits[split] = list(csv.DictReader(file))
    problems: list[str] = []
    paths = {split: {row["path"] for row in rows} for split, rows in splits.items()}
    for a, b in (("train", "val"), ("train", "test"), ("val", "test")):
        overlap = len(paths[a] & paths[b])
        if overlap:
            problems.append(f"{overlap} images shared by {a} and {b}")
    missing = 0
    bad_labels = 0
    per_class = {name: {"train": 0, "val": 0, "test": 0} for name in classes}
    for split, rows in splits.items():
        for row in rows:
            label = int(row["label"])
            if not 0 <= label < len(classes) or classes[label] != row["class_name"]:
                bad_labels += 1
                continue
            per_class[row["class_name"]][split] += 1
            if not Path(row["path"]).is_file():
                missing += 1
    if missing:
        problems.append(f"{missing} manifest paths do not exist on this machine")
    if bad_labels:
        problems.append(f"{bad_labels} rows with an inconsistent label/class_name")
    return {
        "classes": len(classes),
        "rows": {split: len(rows) for split, rows in splits.items()},
        "per_class": per_class,
        "problems": problems,
    }


@task(name="DVC pipeline status", retries=1, retry_delay_seconds=10)
def dvc_pipeline_status(project_dir: str | None) -> dict:
    root = _root(project_dir)
    completed = subprocess.run(
        [sys.executable, "-m", "dvc", "status", "--json"], cwd=root,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=900,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"dvc status failed: {completed.stderr.strip()[-500:]}")
    status = json.loads(completed.stdout or "{}")
    return {"up_to_date": not status, "changed_stages": sorted(status)}


@flow(
    name="FarmPulse Data Validation",
    description="Checks data/raw against data/raw.dvc and validates the train/val/test manifests.",
    log_prints=True,
)
def farmpulse_data_validation(project_dir: str | None = None) -> dict:
    logger = get_run_logger()
    raw = check_raw_data_pointer(project_dir)
    manifests = validate_processed_manifests(project_dir)
    logger.info("Raw data: %s files (md5 %s)", raw["workspace_files"], raw["md5"])
    logger.info("Manifests: %s", manifests["rows"])
    create_table_artifact(
        key="farmpulse-data-class-distribution",
        table=[{"class": name, **counts} for name, counts in manifests["per_class"].items()],
        description=f"Images per class and split ({manifests['classes']} classes)",
    )
    if manifests["problems"]:
        raise ValueError("Data validation failed: " + "; ".join(manifests["problems"]))
    return {"status": "VALID", "raw": raw, "rows": manifests["rows"]}


@flow(
    name="FarmPulse Data Preparation",
    description="Runs the DVC `prepare` stage (stratified train/val/test manifests).",
)
def farmpulse_data_preparation(project_dir: str | None = None) -> dict:
    root = _root(project_dir)
    result = run_project_command(
        [sys.executable, "-m", "dvc", "repro", "--single-item", "prepare"],
        "dvc repro prepare", str(root),
    )
    validation = validate_processed_manifests(str(root))
    if validation["problems"]:
        raise ValueError("Prepared manifests are invalid: " + "; ".join(validation["problems"]))
    return {"status": "PREPARED", "rows": validation["rows"], "duration_seconds": result["duration_seconds"]}


# --------------------------------------------------------------------------- #
# Model lifecycle
# --------------------------------------------------------------------------- #


@flow(
    name="FarmPulse Model Training",
    description=(
        "Trains one architecture with src.models.train / src.models.baseline and tracks it in "
        "MLflow. Dry-run unless execute=True. Mode 'candidate' writes to a separate model "
        "directory; mode 'dvc' runs the DVC stage and replaces the workspace checkpoint."
    ),
    timeout_seconds=36 * 3600,
)
def farmpulse_model_training(
    architecture: str = "efficientnet_b0",
    epochs: int = 1,
    execute: bool = False,
    mode: str = "candidate",
    processed_dir: str = "data/processed",
    model_dir: str | None = None,
    mlflow_uri: str | None = None,
    project_dir: str | None = None,
) -> dict:
    logger = get_run_logger()
    if architecture not in ARCHITECTURES:
        raise ValueError(f"Unknown architecture {architecture!r}; expected {sorted(ARCHITECTURES)}")
    if mode not in {"candidate", "dvc"}:
        raise ValueError("mode must be 'candidate' or 'dvc'")
    if epochs < 1:
        raise ValueError("epochs must be >= 1")
    root = _root(project_dir)
    stage = ARCHITECTURES[architecture]["dvc_train_stage"]
    if not execute:
        plan = run_project_command(
            [sys.executable, "-m", "dvc", "repro", "--dry", "--single-item", stage],
            f"dvc repro --dry {stage}", str(root),
        )
        logger.info("Dry run only: set execute=True to train %s for %s epoch(s).", architecture, epochs)
        return {"status": "DRY_RUN", "stage": stage, "plan": plan["stdout_tail"]}

    if mode == "dvc":
        params = root / "params.yaml"
        original = params.read_text(encoding="utf-8")
        data = yaml.safe_load(original)
        data["training"]["epochs"] = epochs
        params.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        try:
            result = run_project_command(
                [sys.executable, "-m", "dvc", "repro", "--single-item", stage],
                f"dvc repro {stage}", str(root), 36 * 3600,
            )
        finally:
            params.write_text(original, encoding="utf-8")
            logger.info("params.yaml restored.")
    else:
        output_dir = Path(model_dir) if model_dir else root / "models" / "candidates" / str(flow_run.get_id())
        output_dir.mkdir(parents=True, exist_ok=True)
        if architecture == "baseline_cnn":
            command = [sys.executable, "-m", "src.models.baseline", "--processed-dir", processed_dir,
                       "--model-dir", str(output_dir), "--epochs", str(epochs)]
        else:
            command = [sys.executable, "-m", "src.models.train", "--architecture", architecture,
                       "--processed-dir", processed_dir, "--model-dir", str(output_dir),
                       "--epochs", str(epochs)]
            if mlflow_uri:
                command += ["--mlflow-uri", mlflow_uri]
        result = run_project_command(command, f"train {architecture}", str(root), 36 * 3600)
    runs = find_mlflow_runs(str(root), mlflow_uri)
    _publish_mlflow_links(runs, f"farmpulse-training-{_artifact_key(architecture)}")
    return {"status": "TRAINED", "architecture": architecture, "epochs": epochs, "mode": mode,
            "duration_seconds": result["duration_seconds"], "mlflow_runs": runs}


@flow(
    name="FarmPulse Model Evaluation",
    description="Evaluates a checkpoint on a held-out split with src.models.evaluate and logs it to MLflow.",
    timeout_seconds=4 * 3600,
)
def farmpulse_model_evaluation(
    architecture: str = "efficientnet_b0",
    split: str = "test",
    checkpoint: str | None = None,
    mlflow_uri: str | None = None,
    project_dir: str | None = None,
) -> dict:
    if split not in {"train", "val", "test"}:
        raise ValueError("split must be train, val or test")
    if architecture not in ARCHITECTURES:
        raise ValueError(f"Unknown architecture {architecture!r}")
    root = _root(project_dir)
    checkpoint_path = root / (checkpoint or ARCHITECTURES[architecture]["checkpoint"])
    if not checkpoint_path.is_file():
        raise FileNotFoundError(f"Checkpoint not found: {checkpoint_path} (dvc pull it first)")
    output_dir = Path(tempfile.mkdtemp(prefix="farmpulse-prefect-eval-"))
    command = [sys.executable, "-m", "src.models.evaluate", "--checkpoint", str(checkpoint_path),
               "--split", split, "--output-dir", str(output_dir)]
    if mlflow_uri:
        command += ["--mlflow-uri", mlflow_uri]
    run_project_command(command, f"evaluate {architecture} on {split}", str(root), 4 * 3600)
    metrics_file = next(output_dir.glob("*_metrics.json"))
    metrics = json.loads(metrics_file.read_text(encoding="utf-8"))
    report = metrics["classification_report"]
    summary = {
        "accuracy": round(metrics["accuracy"], 4),
        "f1_weighted": round(metrics["f1_weighted"], 4),
        "macro_precision": round(report["macro avg"]["precision"], 4),
        "macro_recall": round(report["macro avg"]["recall"], 4),
        "samples": int(report["weighted avg"]["support"]),
    }
    create_table_artifact(
        key=f"farmpulse-evaluation-{_artifact_key(architecture)}-{split}",
        table=[{"class": name, "precision": round(v["precision"], 4), "recall": round(v["recall"], 4),
                "f1": round(v["f1-score"], 4), "support": int(v["support"])}
               for name, v in report.items() if isinstance(v, dict)],
        description=f"{architecture} on {split}: accuracy {summary['accuracy']}",
    )
    runs = find_mlflow_runs(str(root), mlflow_uri)
    _publish_mlflow_links(runs, f"farmpulse-evaluation-mlflow-{_artifact_key(architecture)}")
    return {"status": "EVALUATED", "architecture": architecture, "split": split,
            "checkpoint_sha256": _sha256(checkpoint_path), "metrics": summary, "mlflow_runs": runs}


@task(name="Validate ONNX against PyTorch", retries=0)
def validate_onnx_export(checkpoint: str, onnx_path: str, tolerance: float = 1e-3) -> dict:
    import numpy as np
    import onnxruntime as ort
    import torch

    sys.path.insert(0, str(PROJECT_ROOT))
    from src.models.model import checkpoint_architecture, create_model_for_architecture

    payload = torch.load(checkpoint, map_location="cpu", weights_only=False)
    architecture = checkpoint_architecture(payload, Path(checkpoint))
    model = create_model_for_architecture(architecture, len(payload["classes"]), pretrained=False,
                                          dropout=payload.get("dropout", 0.3))
    model.load_state_dict(payload["state_dict"])
    model.eval()
    size = int(payload.get("image_size", 224))
    inputs = torch.randn(2, 3, size, size, generator=torch.Generator().manual_seed(0))
    with torch.no_grad():
        expected = model(inputs).numpy()
    session = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])
    actual = session.run(None, {session.get_inputs()[0].name: inputs.numpy()})[0]
    max_diff = float(np.max(np.abs(expected - actual)))
    same_top1 = bool((expected.argmax(1) == actual.argmax(1)).all())
    if max_diff > tolerance or not same_top1:
        raise ValueError(f"ONNX output differs from PyTorch (max |diff| {max_diff:.2e})")
    return {"max_abs_diff": max_diff, "same_top1": same_top1, "batch_size": 2}


@flow(
    name="FarmPulse Model Export ONNX",
    description=(
        "Exports a checkpoint to ONNX with src.models.export_onnx into a candidate directory "
        "and checks ONNX Runtime outputs against PyTorch. Never overwrites the deployed model."
    ),
)
def farmpulse_model_export_onnx(
    architecture: str = "efficientnet_b0",
    checkpoint: str | None = None,
    output_dir: str | None = None,
    project_dir: str | None = None,
) -> dict:
    if architecture not in ARCHITECTURES or architecture == "baseline_cnn":
        raise ValueError("ONNX export is used for efficientnet_b0 and densenet121")
    root = _root(project_dir)
    checkpoint_path = root / (checkpoint or ARCHITECTURES[architecture]["checkpoint"])
    target_dir = Path(output_dir) if output_dir else root / "models" / "candidates" / str(flow_run.get_id())
    target_dir.mkdir(parents=True, exist_ok=True)
    onnx_path = target_dir / f"{architecture}.onnx"
    run_project_command(
        [sys.executable, "-m", "src.models.export_onnx", "--checkpoint", str(checkpoint_path),
         "--output", str(onnx_path)],
        f"export {architecture} to ONNX", str(root), 3600,
    )
    check = validate_onnx_export(str(checkpoint_path), str(onnx_path))
    files = {p.name: p.stat().st_size for p in target_dir.iterdir() if p.name.startswith(architecture)}
    create_markdown_artifact(
        key=f"farmpulse-onnx-export-{_artifact_key(architecture)}",
        markdown=(f"**{architecture}** exported to `{target_dir}`\n\n"
                  + "\n".join(f"- `{name}`: {size:,} bytes" for name, size in files.items())
                  + f"\n\nONNX Runtime vs PyTorch: max |diff| = {check['max_abs_diff']:.2e}, "
                  f"same top-1 = {check['same_top1']}"),
    )
    return {"status": "EXPORTED", "output_dir": str(target_dir), "files": files, "validation": check}


# --------------------------------------------------------------------------- #
# Serving, monitoring and health
# --------------------------------------------------------------------------- #


@flow(
    name="FarmPulse API Health Check",
    description="Calls /health on the development, staging and production APIs.",
)
def farmpulse_api_health_check(
    api_urls: dict[str, str] | None = None,
    required_environments: list[str] | None = None,
) -> dict:
    logger = get_run_logger()
    urls = api_urls or DEFAULT_API_URLS
    required = set(required_environments or ["staging", "production"])
    rows, failures = [], []
    for environment, base in urls.items():
        try:
            result = http_get_json.with_options(retries=1, retry_delay_seconds=5)(f"{base}/health")
            body = result["body"]
            healthy = result["status"] == 200 and body.get("model_loaded") is True
            rows.append({"environment": environment, "url": base, "http": result["status"],
                         "model_loaded": body.get("model_loaded"), "model_version": body.get("model_version"),
                         "latency_ms": result["latency_ms"], "healthy": healthy})
        except Exception as exc:  # unreachable after retries
            healthy = False
            rows.append({"environment": environment, "url": base, "http": None, "model_loaded": None,
                         "model_version": None, "latency_ms": None, "healthy": False,
                         "error": type(exc).__name__})
        if not healthy:
            (failures if environment in required else []).append(environment)
            logger.warning("%s API is not healthy at %s", environment, base)
    create_table_artifact(key="farmpulse-api-health", table=rows, description="API health by environment")
    if failures:
        raise RuntimeError(f"Required API environments unhealthy: {sorted(failures)}")
    return {"status": "HEALTHY", "environments": rows}


@task(name="Check local model files", retries=0)
def check_local_model_files(project_dir: str | None) -> dict:
    root = _root(project_dir)
    metadata = json.loads((root / "models" / "model.json").read_text(encoding="utf-8"))
    checks = {}
    for name in ("model.onnx", "model.onnx.data", "best.pt"):
        path = root / "models" / name
        checks[name] = path.is_file()
    if not all(checks.values()):
        raise FileNotFoundError(f"Missing model files: {[k for k, v in checks.items() if not v]}")
    hashes = {
        "onnx_sha256_matches": _sha256(root / "models" / "model.onnx") == metadata.get("onnx_sha256"),
        "checkpoint_sha256_matches": _sha256(root / "models" / "best.pt") == metadata.get("checkpoint_sha256"),
    }
    if not all(hashes.values()):
        raise ValueError(f"Model files do not match models/model.json: {hashes}")
    return {"files": checks, **hashes, "registered_model": metadata.get("registered_model"),
            "model_version": metadata.get("model_version"), "mlflow_run_id": metadata.get("mlflow_run_id")}


@task(name="Check ONNX model loads and predicts", retries=0)
def check_onnx_inference(project_dir: str | None) -> dict:
    import numpy as np
    import onnxruntime as ort

    root = _root(project_dir)
    session = ort.InferenceSession(str(root / "models" / "model.onnx"), providers=["CPUExecutionProvider"])
    inputs = np.zeros((1, 3, 224, 224), dtype=np.float32)
    started = time.perf_counter()
    logits = session.run(None, {session.get_inputs()[0].name: inputs})[0]
    return {"output_shape": list(logits.shape), "latency_ms": round((time.perf_counter() - started) * 1000, 1)}


@task(name="Check MLflow registry alias", retries=2, retry_delay_seconds=5)
def check_registry_alias(registered_model: str, alias: str, project_dir: str | None) -> dict:
    import mlflow

    mlflow.set_tracking_uri(_mlflow_uri(_root(project_dir)))
    version = mlflow.MlflowClient().get_model_version_by_alias(registered_model, alias)
    return {"registered_model": registered_model, "alias": alias, "version": version.version,
            "training_run_id": version.tags.get("training_run_id") or version.run_id}


@flow(
    name="FarmPulse Model Availability Check",
    description=(
        "Checks that the deployable model is present, matches its metadata hashes, runs in "
        "ONNX Runtime and is the version behind the MLflow `production` alias."
    ),
)
def farmpulse_model_availability(project_dir: str | None = None) -> dict:
    logger = get_run_logger()
    files = check_local_model_files(project_dir)
    inference = check_onnx_inference(project_dir)
    registry = check_registry_alias(files["registered_model"], "production", project_dir)
    matches = str(registry["version"]) == str(files["model_version"])
    rows = [
        {"check": "model files present", "result": "ok"},
        {"check": "ONNX / checkpoint hashes match model.json", "result": "ok"},
        {"check": "ONNX Runtime inference", "result": f"ok, output {inference['output_shape']}, "
                                                      f"{inference['latency_ms']} ms"},
        {"check": f"{files['registered_model']}@production", "result": f"v{registry['version']}"},
        {"check": "local model is the production version", "result": "ok" if matches else "MISMATCH"},
    ]
    create_table_artifact(key="farmpulse-model-availability", table=rows,
                          description="Deployable model availability")
    if not matches:
        raise ValueError(f"models/model.json is v{files['model_version']} but @production is v{registry['version']}")
    logger.info("Model %s v%s available (run %s).", files["registered_model"], files["model_version"],
                files["mlflow_run_id"])
    return {"status": "AVAILABLE", **files, "inference": inference, "production_alias": registry}


@flow(
    name="FarmPulse Model Monitoring",
    description=(
        "Reads the API prediction monitor (volume, latency, confidence, PSI drift) and the "
        "Prometheus alerts. Fails when drift or a firing alert is found and fail_on_alert=True."
    ),
)
def farmpulse_model_monitoring(
    api_url: str = DEFAULT_API_URLS["development"],
    prometheus_url: str = "http://127.0.0.1:9090",
    fail_on_alert: bool = False,
) -> dict:
    logger = get_run_logger()
    snapshot = http_get_json(f"{api_url}/monitoring/metrics")["body"]
    alerts: list[dict] = []
    prometheus_reachable = True
    try:
        body = http_get_json.with_options(retries=0)(f"{prometheus_url}/api/v1/alerts")["body"]
        alerts = [{"alert": a["labels"].get("alertname"), "state": a.get("state"),
                   "severity": a["labels"].get("severity")} for a in body["data"]["alerts"]]
    except Exception as exc:
        prometheus_reachable = False
        logger.warning("Prometheus not reachable at %s: %s", prometheus_url, type(exc).__name__)
    flat = {k: v for k, v in snapshot.items() if not isinstance(v, (dict, list))}
    drift = {k: v for k, v in flat.items() if "drift" in k or "psi" in k}
    logger.info("Monitoring snapshot: %s", flat)
    rows = [{"metric": k, "value": v} for k, v in flat.items()]
    rows += [{"metric": f"alert:{a['alert']}", "value": a["state"]} for a in alerts]
    create_table_artifact(key="farmpulse-model-monitoring", table=rows,
                          description=f"Prediction monitoring of {api_url}")
    suspected = any(v == "drift_suspected" for v in drift.values())
    firing = [a for a in alerts if a["state"] == "firing"]
    if fail_on_alert and (suspected or firing):
        raise RuntimeError(f"Monitoring alert: drift={drift}, firing={firing}")
    return {"status": "DRIFT_SUSPECTED" if suspected else "OK", "snapshot": flat, "alerts": alerts,
            "prometheus_reachable": prometheus_reachable}


@flow(
    name="FarmPulse Deployment Verification",
    description=(
        "Compares the model version served by staging and production (/model/metadata) with the "
        "MLflow `production` alias. Deployment itself is performed by the GitHub Actions CD workflow."
    ),
)
def farmpulse_deployment_verification(
    environments: dict[str, str] | None = None,
    registered_model: str = "FarmPulse-efficientnet_b0",
    fail_on_mismatch: bool = False,
    project_dir: str | None = None,
) -> dict:
    logger = get_run_logger()
    urls = environments or {k: v for k, v in DEFAULT_API_URLS.items() if k != "development"}
    registry = check_registry_alias(registered_model, "production", project_dir)
    expected = f"{registered_model}/v{registry['version']}"
    rows, mismatches = [], []
    for environment, base in urls.items():
        served = http_get_json(f"{base}/model/metadata")["body"]
        version = served.get("model_version")
        ok = version == expected
        rows.append({"environment": environment, "served_model_version": version,
                     "expected": expected, "architecture": served.get("architecture"),
                     "up_to_date": ok})
        if not ok:
            mismatches.append(environment)
            logger.warning("%s serves %s, registry production alias is %s", environment, version, expected)
    create_table_artifact(key="farmpulse-deployment-verification", table=rows,
                          description="Served model vs MLflow production alias")
    if mismatches and fail_on_mismatch:
        raise RuntimeError(f"Environments not serving {expected}: {mismatches}")
    return {"status": "UP_TO_DATE" if not mismatches else "OUTDATED", "expected": expected,
            "environments": rows}


@task(name="Check MLflow tracking store", retries=2, retry_delay_seconds=5)
def check_mlflow_store(project_dir: str | None) -> dict:
    import mlflow

    mlflow.set_tracking_uri(_mlflow_uri(_root(project_dir)))
    client = mlflow.MlflowClient()
    experiments = {e.name: len(client.search_runs([e.experiment_id])) for e in client.search_experiments()}
    models = {m.name: m.aliases for m in client.search_registered_models()}
    return {"experiments": experiments, "registered_models": models}


@flow(
    name="FarmPulse Pipeline Health Check",
    description=(
        "End-to-end health: DVC pipeline status, MLflow store and registry, deployable model "
        "and API health (runs the availability and API health flows as sub-flows)."
    ),
)
def farmpulse_pipeline_health(project_dir: str | None = None) -> dict:
    logger = get_run_logger()
    results: dict[str, object] = {}
    failures: list[str] = []
    dvc = dvc_pipeline_status(project_dir)
    results["dvc"] = dvc
    if not dvc["up_to_date"]:
        logger.warning("DVC stages out of date: %s", dvc["changed_stages"])
    results["mlflow"] = check_mlflow_store(project_dir)
    for name, subflow in (("model", farmpulse_model_availability), ("api", farmpulse_api_health_check)):
        try:
            results[name] = subflow(project_dir=project_dir) if name == "model" else subflow()
        except Exception as exc:
            failures.append(name)
            results[name] = {"status": "FAILED", "error": str(exc)}
    rows = [
        {"component": "DVC pipeline", "status": "up to date" if dvc["up_to_date"]
         else f"changed: {', '.join(dvc['changed_stages'])}"},
        {"component": "MLflow", "status": ", ".join(f"{k}: {v} runs" for k, v in results["mlflow"]["experiments"].items())},
        {"component": "Deployable model", "status": results["model"].get("status")},
        {"component": "APIs", "status": results["api"].get("status")},
    ]
    create_table_artifact(key="farmpulse-pipeline-health", table=rows, description="FarmPulse pipeline health")
    if failures:
        raise RuntimeError(f"Pipeline health check failed for: {failures}")
    return {"status": "HEALTHY", **results}
