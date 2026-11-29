from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any


class _NoOpSpan:
    def set_attribute(self, _key: str, _value: Any) -> None:
        return None

    def set_attributes(self, _attributes: dict[str, Any]) -> None:
        return None


def is_mlflow_tracing_enabled() -> bool:
    return os.getenv("MLFLOW_TRACING_ENABLED", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _configure_mlflow(mlflow_module: Any) -> None:
    tracking_uri = os.getenv("MLFLOW_TRACKING_URI", "").strip()
    experiment_name = os.getenv("MLFLOW_EXPERIMENT_NAME", "").strip()

    if tracking_uri:
        mlflow_module.set_tracking_uri(tracking_uri)

    if experiment_name:
        mlflow_module.set_experiment(experiment_name)


@contextmanager
def tracing_span(
    name: str,
    span_type: str = "UNKNOWN",
    attributes: dict[str, Any] | None = None,
) -> Iterator[Any]:
    if not is_mlflow_tracing_enabled():
        yield _NoOpSpan()
        return

    import mlflow
    _configure_mlflow(mlflow)

    with mlflow.start_span(
        name=name,
        span_type=span_type,
        attributes=attributes,
    ) as span:
        yield span
