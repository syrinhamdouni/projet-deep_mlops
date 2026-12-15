"""Train EfficientNet-B0 or DenseNet121 and track the run in MLflow."""

from __future__ import annotations

import argparse
import json
import random
import tempfile
import time
from collections import Counter
from pathlib import Path

import mlflow
import torch
from sklearn.metrics import accuracy_score, f1_score
from torch import nn
from torch.utils.data import DataLoader, Dataset
from torchvision import transforms
from PIL import Image

from src.models.model import create_model_for_architecture
from src.utils.tracking import (
    DATASET_NAME,
    dataset_version,
    log_config_files,
    log_training_curves,
    mlflow_tracking_uri,
    register_pytorch_model,
    run_tags,
    set_architecture_experiment,
)


def parse_bool(value: str) -> bool:
    normalized = value.lower()
    if normalized in {"true", "1", "yes"}:
        return True
    if normalized in {"false", "0", "no"}:
        return False
    raise argparse.ArgumentTypeError("expected true or false")


class ManifestDataset(Dataset):
    def __init__(self, manifest: Path, image_size: int, train: bool) -> None:
        import csv

        with manifest.open(encoding="utf-8", newline="") as file:
            rows = list(csv.DictReader(file))
        self.rows = rows
        self.transform = transforms.Compose(
            [
                transforms.RandomHorizontalFlip() if train else transforms.Lambda(lambda x: x),
                transforms.Resize((image_size, image_size)),
                transforms.ToTensor(),
                transforms.Normalize((0.485, 0.456, 0.406), (0.229, 0.224, 0.225)),
            ]
        )

    def __len__(self) -> int:
        return len(self.rows)

    def __getitem__(self, index: int):
        row = self.rows[index]
        with Image.open(row["path"]).convert("RGB") as image:
            return self.transform(image), int(row["label"])


def class_distribution(rows: list[dict[str, str]], classes: list[str]) -> dict[str, float]:
    counts = Counter(int(row["label"]) for row in rows)
    total = sum(counts.values())
    return {
        class_name: counts.get(label, 0) / total
        for label, class_name in enumerate(classes)
    }


def evaluate(model, loader, device, criterion=None):
    model.eval()
    predictions, targets = [], []
    total_loss = 0.0
    with torch.no_grad():
        for images, labels in loader:
            logits = model(images.to(device))
            if criterion is not None:
                total_loss += criterion(logits, labels.to(device)).item() * labels.size(0)
            predictions.extend(logits.argmax(dim=1).cpu().tolist())
            targets.extend(labels.tolist())
    metrics = {
        "accuracy": accuracy_score(targets, predictions),
        "f1_weighted": f1_score(targets, predictions, average="weighted", zero_division=0),
    }
    if criterion is not None and targets:
        metrics["loss"] = total_loss / len(targets)
    return metrics


