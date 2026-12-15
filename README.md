# FarmPulse

FarmPulse is a PlantVillage leaf-disease classifier built for the Deep Learning
Avance / MLOps project. It follows Axe 1 (CNN + transfer learning) and exposes
an ONNX model through FastAPI.

## Architecture

FarmPulse classifies PlantVillage leaf images into disease classes. `data/raw`
is versioned with DVC. The training pipeline creates a stratified
train/validation/test split, fine-tunes EfficientNet-B0, logs parameters and
metrics to MLflow, registers model versions, and exports the selected
checkpoint to ONNX. FastAPI serves predictions to the Flutter client.

```mermaid
flowchart LR
    A[PlantVillage data] --> B[DVC versioning]
    B --> C[DVC preprocessing and split]
    C --> D[PyTorch training]
    D --> E[MLflow tracking and registry]
    D --> F[Evaluation]
    F --> G[ONNX export]
    G --> H[FastAPI prediction API]
    H --> I[Flutter application]
    H --> J[SQLite prediction logs]
    J --> K[Prometheus]
    K --> L[Grafana dashboard and alerts]
    C --> M[Prefect scheduled workflows]
    D --> M
    N[GitHub Actions CI] --> O[GHCR image]
    O --> P[Staging health check]
    P --> Q[Production deployment and rollback]
```

## Run locally

Use the repository virtual environment on Windows:

```powershell
.\venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
python -m src.data.prepare
python -m src.models.train
python -m src.models.export_onnx
uvicorn backend.app.main:app --reload --port 8000
Set-Location frontend\bi_ai11
flutter pub get
flutter run
```

The dataset must be present in `data/raw`. If it is stored remotely, restore it
first with `dvc pull`. The training command can be shortened for a smoke run:

```powershell
python -m src.models.train --epochs 1
```

To try tracking without touching `mlflow.db`, pass a separate store, e.g.
`--mlflow-uri sqlite:///C:/temp/mlflow-smoke.db`, together with a small
`--processed-dir` and `--model-dir`.

MLflow tracking uses the SQLite database `mlflow.db`. Start its UI from the
repository root with:

```powershell
mlflow ui --backend-store-uri sqlite:///mlflow.db --port 5000
```

Then open `http://localhost:5000`.

## Docker Compose

```powershell
dvc pull models/model.onnx models/model.onnx.data models/best.pt
docker compose up -d --build
docker compose ps
```

`docker-compose.yml` starts the whole demo stack: the API on
`http://localhost:8000`, Prometheus on `http://localhost:9090`, and Grafana on
`http://localhost:3001`. Prometheus and Grafana are defined in
`docker-compose.monitoring.yml` (also used by the production deployment) and
extended by `docker-compose.yml`. Prometheus waits for the API healthcheck,
Grafana waits for Prometheus. All services restart automatically
(`unless-stopped`). Data persists in the named volumes
`farmpulse_farmpulse-api-monitoring` (prediction monitoring SQLite),
`farmpulse_farmpulse-prometheus-data` and `farmpulse_farmpulse-grafana-data`.
Stop the stack with `docker compose down` (add `-v` only to erase these
volumes). `models/` is mounted read-only, so the image carries no model and no
host path. Start the
frontend and MLflow separately as described in their sections. Training is
intentionally run on the host (or a GPU runner), not during API image build.
The API container installs the lean runtime set in
`backend/requirements-api.txt`; training and test dependencies remain in
`backend/requirements.txt`.

To run the DVC training pipeline in its reproducible training image:

```powershell
docker build -f Dockerfile.train -t farmpulse-train .
$project = (Get-Location).Path
docker run --rm --mount "type=bind,source=$project,target=/workspace" farmpulse-train pull
docker run --rm --mount "type=bind,source=$project,target=/workspace" farmpulse-train repro
docker run --rm --mount "type=bind,source=$project,target=/workspace" farmpulse-train push
```

Configure DVC credentials locally before running these commands. The mounted
project directory contains the DVC config and cache; do not put credentials in
the image.

## CI/CD/CT on GitHub Actions

The repository has three GitHub workflows:

- `CI`: runs on every push and pull request. It installs backend dependencies,
  runs Ruff and Pytest, checks the Flutter application, validates Prefect
  flows, and builds both API and training containers.
