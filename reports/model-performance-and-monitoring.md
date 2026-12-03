# Model performance and monitoring report

## Offline evaluation snapshot

The current workspace evaluation is for the production EfficientNet-B0
classifier on the PlantVillage held-out test split:

| Metric | Result |
|---|---:|
| Test images | 3,095 |
| Classes | 15 |
| Image size | 224 × 224 |
| Accuracy | 99.77% |
| Weighted F1 | 99.77% |

The source values are `accuracy` and `f1_weighted` in
`models/test_metrics.json`; the model metadata is in `models/model.json`.
These are offline test-set results, not production accuracy. Keep this report
in sync with the evaluation outputs and `dvc.lock` after a retraining run.

## Production signals

The API persists prediction summaries and errors in SQLite and exposes
`/monitoring/metrics` and `/metrics`. Prometheus scrapes the latter, and
Grafana provides the production dashboard and alert views. Monitoring signals
include request/error counts, latency, confidence, input brightness, and
predicted-class distribution. Drift alerts require at least 30 observations;
prediction-distribution PSI of 0.2 or higher is flagged.

Production accuracy is intentionally not reported: predictions do not yet
include verified ground-truth labels. Treat confidence and drift alerts as
investigation signals, then evaluate newly labeled data before promoting a
replacement model.

## Maintenance procedure

1. Review Prometheus alerts, Grafana trends, and `/monitoring/metrics`.
2. Validate incoming images and labels before importing them.
3. Version approved data with DVC and run the evaluation/export stages.
4. Compare test metrics and MLflow runs; reject a model that misses the
   project's evaluation criteria.
5. Push the DVC artifacts and lock file, then verify CI, Staging health, and
   Production health. CD retains the previous image and model directory for
   rollback.
