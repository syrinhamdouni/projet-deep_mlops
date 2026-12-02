# FarmPulse

FarmPulse is a PlantVillage leaf-disease classifier built for the Deep Learning
Avance / MLOps project. It follows Axe 1 (CNN + transfer learning) and exposes
an ONNX model through FastAPI.

## Architecture

`data/raw` is versioned with DVC. The training pipeline creates a stratified
train/validation/test split, fine-tunes EfficientNet-B0, logs parameters and
metrics to MLflow, and exports the best checkpoint to ONNX. The FastAPI service
loads that ONNX artifact and the React client calls `/predict`.

## Run locally

Use the repository virtual environment on Windows:

```powershell
.\venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
python -m src.data.prepare
python -m src.models.train
python -m src.models.export_onnx
uvicorn backend.app.main:app --reload --port 8000
cd frontend
npm install
npm run dev
```

The dataset must be present in `data/raw`. If it is stored remotely, restore it
first with `dvc pull`. The training command can be shortened for a smoke run:

```powershell
python -m src.models.train --epochs 1 --max-images-per-class 20
```

MLflow tracking uses the SQLite database `mlflow.db`. Start its UI from the
repository root with:

```powershell
mlflow ui --backend-store-uri sqlite:///mlflow.db --port 5000
```

Then open `http://localhost:5000`.

## Docker Compose

```powershell
docker compose -f docker-compose.yml -f docker-compose.monitoring.yml up --build
```

This starts the API on `http://localhost:8000`, Prometheus on
`http://localhost:9090`, and Grafana on `http://localhost:3001`. Start the
frontend and MLflow separately as described in their sections. Training is
intentionally run on the host (or a GPU runner), not during API image build.
The API container installs the lean runtime set in
`backend/requirements-api.txt`; training and test dependencies remain in
`backend/requirements.txt`.

## CI/CD/CT on GitHub Actions

The repository has three GitHub workflows:

- `CI`: runs on every push and pull request. It installs backend dependencies,
  runs Ruff and Pytest, checks the Flutter application, and builds the API
  container.
- `CD - Docker Staging and Production`: starts only after a successful CI run
  on `main`, or by manual dispatch. It builds and pushes the image to GHCR,
  deploys it on the Windows self-hosted runner to staging, checks `/health`,
  and then deploys and checks production. A failed health check restores the
  previous image.
- `CT - Continuous Retraining`: runs weekly, on `push` changes affecting data
  or training files, or manually. The scheduled run executes DVC training; a
  manual run executes training only when `execute_training=true`.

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
and the model directory. GitHub Packages must allow the `GITHUB_TOKEN` to write
packages.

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
staging and production jobs. If CI fails, CD is not started. Continuous
Training needs a real DVC remote configured with `DVC_REMOTE_URL`; the local
Windows DVC path is intentionally not portable to GitHub-hosted runners.

## DVC data and model versioning

The PlantVillage source dataset is tracked by `data/raw.dvc`; processed data
and model files are outputs of the stages in `dvc.yaml` and their checksums are
recorded in `dvc.lock`. Commit `data/raw.dvc`, `dvc.yaml`, `dvc.lock`, and
`params.yaml` to Git when recording a dataset or pipeline version. The local
DVC remote is configured in `.dvc/config` and resolves to
`C:\Users\HP\Desktop\dvc-storage` on the current machine; it is not a shared
or portable remote.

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

Training runs log the architecture, hyperparameters, dataset fingerprint,
training time, validation metrics, checkpoint, and metrics artifact to MLflow.
They also register the trained PyTorch model as a new MLflow Model Registry
version and assign it the `staging` alias. To promote a selected version:

```powershell
python -m src.models.promote --architecture densenet121 --version 1 --stage Production
```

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
(default local login `admin` / `admin`). Set `GRAFANA_ADMIN_PASSWORD` in `.env`
before exposing Grafana beyond localhost. Configure the same-named GitHub
Actions secret in the production environment to change the production Grafana
password from its local-only fallback. Prometheus evaluates alerts for API
availability, input brightness and prediction-distribution drift, error
bursts, high latency, and low confidence. View active alerts at
`http://localhost:9090/alerts`.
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
