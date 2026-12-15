from __future__ import annotations

import base64
import io
import json
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image, ImageOps, UnidentifiedImageError

from backend.app.tracing import tracing_span
from src.models.model import checkpoint_architecture, create_model_for_architecture
from src.utils.gradcam import GradCAM


class InferenceEngine:
    def __init__(
        self, model_path: Path, metadata_path: Path, checkpoint_path: Path
    ) -> None:
        self.model_path = model_path
        self.metadata_path = metadata_path
        self.checkpoint_path = checkpoint_path
        self.session = None
        self.gradcam: GradCAM | None = None
        self.classes: list[str] = []
        self.image_size = 224
        self.architecture = "unavailable"
        self.training_class_distribution = None
        self.model_version = "onnx-1"
        self.mlflow_run_id: str | None = None
        if model_path.exists() and metadata_path.exists():
            import onnxruntime as ort

            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            self.classes = metadata["classes"]
            self.image_size = int(metadata.get("image_size", 224))
            self.architecture = metadata.get("architecture", "efficientnet_b0")
            self.training_class_distribution = metadata.get(
                "training_class_distribution"
            )
            # Registry lineage written by src.models.export_onnx (falls back to onnx-1).
            if metadata.get("registered_model") and metadata.get("model_version"):
                self.model_version = (
                    f"{metadata['registered_model']}/v{metadata['model_version']}"
                )
            self.mlflow_run_id = metadata.get("mlflow_run_id")
            self.session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
            self._load_gradcam_model()

    def _load_gradcam_model(self) -> None:
        if not self.checkpoint_path.exists():
            raise FileNotFoundError(
                f"Grad-CAM checkpoint not found: {self.checkpoint_path}"
            )

        payload = torch.load(
            self.checkpoint_path, map_location="cpu", weights_only=False
        )
        checkpoint_classes = payload.get("classes")
        if checkpoint_classes != self.classes:
            raise ValueError(
                "Grad-CAM checkpoint classes do not match ONNX model metadata."
            )

        checkpoint_size = int(payload.get("image_size", self.image_size))
        if checkpoint_size != self.image_size:
            raise ValueError(
                "Grad-CAM checkpoint image size does not match ONNX model metadata."
            )

        checkpoint_model_architecture = checkpoint_architecture(
            payload, self.checkpoint_path
        )
        if checkpoint_model_architecture != self.architecture:
            raise ValueError(
                "Grad-CAM checkpoint architecture does not match ONNX model metadata."
            )

        model = create_model_for_architecture(
            self.architecture,
            len(self.classes),
            pretrained=False,
            dropout=float(payload.get("dropout", 0.3)),
        )
        model.load_state_dict(payload["state_dict"])
        model.eval()
        self.gradcam = GradCAM(model, model.features[-2])

    @property
    def loaded(self) -> bool:
        return self.session is not None

    def predict(
        self, image_bytes: bytes, top_k: int = 3
    ) -> tuple[list[dict[str, float | str]], str]:
        if not self.loaded:
            raise RuntimeError("Model artifact is not loaded")

        with tracing_span(
            name="image_preprocessing",
            span_type="PARSER",
            attributes={"target_image_size": self.image_size},
        ) as prep_span:
            prep_started = time.perf_counter()
            try:
                original_image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            except (UnidentifiedImageError, OSError) as exc:
                prep_span.set_attribute("error_type", type(exc).__name__)
                raise ValueError("Uploaded file is not a valid image") from exc
            orig_width, orig_height = original_image.size
            image = original_image.resize((self.image_size, self.image_size))
            array = np.asarray(image, dtype=np.float32) / 255.0
            array = (array - np.array([0.485, 0.456, 0.406], dtype=np.float32)) / np.array(
                [0.229, 0.224, 0.225], dtype=np.float32
            )
            prep_span.set_attributes(
                {
                    "original_width": orig_width,
                    "original_height": orig_height,
                    "resized_width": self.image_size,
                    "resized_height": self.image_size,
                    "duration_ms": round((time.perf_counter() - prep_started) * 1000, 3),
                }
            )

        with tracing_span(
            name="onnx_inference",
            span_type="TASK",
            attributes={
                "architecture": self.architecture,
                "num_classes": len(self.classes),
                "top_k": top_k,
            },
        ) as onnx_span:
            onnx_started = time.perf_counter()
            logits = self.session.run(
                None, {"image": np.transpose(array, (2, 0, 1))[None, ...]}
            )[0][0]
            probabilities = np.exp(logits - np.max(logits))
            probabilities /= probabilities.sum()
            indexes = np.argsort(probabilities)[::-1][:top_k]
            result = [
                {"label": self.classes[index], "confidence": float(probabilities[index])}
                for index in indexes
            ]
            onnx_span.set_attributes(
                {
                    "top_label": str(result[0]["label"]) if result else "none",
                    "top_confidence": float(result[0]["confidence"]) if result else 0.0,
                    "duration_ms": round((time.perf_counter() - onnx_started) * 1000, 3),
                }
            )

        with tracing_span(
            name="gradcam_generation",
            span_type="TASK",
            attributes={
                "architecture": self.architecture,
                "target_class_index": int(indexes[0]),
            },
        ) as gradcam_span:
            gradcam_started = time.perf_counter()
            if self.gradcam is None:
                raise RuntimeError("Grad-CAM model is not loaded.")

            input_tensor = torch.from_numpy(
                np.transpose(array, (2, 0, 1)).copy()
            ).unsqueeze(0)
            with torch.enable_grad():
                heatmap = self.gradcam(input_tensor, int(indexes[0]))[0]

            heatmap_array = heatmap.detach().cpu().numpy()
            heatmap_array = np.nan_to_num(heatmap_array, nan=0.0, posinf=0.0, neginf=0.0)
            heatmap_array -= heatmap_array.min()
            heatmap_array /= heatmap_array.max() + 1e-8
            overlay_image = original_image.copy()
            overlay_image.thumbnail((768, 768), Image.Resampling.LANCZOS)
            heatmap_image = Image.fromarray(
                (heatmap_array * 255).astype(np.uint8)
            ).resize(overlay_image.size, Image.Resampling.BILINEAR)
            colored_heatmap = ImageOps.colorize(
                heatmap_image,
                black="#001f3f",
                mid="#ffd400",
                white="#ff0000",
            ).convert("RGBA")
            alpha = (np.asarray(heatmap_image, dtype=np.float32) * 0.65).astype(
                np.uint8
            )
            colored_heatmap.putalpha(Image.fromarray(alpha))
            overlay = Image.alpha_composite(
                overlay_image.convert("RGBA"), colored_heatmap
            )
            output = io.BytesIO()
            overlay.save(output, format="PNG")
            gradcam_base64 = base64.b64encode(output.getvalue()).decode("ascii")
            gradcam_span.set_attributes(
                {
                    "overlay_width": overlay_image.size[0],
                    "overlay_height": overlay_image.size[1],
                    "duration_ms": round((time.perf_counter() - gradcam_started) * 1000, 3),
                }
            )

        return result, gradcam_base64
