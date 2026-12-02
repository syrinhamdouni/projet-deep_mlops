from __future__ import annotations

import math
import sqlite3
import threading
from collections import Counter
from pathlib import Path


class PredictionMonitor:
    def __init__(
        self,
        training_distribution: dict[str, float] | None,
        db_path: str | Path | None = None,
    ) -> None:
        self.training_distribution = training_distribution
        self._lock = threading.Lock()
        self.db_path = str(db_path) if db_path is not None else ":memory:"

        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        self._connection = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
            timeout=30,
        )

        with self._lock:
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS predictions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    label TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    latency_ms REAL NOT NULL,
                    input_brightness REAL
                )
                """
            )
            columns = {
                row[1]
                for row in self._connection.execute(
                    "PRAGMA table_info(predictions)"
                ).fetchall()
            }
            if "input_brightness" not in columns:
                self._connection.execute(
                    "ALTER TABLE predictions ADD COLUMN input_brightness REAL"
                )
            self._connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_predictions_timestamp
                ON predictions(timestamp)
                """
            )
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS prediction_errors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    error_type TEXT NOT NULL
                )
                """
            )
            self._connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_prediction_errors_timestamp
                ON prediction_errors(timestamp)
                """
            )
            self._connection.commit()

    def record(
        self,
        label: str,
        confidence: float,
        latency_ms: float,
        input_brightness: float | None = None,
    ) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO predictions (
                    label, confidence, latency_ms, input_brightness
                )
                VALUES (?, ?, ?, ?)
                """,
                (label, confidence, latency_ms, input_brightness),
            )
            self._connection.commit()

    def record_error(self, error_type: str) -> None:
        with self._lock:
            self._connection.execute(
                "INSERT INTO prediction_errors (error_type) VALUES (?)",
                (error_type,),
            )
            self._connection.commit()

    def snapshot(self) -> dict:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT label, confidence, latency_ms, input_brightness
                FROM predictions
                WHERE timestamp >= datetime('now', '-24 hours')
                """
            ).fetchall()
            historical_brightness = self._connection.execute(
                """
                SELECT input_brightness
                FROM predictions
                WHERE timestamp < datetime('now', '-24 hours')
                  AND timestamp >= datetime('now', '-30 days')
                  AND input_brightness IS NOT NULL
                """
            ).fetchall()
            total_predictions = self._connection.execute(
                "SELECT COUNT(*) FROM predictions"
            ).fetchone()[0]
            lifetime_averages = self._connection.execute(
                "SELECT AVG(confidence), AVG(latency_ms) FROM predictions"
            ).fetchone()
            lifetime_counts = self._connection.execute(
                """
                SELECT label, COUNT(*)
                FROM predictions
                GROUP BY label
                """
            ).fetchall()
            total_errors = self._connection.execute(
                "SELECT COUNT(*) FROM prediction_errors"
            ).fetchone()[0]
            recent_errors = self._connection.execute(
                """
                SELECT COUNT(*) FROM prediction_errors
                WHERE timestamp >= datetime('now', '-24 hours')
                """
            ).fetchone()[0]

        count = len(rows)
        counts = Counter(row[0] for row in rows)
        brightness_values = [row[3] for row in rows if row[3] is not None]
        result = {
            "prediction_count": total_predictions,
            "prediction_count_24h": count,
            "total_prediction_count": total_predictions,
            "prediction_errors_24h": recent_errors,
            "total_prediction_errors": total_errors,
            "mean_confidence": lifetime_averages[0],
            "mean_latency_ms": lifetime_averages[1],
            "mean_confidence_24h": (
                sum(row[1] for row in rows) / count if count else None
            ),
            "mean_latency_ms_24h": (
                sum(row[2] for row in rows) / count if count else None
            ),
            "predicted_class_counts": dict(lifetime_counts),
            "predicted_class_counts_24h": dict(counts),
            "drift_status": "unavailable",
            "prediction_distribution_psi": None,
            "input_mean_brightness": (
                sum(brightness_values) / len(brightness_values)
                if brightness_values
                else None
            ),
            "input_drift_status": "collecting",
            "input_brightness_psi": None,
        }

        if self.training_distribution:
            if count < 30:
                result["drift_status"] = "collecting"
            else:
                classes = set(self.training_distribution) | set(counts)
                expected = [
                    self.training_distribution.get(name, 0.0) for name in classes
                ]
                observed = [counts.get(name, 0) for name in classes]
                psi = self._psi(expected, observed)
                result["prediction_distribution_psi"] = psi
                result["drift_status"] = (
                    "drift_suspected" if psi >= 0.2 else "stable"
                )

        reference_brightness = [row[0] for row in historical_brightness]
        if len(brightness_values) >= 30 and len(reference_brightness) >= 30:
            boundaries = [0.2, 0.4, 0.6, 0.8]
            expected = self._histogram(reference_brightness, boundaries)
            observed = self._histogram(brightness_values, boundaries)
            psi = self._psi(expected, observed)
            result["input_brightness_psi"] = psi
            result["input_drift_status"] = (
                "drift_suspected" if psi >= 0.2 else "stable"
            )

        return result

    @staticmethod
    def _histogram(values: list[float], boundaries: list[float]) -> list[int]:
        counts = [0] * (len(boundaries) + 1)
        for value in values:
            index = next(
                (i for i, boundary in enumerate(boundaries) if value < boundary),
                len(boundaries),
            )
            counts[index] += 1
        return counts

    @staticmethod
    def _psi(expected: list[float], observed: list[float]) -> float:
        epsilon = 1e-6
        smoothing = epsilon * len(expected)
        expected_total = sum(expected)
        observed_total = sum(observed)
        psi = 0.0
        for expected_count, observed_count in zip(expected, observed):
            expected_rate = (expected_count + epsilon) / (
                expected_total + smoothing
            )
            observed_rate = (observed_count + epsilon) / (
                observed_total + smoothing
            )
            psi += (observed_rate - expected_rate) * math.log(
                observed_rate / expected_rate
            )
        return psi

    def prometheus_metrics(self) -> str:
        snapshot = self.snapshot()
        lines = [
            "# HELP farmpulse_predictions_total Total persisted predictions.",
            "# TYPE farmpulse_predictions_total counter",
            f"farmpulse_predictions_total {snapshot['total_prediction_count']}",
            "# HELP farmpulse_prediction_errors_total Total persisted prediction errors.",
            "# TYPE farmpulse_prediction_errors_total counter",
            "farmpulse_prediction_errors_total "
            f"{snapshot['total_prediction_errors']}",
            "# TYPE farmpulse_prediction_count_24h gauge",
            f"farmpulse_prediction_count_24h {snapshot['prediction_count_24h']}",
            "# TYPE farmpulse_prediction_errors_24h gauge",
            "farmpulse_prediction_errors_24h "
            f"{snapshot['prediction_errors_24h']}",
        ]
        optional_metrics = (
            ("farmpulse_prediction_latency_ms_mean_24h", "mean_latency_ms_24h"),
            (
                "farmpulse_prediction_confidence_mean_24h",
                "mean_confidence_24h",
            ),
            (
                "farmpulse_prediction_distribution_psi_24h",
                "prediction_distribution_psi",
            ),
            ("farmpulse_input_brightness_mean_24h", "input_mean_brightness"),
            ("farmpulse_input_brightness_psi_24h", "input_brightness_psi"),
        )
        for metric, key in optional_metrics:
            value = snapshot[key]
            if value is not None:
                lines.extend([f"# TYPE {metric} gauge", f"{metric} {value}"])

        drift_metrics = (
            ("prediction", snapshot["drift_status"]),
            ("input", snapshot["input_drift_status"]),
        )
        for metric, status in drift_metrics:
            if status in {"stable", "drift_suspected"}:
                lines.extend(
                    [
                        f"# TYPE farmpulse_{metric}_drift_suspected gauge",
                        "farmpulse_"
                        f"{metric}_drift_suspected "
                        f"{int(status == 'drift_suspected')}",
                    ]
                )
        for label, amount in snapshot["predicted_class_counts_24h"].items():
            escaped_label = (
                label.replace("\\", "\\\\")
                .replace('"', '\\"')
                .replace("\n", "\\n")
            )
            lines.append(
                f'farmpulse_prediction_class_count_24h{{class="{escaped_label}"}} '
                f"{amount}"
            )
        return "\n".join(lines) + "\n"

    def close(self) -> None:
        with self._lock:
            self._connection.close()
