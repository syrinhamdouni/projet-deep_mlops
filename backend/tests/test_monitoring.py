
import sqlite3

from backend.app.monitoring import PredictionMonitor


def test_prediction_distribution_drift_is_flagged_after_minimum_samples():
    monitor = PredictionMonitor({"healthy": 0.5, "diseased": 0.5})

    for _ in range(30):
        monitor.record("healthy", 0.95, 10.0)

    metrics = monitor.snapshot()

    assert metrics["prediction_count"] == 30
    assert metrics["drift_status"] == "drift_suspected"
    assert metrics["prediction_distribution_psi"] >= 0.2

    monitor.close()


def test_predictions_are_persisted_in_sqlite(tmp_path):
    db_path = tmp_path / "monitoring.db"

    monitor = PredictionMonitor(
        {"healthy": 0.5, "diseased": 0.5},
        db_path,
    )

    monitor.record("healthy", 0.95, 12.0)
    monitor.record("diseased", 0.85, 18.0)

    monitor.close()

    # Reopen the same database to verify persistence.
    reopened_monitor = PredictionMonitor(
        {"healthy": 0.5, "diseased": 0.5},
        db_path,
    )

    metrics = reopened_monitor.snapshot()

    assert metrics["prediction_count"] == 2
    assert metrics["predicted_class_counts"] == {
        "healthy": 1,
        "diseased": 1,
    }
    assert abs(metrics["mean_confidence"] - 0.90) < 1e-9
    assert abs(metrics["mean_latency_ms"] - 15.0) < 1e-9

    reopened_monitor.close()


def test_empty_monitoring_database_returns_empty_metrics(tmp_path):
    monitor = PredictionMonitor(
        {"healthy": 0.5, "diseased": 0.5},
        tmp_path / "empty.db",
    )

    metrics = monitor.snapshot()

    assert metrics["prediction_count"] == 0
    assert metrics["mean_confidence"] is None
    assert metrics["mean_latency_ms"] is None
    assert metrics["drift_status"] == "collecting"

    monitor.close()


def test_input_brightness_drift_compares_recent_inputs_with_prior_30_days(
    tmp_path,
):
    monitor = PredictionMonitor({"healthy": 1.0}, tmp_path / "monitoring.db")

    for _ in range(30):
        monitor.record("healthy", 0.9, 10.0, 0.3)
    with sqlite3.connect(tmp_path / "monitoring.db") as connection:
        connection.execute(
            "UPDATE predictions SET timestamp = datetime('now', '-2 days')"
        )
    for _ in range(30):
        monitor.record("healthy", 0.9, 10.0, 0.9)

    metrics = monitor.snapshot()

    assert metrics["prediction_count"] == 60
    assert metrics["prediction_count_24h"] == 30
    assert abs(metrics["input_mean_brightness"] - 0.9) < 1e-9
    assert metrics["input_brightness_psi"] >= 0.2
    assert metrics["input_drift_status"] == "drift_suspected"

    monitor.close()


def test_monitoring_migrates_existing_database_and_exports_prometheus_metrics(
    tmp_path,
):
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            CREATE TABLE predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                label TEXT NOT NULL,
                confidence REAL NOT NULL,
                latency_ms REAL NOT NULL
            )
            """
        )

    monitor = PredictionMonitor({"healthy": 1.0}, db_path)
    monitor.record("healthy", 0.8, 12.0, 0.5)
    monitor.record_error("invalid_image")

    metrics = monitor.prometheus_metrics()

    assert "farmpulse_predictions_total 1" in metrics
    assert "farmpulse_prediction_errors_total 1" in metrics
    assert 'farmpulse_prediction_class_count_24h{class="healthy"} 1' in metrics
    assert "farmpulse_prediction_drift_suspected" not in metrics

    monitor.close()