def train(args: argparse.Namespace) -> dict[str, float]:
    random.seed(args.seed)
    torch.manual_seed(args.seed)
    processed = Path(args.processed_dir)
    classes = json.loads((processed / "classes.json").read_text(encoding="utf-8"))
    architecture = getattr(args, "architecture", "efficientnet_b0")
    if architecture not in {"efficientnet_b0", "densenet121"}:
        raise ValueError(f"Unsupported architecture: {architecture}")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    train_dataset = ManifestDataset(processed / "train.csv", args.image_size, True)
    train_distribution = class_distribution(train_dataset.rows, classes)
    train_loader = DataLoader(
        train_dataset,
        batch_size=args.batch_size, shuffle=True, num_workers=args.num_workers,
    )
    val_loader = DataLoader(
        ManifestDataset(processed / "val.csv", args.image_size, False),
        batch_size=args.batch_size, num_workers=args.num_workers,
    )
    model = create_model_for_architecture(
        architecture, len(classes), args.pretrained, args.dropout
    ).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.learning_rate, weight_decay=args.weight_decay)
    criterion = nn.CrossEntropyLoss()
    best_f1 = -1.0
    metrics: dict[str, float] = {}
    model_dir = Path(args.model_dir)
    model_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_path = model_dir / (
        "best.pt" if architecture == "efficientnet_b0" else f"{architecture}_best.pt"
    )
    metrics_path = model_dir / (
        "metrics.json" if architecture == "efficientnet_b0" else f"{architecture}_metrics.json"
    )
    project_root = processed.resolve().parent.parent
    mlflow.set_tracking_uri(args.mlflow_uri or mlflow_tracking_uri(project_root))
    set_architecture_experiment(architecture)
    data_version = dataset_version(processed)
    history: dict[str, list[float]] = {
        "train_loss": [], "train_accuracy": [], "val_loss": [], "val_accuracy": [],
    }
    best_epoch = -1
    with mlflow.start_run(
        run_name=f"{architecture}-training",
        tags=run_tags(architecture, training_status="running"),
    ) as run:
        mlflow.log_params(
            {key: value for key, value in vars(args).items() if value is not None}
        )
        mlflow.log_params(
            {
                "model_name": architecture,
                "architecture": architecture,
                "optimizer": "AdamW",
                "loss_function": "CrossEntropyLoss",
                "dataset_name": DATASET_NAME,
                "dataset_version": data_version,
                "num_classes": len(classes),
                "number_of_classes": len(classes),
                "random_seed": args.seed,
                "device": str(device),
                "train_samples": len(train_dataset),
                "val_samples": len(val_loader.dataset),
            }
        )
        try:
            training_started = time.perf_counter()
            for epoch in range(args.epochs):
                model.train()
                total_loss = 0.0
                correct = 0
                sample_count = 0
                for images, labels in train_loader:
                    images, labels = images.to(device), labels.to(device)
                    optimizer.zero_grad()
                    logits = model(images)
                    loss = criterion(logits, labels)
                    loss.backward()
                    optimizer.step()
                    total_loss += loss.item() * labels.size(0)
                    correct += (logits.argmax(dim=1) == labels).sum().item()
                    sample_count += labels.size(0)
                val = evaluate(model, val_loader, device, criterion)
                epoch_metrics = {
                    "train_loss": total_loss / sample_count,
                    "train_accuracy": correct / sample_count,
                    "val_loss": val["loss"],
                    "val_accuracy": val["accuracy"],
                    "val_f1_weighted": val["f1_weighted"],
                }
                mlflow.log_metrics(epoch_metrics, step=epoch)
                for key in history:
                    history[key].append(epoch_metrics[key])
                if val["f1_weighted"] > best_f1:
                    best_f1 = val["f1_weighted"]
                    best_epoch = epoch
                    metrics = {
                        "accuracy": val["accuracy"],
                        "f1_weighted": val["f1_weighted"],
                        "loss": val["loss"],
                        "best_epoch": epoch,
                    }
                    torch.save(
                        {
                            "state_dict": model.state_dict(),
                            "classes": classes,
                            "image_size": args.image_size,
                            "architecture": architecture,
                            "dropout": args.dropout,
                            "training_class_distribution": train_distribution,
                            "validation_metrics": metrics,
                            "mlflow_run_id": run.info.run_id,
                        },
                        checkpoint_path,
                    )
            if device.type == "cuda":
                torch.cuda.synchronize(device)
            mlflow.log_metric("training_time_seconds", time.perf_counter() - training_started)
            mlflow.log_metrics(
                {
                    "best_epoch": best_epoch,
                    "best_val_accuracy": metrics["accuracy"],
                    "best_val_f1_weighted": metrics["f1_weighted"],
                    "best_val_loss": metrics["loss"],
                }
            )
            metrics_path.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
            scratch = Path(tempfile.mkdtemp(prefix=f"farmpulse-{architecture}-"))
            history_path = scratch / f"{architecture}_training_history.json"
            history_path.write_text(json.dumps(history, indent=2), encoding="utf-8")
            mlflow.log_artifact(str(history_path), artifact_path="training")
            log_training_curves(
                history,
                f"{architecture} training curves",
                scratch / f"{architecture}_training_curves.png",
            )
            mlflow.log_artifact(str(checkpoint_path), artifact_path="checkpoint")
            mlflow.log_artifact(str(metrics_path), artifact_path="training")
            mlflow.log_artifact(str(processed / "classes.json"), artifact_path="config")
            log_config_files(project_root)
            best_checkpoint = torch.load(
                checkpoint_path, map_location="cpu", weights_only=False
            )
            model.load_state_dict(best_checkpoint["state_dict"])
            registered = register_pytorch_model(
                model.eval().cpu(),
                architecture,
                data_version,
                args.image_size,
                {
                    "val_accuracy": metrics["accuracy"],
                    "val_f1_weighted": metrics["f1_weighted"],
                },
            )
            mlflow.set_tags(
                {
                    "training_status": "completed",
                    "registered_model": registered,
                    "model_version": registered.rsplit("/", 1)[-1],
                }
            )
        except BaseException:
            mlflow.set_tag("training_status", "failed")
            raise
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--processed-dir", default="data/processed")
    parser.add_argument("--model-dir", default="models")
    parser.add_argument("--image-size", type=int, default=224)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--epochs", type=int, default=10)
    parser.add_argument("--learning-rate", type=float, default=3e-4)
    parser.add_argument("--weight-decay", type=float, default=1e-4)
    parser.add_argument("--dropout", type=float, default=0.3)
    parser.add_argument("--num-workers", type=int, default=0)
    parser.add_argument("--seed", type=int, default=42)
    pretrained_group = parser.add_mutually_exclusive_group()
    pretrained_group.add_argument(
        "--pretrained",
        dest="pretrained",
        nargs="?",
        const=True,
        type=parse_bool,
    )
    pretrained_group.add_argument(
        "--no-pretrained", dest="pretrained", action="store_false"
    )
    parser.set_defaults(pretrained=True)
    parser.add_argument(
        "--architecture",
        choices=["efficientnet_b0", "densenet121"],
        default="efficientnet_b0",
    )
    parser.add_argument("--mlflow-uri")
    print(train(parser.parse_args()))


if __name__ == "__main__":
    main()
