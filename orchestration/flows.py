from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml
from PIL import Image
from prefect import flow, task
from prefect.logging import get_run_logger


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


@task(name="Inspect DVC Pipeline", retries=2, retry_delay_seconds=5)
def inspect_dvc_pipeline(project_dir: str = ".") -> dict:
    dvc_file = Path(project_dir) / "dvc.yaml"
    if not dvc_file.exists():
        raise FileNotFoundError(f"DVC file not found: {dvc_file}")
    with dvc_file.open("r", encoding="utf-8") as file:
        pipeline = yaml.safe_load(file) or {}
    return pipeline.get("stages", {})


@task(name="Classify Pipeline Stages")
def classify_pipeline_stages(stages: dict) -> dict:
    categories = {
        "Preparation": [],
        "Training": [],
        "Evaluation": [],
        "Export": [],
        "Other": [],
    }
    for stage_name in stages:
        name = stage_name.lower()
        if name == "prepare":
            category = "Preparation"
        elif name.startswith("train"):
            category = "Training"
        elif name.startswith("evaluate"):
            category = "Evaluation"
        elif name.startswith("export"):
            category = "Export"
        else:
            category = "Other"
        categories[category].append(stage_name)
    return categories


@task(name="Build Dry Run Execution Plan")
def build_execution_plan(stages: dict, categories: dict) -> dict:
    return {
        "mode": "DRY-RUN",
        "execution_enabled": False,
        "categories": categories,
        "stages": {
            name: {
                "deps": config.get("deps", []),
                "cmd": config.get("cmd"),
                "status": "PLANNED - NOT EXECUTED",
            }
            for name, config in stages.items()
        },
    }


@task(name="Check Existing Raw Data", retries=2, retry_delay_seconds=5)
def check_new_data(project_dir: str = ".") -> dict:
    root = Path(project_dir)
    raw_dir = root / "data" / "raw"
    dvc_file = root / "data" / "raw.dvc"

    if not dvc_file.is_file():
        raise FileNotFoundError(f"DVC data file not found: {dvc_file}")
    if not raw_dir.is_dir():
        raise FileNotFoundError(f"Raw data directory not found: {raw_dir}")

    file_count = sum(1 for path in raw_dir.rglob("*") if path.is_file())
    return {
        "raw_directory": str(raw_dir),
        "dvc_file": str(dvc_file),
        "file_count": file_count,
        "status": "CHECKED - NO DATA MODIFIED",
    }