- `CD - Docker Staging and Production`: starts only after a successful CI run
  on `main`, or by manual dispatch. It builds and pushes the image to GHCR,
  restores the matching ONNX model from DVC, deploys to staging, checks
  `/health`, and then deploys and checks production. Each release keeps an
  immutable model directory; a failed deployment restores the previous image
  and model directory.
- `CT - Continuous Retraining`: runs weekly, on `push` changes affecting data
  or training files, or manually. Scheduled and data/code-triggered runs
  execute the production EfficientNet evaluation/export path (not comparison
  baselines) and push versioned outputs; a manual run executes training only
  when `execute_training=true`. It commits the updated DVC lock and metrics
  and explicitly dispatches CI, since pushes made with `GITHUB_TOKEN` do not
  start a new workflow automatically.

Configure these repository or environment secrets before using deployment:

| Secret | Purpose |
|---|---|
| `GROQ_API_KEY` | Groq chatbot |
| `FIREBASE_PROJECT_ID` | Firebase token audience |
| `OPENWEATHER_API_KEY` | Weather provider |
| `GRAFANA_ADMIN_PASSWORD` | Production Grafana password |
| `DVC_REMOTE_URL` | DVC remote URL for CT data and models |
| `DVC_REMOTE_USERNAME` | Optional DVC remote username |
| `DVC_REMOTE_PASSWORD` | Optional DVC remote password |

Register a Windows GitHub Actions runner on the host that serves staging and
production. In GitHub, add labels `Windows`, `X64`, and `self-hosted`, create
`staging` and `production` environments, and set Docker Desktop to use Linux
containers. Give the runner access to `C:\Users\HP\Desktop\farmpulse`, Docker,
and the model directory. The runner must also have
`C:\Users\HP\Desktop\farmpulse\venv\Scripts\python.exe` with DVC 3.67.1
installed; deployment invokes this existing interpreter rather than installing
Python or creating administrator-only symlinks. GitHub Packages must allow the
`GITHUB_TOKEN` to write packages.

Add, commit, and push the workflow and monitoring files. A push to `main`
automatically runs CI and, only if CI succeeds, starts CD:

```powershell
git add .github/workflows/ci.yml .github/workflows/cd.yml .github/workflows/ct.yml
git add backend/Dockerfile backend/requirements-api.txt docker-compose.yml docker-compose.monitoring.yml
git add docker-compose.staging.yml docker-compose.production.yml monitoring README.md
git commit -m "feat: enable complete CI/CD/CT MLOps workflows"
git push origin main
```

After the push, open `Actions` in GitHub. The runner must remain online for the
staging and production jobs. Started by hand with `run.cmd`, it stops at every
reboot; register it to start at sign-in (a user task, so it can reach Docker
Desktop and the project venv), and enable "Start Docker Desktop when you sign
in":

```powershell
powershell -ExecutionPolicy Bypass -File scripts\register-runner-autostart.ps1
```

The `production` environment requires a reviewer: CD deploys staging, runs a
smoke test (`/model/metadata` version, `/metrics`, a real `/predict`), then
waits for approval before production. Rollback uses the previous image and its
versioned model directory; the replaced container's logs are kept in
`deploy-logs/`. If CI fails, CD is not started. Continuous
Training and deployment need a real DVC remote configured with
`DVC_REMOTE_URL`; the local Windows DVC path is intentionally not portable to
GitHub-hosted runners. The self-hosted runner keeps each commit's ONNX files
under `C:\Users\HP\Desktop\farmpulse\deploy-models\<commit-sha>` so rollback
can restore the exact model paired with the previous image.
Because CT does not use a GitHub environment, configure `DVC_REMOTE_URL` and
any required DVC credentials as repository or organization secrets; secrets
stored only in the `staging` or `production` environments will not be available
to CT. Put deployment-only secrets in their corresponding environments.

## DVC data and model versioning

The PlantVillage source dataset is tracked by `data/raw.dvc`; processed data
and model files are outputs of the stages in `dvc.yaml` and their checksums are
recorded in `dvc.lock`. Commit `data/raw.dvc`, `dvc.yaml`, `dvc.lock`, and
`params.yaml` to Git when recording a dataset or pipeline version. The
repository's default DVC remote is DagsHub; configure credentials locally or
set the DVC secrets in GitHub Actions. A developer-specific local remote may be
used for experiments, but it is not a team-shared source of truth.

For local DagsHub access, provide credentials through environment variables
and store them only in DVC's local config:

```powershell
.\venv\Scripts\dvc.exe remote modify dagshub --local user $env:DVC_REMOTE_USERNAME
.\venv\Scripts\dvc.exe remote modify dagshub --local password $env:DVC_REMOTE_PASSWORD
```

When intentionally recording a new dataset version, add it to DVC, upload its
objects, and commit its pointer:

```powershell
.\venv\Scripts\dvc.exe add data/raw
.\venv\Scripts\dvc.exe push
git add data/raw.dvc
git commit -m "Version PlantVillage dataset"
```

After intentionally running or updating a pipeline stage, use `dvc push` to
upload its outputs and commit the updated `dvc.lock` together with any changed
pipeline or parameter files. This stores model versions in DVC and their
metadata in Git.

Check the current state without running any pipeline stages:

```powershell
.\venv\Scripts\dvc.exe status
.\venv\Scripts\dvc.exe status --cloud
.\venv\Scripts\dvc.exe dag
```

`dvc status` should report no changed stages, and `dvc status --cloud` checks
whether cached objects are available in the configured remote. Neither command
runs preprocessing or training. A changed stage means its dependencies,
parameters, or outputs no longer match the committed lock file; review that
report before deciding whether to save new artifacts or rebuild a stage.

To restore artifacts from an earlier Git version, first preserve or commit
unrelated working-tree changes, then check out the commit whose dataset or
model version you need. `dvc pull` restores the artifacts recorded by that
commit without rerunning preprocessing or training:

```powershell
git log --oneline -- data/raw.dvc dvc.lock
git switch --detach <commit>
.\venv\Scripts\dvc.exe pull
# Inspect or copy the required data/raw or models artifact.
git switch -
.\venv\Scripts\dvc.exe pull
```

The first `dvc pull` restores that commit's versions; the second restores the
original branch's versions after switching back. Ensure the corresponding DVC
objects still exist in the configured remote. These steps switch versions;
they do not execute `dvc repro`.

## Prefect orchestration

Prefect deployments in `prefect.yaml` schedule a daily pipeline/data check and
a weekly incoming-data validation. The weekly flow does not import images or
train until explicitly approved. Start Prefect on the Windows development or
runner host:

```powershell
pip install -r orchestration\requirements.txt
prefect server start
```

In another PowerShell window, create the process pool once, point the
deployment at the checked-out project, and start its worker:

```powershell
prefect work-pool create farmpulse-process-pool --type process
prefect variable set farmpulse_project_dir (Get-Location).Path
prefect worker start --pool farmpulse-process-pool
```

In a third window, from the repository root, register both schedules:

```powershell
prefect deploy --all
```

The Prefect UI is at `http://127.0.0.1:4200`. Keep the server and worker
running for scheduled executions.

`orchestration/mlops_flows.py` wraps the project's real operations. Each
deployment is tagged (`data`, `model`, `api`, `monitoring`, `scheduled`,
`manual`) for filtering in the UI:

| Flow | Deployment | Schedule (Africa/Tunis) |
|---|---|---|
| FarmPulse Data Lifecycle (ingestion) | `farmpulse-data-lifecycle-weekly` | Monday 09:00 |
| FarmPulse Data Validation | `farmpulse-data-validation-daily` | daily 06:00 |
| FarmPulse Data Preparation (`dvc repro prepare`) | `farmpulse-data-preparation-manual` | manual |
| FarmPulse Model Training | `farmpulse-model-training-manual` | manual, dry run unless `execute=true` |
| FarmPulse Model Evaluation | `farmpulse-model-evaluation-manual` | manual |
| FarmPulse Model Export ONNX | `farmpulse-model-export-onnx-manual` | manual |
| FarmPulse Model Availability Check | `farmpulse-model-availability-6h` | every 6 h |
| FarmPulse API Health Check | `farmpulse-api-health-15min` | every 15 min |
| FarmPulse Model Monitoring | `farmpulse-model-monitoring-hourly` | hourly at :05 |
| FarmPulse Deployment Verification | `farmpulse-deployment-verification-daily` | daily 07:30 |
| FarmPulse Pipeline Health Check | `farmpulse-pipeline-health-daily` | daily 07:00 |
| FarmPulse Monitoring (legacy audit) | `farmpulse-monitoring-daily` | daily 08:00 |