@task(name="Validate Incoming Dataset", retries=1, retry_delay_seconds=5)
def validate_incoming_dataset(project_dir: str = ".") -> dict:
    root = Path(project_dir).resolve()
    incoming_dir = root / "incoming_data"
    classes_file = root / "data" / "processed" / "classes.json"

    if not incoming_dir.is_dir():
        raise FileNotFoundError(f"Incoming directory not found: {incoming_dir}")
    if not classes_file.is_file():
        raise FileNotFoundError(f"Class manifest not found: {classes_file}")

    expected_classes = set(json.loads(classes_file.read_text(encoding="utf-8")))
    class_dirs = [p for p in incoming_dir.iterdir() if p.is_dir()]
    unknown_classes = sorted(p.name for p in class_dirs if p.name not in expected_classes)

    if unknown_classes:
        raise ValueError(f"Unknown classes in incoming dataset: {unknown_classes}")

    valid_files = []
    invalid_files = []
    duplicate_count = 0
    unsupported_count = 0
    hash_to_class = {}

    for class_dir in sorted(class_dirs):
        for path in sorted(class_dir.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix.lower() not in IMAGE_EXTENSIONS:
                unsupported_count += 1
                continue

            try:
                with Image.open(path) as image:
                    image.verify()
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except (OSError, ValueError):
                invalid_files.append(str(path.relative_to(incoming_dir)))
                continue

            previous_class = hash_to_class.get(digest)
            if previous_class is not None:
                if previous_class != class_dir.name:
                    raise ValueError(
                        f"Same image found in different classes: "
                        f"{previous_class} and {class_dir.name}: {path}"
                    )
                duplicate_count += 1
                continue

            hash_to_class[digest] = class_dir.name
            valid_files.append(str(path.relative_to(incoming_dir)))

    counts = {}
    for relative_path in valid_files:
        class_name = Path(relative_path).parts[0]
        counts[class_name] = counts.get(class_name, 0) + 1

    return {
        "status": "VALIDATED" if valid_files else "NO_NEW_DATA",
        "incoming_directory": str(incoming_dir),
        "valid_image_count": len(valid_files),
        "invalid_image_count": len(invalid_files),
        "duplicate_count": duplicate_count,
        "unsupported_file_count": unsupported_count,
        "class_counts": counts,
        "valid_files": valid_files,
        "invalid_files": invalid_files,
    }


@task(name="Import Approved Dataset")
def import_approved_dataset(
    project_dir: str,
    validation_result: dict,
    dataset_name: str,
) -> dict:
    root = Path(project_dir).resolve()
    incoming_dir = root / "incoming_data"
    destination_root = root / "data" / "ingested"

    safe_name = Path(dataset_name).name
    if safe_name in {"", ".", ".."}:
        raise ValueError("Invalid dataset name.")

    destination = destination_root / safe_name
    if destination.exists():
        raise FileExistsError(
            f"Dataset destination already exists; refusing to overwrite: {destination}"
        )

    destination_root.mkdir(parents=True, exist_ok=True)

    try:
        for relative_path in validation_result["valid_files"]:
            source = incoming_dir / relative_path
            target = destination / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    except Exception:
        if destination.exists():
            shutil.rmtree(destination)
        raise

    return {
        "status": "IMPORTED",
        "dataset_name": safe_name,
        "destination": str(destination),
        "image_count": validation_result["valid_image_count"],
    }


@flow(name="FarmPulse Ingestion")
def farmpulse_ingestion(
    project_dir: str = ".",
    approve_import: bool = False,
    dataset_name: str = "plantdoc",
):
    logger = get_run_logger()
    validation = validate_incoming_dataset(project_dir)

    logger.info(
        "Incoming validation: %s valid images, %s invalid, %s duplicates.",
        validation["valid_image_count"],
        validation["invalid_image_count"],
        validation["duplicate_count"],
    )

    if validation["status"] == "NO_NEW_DATA":
        logger.info("No new images found. Nothing imported.")
        return validation

    if not approve_import:
        logger.info("Dataset validated only. Import approval is required.")
        return {**validation, "status": "VALIDATED_NOT_IMPORTED"}

    result = import_approved_dataset(
        project_dir,
        validation,
        dataset_name,
    )
    logger.info("Dataset imported: %s", result)
    return result


@task(name="Build Retraining Plan")
def build_retraining_plan(project_dir: str = ".") -> dict:
    root = Path(project_dir)
    dvc_file = root / "dvc.yaml"
    params_file = root / "params.yaml"
    raw_dvc_file = root / "data" / "raw.dvc"
    raw_dir = root / "data" / "raw"

    for required in (dvc_file, params_file, raw_dvc_file, raw_dir):
        if not required.exists():
            raise FileNotFoundError(f"Required retraining resource missing: {required}")

    with dvc_file.open("r", encoding="utf-8") as file:
        stages = (yaml.safe_load(file) or {}).get("stages", {})

    required_stages = ["prepare", "train", "evaluate", "export"]
    missing_stages = [name for name in required_stages if name not in stages]
    if missing_stages:
        raise ValueError(f"Missing DVC stages: {missing_stages}")

    with params_file.open("r", encoding="utf-8") as file:
        params = yaml.safe_load(file) or {}

    return {
        "status": "READY_FOR_REVIEW",
        "execution_enabled": False,
        "stages": required_stages,
        "parameters": params,
        "message": "Plan prepared. No preprocessing or training was executed.",
    }


@task(name="Execute DVC Retraining", retries=0)
def execute_dvc_retraining(project_dir: str = ".") -> dict:
    root = Path(project_dir).resolve()
    command = [sys.executable, "-m", "dvc", "repro"]

    completed = subprocess.run(
        command,
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return {
        "status": "EXECUTED",
        "command": command,
        "stdout": completed.stdout[-4000:],
        "stderr": completed.stderr[-2000:],
    }


@flow(name="FarmPulse Retraining")
def farmpulse_retraining(
    project_dir: str = ".",
    execute_training: bool = False,
):
    logger = get_run_logger()
    plan = build_retraining_plan(project_dir)

    logger.info("Retraining plan: %s", plan["stages"])

    if not execute_training:
        logger.info("Training is disabled. No DVC command will be executed.")
        return plan

    logger.warning("Explicit training execution requested.")
    return execute_dvc_retraining(project_dir)


@flow(name="FarmPulse Data Lifecycle")
def farmpulse_data_lifecycle(
    project_dir: str = ".",
    approve_import: bool = False,
    execute_training: bool = False,
    dataset_name: str = "plantdoc",
):
    logger = get_run_logger()

    ingestion_result = farmpulse_ingestion(
        project_dir=project_dir,
        approve_import=approve_import,
        dataset_name=dataset_name,
    )

    if ingestion_result["status"] not in {
        "NO_NEW_DATA",
        "VALIDATED_NOT_IMPORTED",
        "IMPORTED",
    }:
        raise RuntimeError("Ingestion did not complete successfully.")

    logger.info("Ingestion phase completed: %s", ingestion_result["status"])

    retraining_result = farmpulse_retraining(
        project_dir=project_dir,
        execute_training=execute_training,
    )

    return {
        "ingestion": ingestion_result,
        "retraining": retraining_result,
        "status": "COMPLETED",
    }


@flow(name="FarmPulse Pipeline Audit")
def farmpulse_pipeline_audit(project_dir: str = "."):
    stages = inspect_dvc_pipeline(project_dir)
    categories = classify_pipeline_stages(stages)
    plan = build_execution_plan(stages, categories)

    logger = get_run_logger()
    logger.info("FarmPulse Pipeline Execution Plan")
    logger.info("Mode: %s", plan["mode"])
    logger.info("Execution enabled: %s", plan["execution_enabled"])

    for category, stage_names in categories.items():
        logger.info("%s: %s", category, stage_names)

    for stage_name, details in plan["stages"].items():
        logger.info(
            "%s | Dependencies: %s | Command: %s | Status: %s",
            stage_name,
            details["deps"],
            details["cmd"],
            details["status"],
        )
    return plan


@flow(name="FarmPulse Ingestion Check")
def farmpulse_ingestion_check(project_dir: str = "."):
    logger = get_run_logger()
    result = check_new_data(project_dir)
    logger.info("Ingestion check completed: %s", result)
    return result


@flow(name="FarmPulse Monitoring")
def farmpulse_monitoring(project_dir: str = "."):
    logger = get_run_logger()
    try:
        audit_result = farmpulse_pipeline_audit(project_dir)
        ingestion_result = farmpulse_ingestion_check(project_dir)

        result = {
            "audit_status": "SUCCESS",
            "ingestion_status": "SUCCESS",
            "audit": audit_result,
            "ingestion": ingestion_result,
        }
        logger.info("Monitoring completed successfully.")
        return result
    except Exception:
        logger.exception("FarmPulse monitoring failed.")
        raise


if __name__ == "__main__":
    farmpulse_pipeline_audit()