Training is never scheduled in Prefect: periodic retraining is the weekly
GitHub Actions CT workflow. The training flow's `candidate` mode writes to
`models/candidates/<flow-run-id>` (git-ignored) and leaves the deployed model
untouched. `dvc` mode runs the DVC stage with a temporary epoch override.

Training and evaluation flows pass the Prefect flow-run id to the scripts.
`src.utils.tracking` writes it as the `prefect_flow_run_id` tag of the MLflow
run, and the flow publishes the MLflow run link as a Prefect artifact. Results
(class distribution, API health, monitoring snapshot, served vs registry
version, per-class evaluation, ONNX check) are Prefect artifacts, listed in the
UI under **Artifacts**.

Run one deployment by hand:

```powershell
prefect deployment run "FarmPulse Model Evaluation/farmpulse-model-evaluation-manual" -p architecture=densenet121
```

## MLOps workflow

1. Put new PlantVillage images in `data/raw`, then run `dvc add data/raw`.
2. Run `python -m src.data.prepare` and inspect the generated manifest.
3. Train the simple CNN baseline with `python -m src.models.baseline --epochs 10`.
4. Train EfficientNet-B0 with `python -m src.models.train --architecture efficientnet_b0`.
5. Train DenseNet121 with `python -m src.models.train --architecture densenet121`.
6. Evaluate each saved checkpoint on the same test split, e.g.
   `python -m src.models.evaluate --checkpoint models/densenet121_best.pt --split test`.
7. Compare recorded runs in MLflow or open `notebooks/06_model_comparison.ipynb`.
8. Export the selected checkpoint to `models/model.onnx`, then run tests and build
   the containers through GitHub Actions.

## MLflow tracking and Model Registry

Each architecture has its own experiment and registered model:

| Experiment | Registered model | Type |
|---|---|---|
| `FarmPulse-EfficientNet-B0` | `FarmPulse-efficientnet_b0` | deep_learning |
| `FarmPulse-DenseNet121` | `FarmPulse-densenet121` | deep_learning |
| `FarmPulse-Baseline-CNN` | `FarmPulse-baseline_cnn` | baseline |

A training run (`src/models/train.py`, `src/models/baseline.py`) records:

- **Parameters**: `model_name`, `architecture`, `epochs`, `batch_size`,
  `learning_rate`, `optimizer`, `loss_function`, `dropout`, `image_size`,
  `weight_decay`, `dataset_name`, `dataset_version`, `number_of_classes`,
  `random_seed`, `device`, `pretrained`.
- **Per-epoch metrics**: `train_loss`, `train_accuracy` (on augmented batches in
  train mode), `val_loss`, `val_accuracy`, `val_f1_weighted`; then
  `best_epoch`, `best_val_*` and `training_time_seconds`.
- **Test metrics** (logged into the same run by `src/models/evaluate.py`):
  `test_accuracy`, `test_precision`, `test_recall`, `test_f1_score` (macro
  averages) and `test_weighted_precision`, `test_weighted_recall`,
  `test_weighted_f1_score`. Validation and test metrics never share a name.
- **Tags**: `project`, `task`, `framework`, `model_architecture`, `dataset`,
  `environment`, `model_version`, `training_status` (`running` → `completed`
  or `failed`), `export_format`, `experiment_type`.
- **Artifacts**: `training/` (curves PNG, history JSON), `evaluation/`
  (confusion matrix PNG/JSON, classification report JSON/TXT, metrics JSON),
  `onnx/` (ONNX model, external `.data` file, metadata, logged by
  `src/models/export_onnx.py`), `config/` (`params.yaml`, `dvc.yaml`,
  `dvc.lock`, `classes.json`), `checkpoint/`, and the MLflow PyTorch **model**
  with signature and input example.

The run registers the model as a new version with the `staging` alias. The
version's `training_run_id`, metric tags and description link it to its run.
The ONNX metadata (`models/model.json`) stores the registered model, version and
run id. The API reports them in `/health`, `/model/metadata` and `/predict`
(`model_version = FarmPulse-efficientnet_b0/v1`).

Promote a validated version:

```powershell
python -m src.models.promote --architecture efficientnet_b0 --version 1 --stage Production
```

Load a registered model:

```python
import mlflow
mlflow.set_tracking_uri("sqlite:///mlflow.db")
model = mlflow.pytorch.load_model("models:/FarmPulse-efficientnet_b0@production")
```

The 10-epoch trainings ran before these conventions existed. They are in the
`Default` experiment, and their test evaluations are separate runs.
`python -m src.models.backfill_mlflow` builds one consolidated run per
experiment, tagged `backfilled=true`, `source_run_id` and `missing_metrics`.
It only uses values that were really recorded: per-epoch history copied from the
original run, test/validation reports from the evaluation JSON files (checked
against the MLflow evaluation runs), and the checkpoint (SHA-256 checked
against the training-run artifact). It neither retrains nor creates registry
versions. `train_accuracy` and `val_loss` were not recorded for those runs.
They need a new training.

The test set is for final comparison only and should not be used to select
hyperparameters. `notebooks/06_model_comparison.ipynb` displays the MLflow
comparison without changing the existing transfer-learning notebook.

## Monitoring and maintenance

The API writes structured JSON success/error events to its container logs. It
does not log uploaded images, filenames, or user data. Prediction summaries and
error counts are persisted in SQLite; local Compose stores them in
`backend/monitoring.db`, while staging and production use separate Docker
volumes. The API exposes:

- `/monitoring/metrics`: JSON with lifetime and 24-hour prediction counts,
  lifetime and 24-hour confidence/latency summaries, error counts, input
  brightness, and drift statuses.
- `/metrics`: Prometheus exposition format, scraped by the included Prometheus
  service.
- `/health`: model readiness, used by the deployment health check.

The provisioned Grafana dashboard is available at `http://localhost:3001`
(login `admin` with `GRAFANA_ADMIN_PASSWORD` from `.env`; `admin` only if it is
unset). Grafana reads this variable only when its data volume is first
created. To apply a new password to an existing volume:

```powershell
docker exec farmpulse-grafana-1 sh -c 'grafana cli --homepath /usr/share/grafana admin reset-admin-password "$GF_SECURITY_ADMIN_PASSWORD"'
``` Configure the same-named GitHub
Actions secret in the production environment to change the production Grafana
password from its local-only fallback. Prometheus evaluates alerts for API
availability, input brightness and prediction-distribution drift, error
bursts, high latency, and low confidence. View active alerts at
`http://localhost:9090/alerts`.
`PredictionLatencyHigh` fires on the 24-hour mean latency. The first request
after a container start includes model warm-up, so with only a few predictions
a single slow call dominates the mean. The alert is meaningful once traffic is
representative; it clears when the slow calls leave the 24-hour window or
enough normal predictions bring the mean under 2 s.
The production deployment starts its own Prometheus and Grafana instances on
the deployment host at ports 9091 and 3002, scraping the production API over
the private Compose network.

Prediction-distribution PSI compares the last 24 hours with the training class
distribution after at least 30 predictions. Input drift uses the brightness
histogram from the last 24 hours versus the preceding 30 days, and requires at
least 30 observations in each period. A PSI of 0.2 or higher is flagged as
suspected drift. Confidence and class-distribution drift are monitoring
signals, not a substitute for production accuracy: accuracy requires ground
truth labels from production.

To investigate an alert, inspect `/monitoring/metrics`, the Grafana dashboard,
and `docker compose logs api`. Review new labeled data, version it with DVC,
run `dvc repro`, compare evaluation results in MLflow, and promote only a
validated model. Export it to `models/model.onnx`, run CI, and deploy to
staging; the CD workflow checks `/health` and attempts rollback if the new
container does not become healthy before promoting it to production. Keep the
previous model/version available until the new deployment and its monitoring
signals are stable.

See [reports/model-performance-and-monitoring.md](reports/model-performance-and-monitoring.md)
for the current offline evaluation snapshot and production-monitoring limits.

The model is a multi-class classifier, so bounding boxes are not applicable to
this dataset. The UI displays the predicted disease, confidence, top-k scores,
and server/client latency.

## Weather API configuration

The Flutter home screen requests current weather through the authenticated
FastAPI endpoint `/weather/current`. FastAPI forwards the coordinates to
OpenWeatherMap and returns its response for the existing UI mapping. Set
`OPENWEATHER_API_KEY` in the root `.env` file for Docker Compose; the key is
provided only to the API container and must not be added to Flutter source.
For local development, add your OpenWeatherMap API key to `.env` and start
FastAPI from the repository root with:

```powershell
uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000 --env-file .env
```

Uvicorn does not load `.env` automatically. Use `.env.example` as the
variable-name template and keep `.env` local.
