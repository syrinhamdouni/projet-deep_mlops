# Audit MLOps FarmPulse — 15/12/2026

Audit du dépôt `syrinhamdouni/projet-deep_mlops` par rapport au *Cahier des Charges — Projet MLOps* (S. Gharsalli).
Toutes les conclusions viennent d'une commande exécutée ou d'un fichier inspecté ; les preuves sont citées.

## 1. Résumé

FarmPulse classe 15 maladies et états sains de plantes (sous-ensemble PlantVillage, 20 639 images) avec EfficientNet-B0, DenseNet121 et un CNN baseline. Le modèle est servi en ONNX par une API FastAPI avec Grad-CAM, consommée par une application Flutter.
Le socle MLOps était déjà solide : DVC, CI/CT/CD, Docker, Prefect, Prometheus et Grafana fonctionnent. Le point faible était **MLflow**. Tous les runs se trouvaient dans l'expérience `Default` avec des noms aléatoires. Les métriques de test étaient dans des runs séparés, sans tags ni artifacts d'évaluation. La version 1 d'EfficientNet dans le Registry n'avait aucun run lié, et l'API renvoyait une version codée en dur (`onnx-1`).

Résultats réels (fichiers JSON de test, mêmes valeurs que les runs MLflow d'évaluation, 3 095 images de test) :

| Modèle | test_accuracy | test_f1 (macro) | test_weighted_f1 | Temps d'entraînement (CPU) |
|---|---|---|---|---|
| EfficientNet-B0 (production) | 0.9977 | 0.9975 | 0.9977 | non enregistré |
| DenseNet121 | 0.9932 | 0.9928 | 0.9932 | 77 350 s (21,5 h) |
| Baseline CNN | 0.8110 | 0.7956 | 0.8074 | 5 688 s |

## 2–3. Exigences du cahier des charges

| Exigence | État | Preuve | Travail restant |
|---|---|---|---|
| Repo structuré (`src/ tests/ notebooks/` …) | Terminé | `src/`, `backend/tests/`, `notebooks/01…06` | Pas de dossier `configs/` (`params.yaml` est à la racine) : mineur |
| README (installation, usage, architecture) | Terminé | `README.md` (schéma mermaid, sections DVC/Prefect/CI/monitoring) | — |
| EDA, notebooks versionnés | Terminé | `notebooks/01_eda_dataset.ipynb` … `06_model_comparison.ipynb` | — |
| DVC données + remote | Terminé | `data/raw.dvc` (20 639 fichiers) ; `dvc status -c -r dagshub` → *in sync* ; remote `storage` synchronisé | `densenet121.onnx(.data)` absents du remote `storage` (présents sur DagsHub) |
| Pipeline DVC + `params.yaml` | Terminé | 9 stages : prepare → train / train_densenet / train_baseline → evaluate → export | Voir §5 : stages d'entraînement marqués « changed » après les modifications de code |
| Baseline | Terminé | `src/models/baseline.py`, registre `FarmPulse-baseline_cnn` v1 | — |
| MLflow tracking + comparaison | **Partiel → Terminé** | §4 | — |
| Model Registry (enregistrement, staging, promotion) | **Partiel → Terminé** | 3 modèles enregistrés, alias `staging`, EfficientNet v1 `production` | Lien natif run↔version absent pour EfficientNet v1 (voir §4) |
| Validation croisée | **Absent** | Seulement un split holdout 70/15/15 (`src/data/prepare.py`) | Demanderait de nombreux entraînements de plusieurs heures : à justifier oralement |
| Dockerfile entraînement | **Partiel → Corrigé** | `Dockerfile.train` | Il installait MLflow 2.19, incompatible avec le code (API MLflow 3) : corrigé |
| Tests unitaires ML | Terminé | `test_data_prepare`, `test_model_architectures`, `test_evaluate`, `test_tracking` | — |
| API FastAPI + Swagger | Terminé | `/docs` → 200 ; `/health`, `/predict`, `/model/metadata`, `/metrics` | — |
| Dockerfile inférence | Terminé | `backend/Dockerfile`, image GHCR | — |
| Tests d'intégration API | Terminé | `backend/tests/test_api.py` | Pas de test de latence automatisé |
| Orchestrateur (Prefect) | **Partiel → Terminé** | 2 deployments planifiés, worker OK (§8) | — |
| CI (lint, tests, à chaque push) | Terminé | 43/43 runs CI réussis (API GitHub) | — |
| CD (build, staging puis prod) | Terminé, runner hors ligne | Succès le 12/12 et le 13/12 (staging + production sur le runner self-hosted `SYRINE`) | Le run CD de `2f029e9` attend car le runner n'est pas démarré |
| CT (réentraînement) | Partiel | Déclencheurs push / cron / manuel ; dernier run planifié 15/12 = succès | Pas de déclenchement automatique sur dégradation des métriques |
| Environnements dev / staging / prod | Terminé | `docker-compose.yml` / `.staging.yml` / `.production.yml`, environnements GitHub | — |
| Registry Docker + rollback | Terminé | GHCR ; rollback avec health checks dans `cd.yml` | — |
| Logging structuré | Terminé | Événements JSON `prediction_succeeded/failed` | — |
| Drift (données + prédictions) | Terminé (PSI maison) | `backend/app/monitoring.py` : PSI de la distribution des classes et de la luminosité | Evidently n'est pas utilisé (seulement recommandé) |
| Alertes Prometheus + Grafana | Terminé | 6 règles chargées, état `ok` ; dashboard de 7 panels | — |
| Rapport monitoring/performance | Terminé | `reports/model-performance-and-monitoring.md` + ce rapport | — |

## 4. Audit MLflow (priorité)

### Constat initial (`mlflow.db`, MLflow 3.18)
- Une seule expérience, `Default`, avec 24 runs. Les runs d'entraînement s'appelaient `capable-auk-759` (EfficientNet), `densenet121` et `baseline_cnn`.
- Run EfficientNet `938ebc3d` : seules `accuracy` et `f1_weighted` de validation étaient enregistrées par epoch. Pas de `train_loss`, pas d'optimizer, pas de modèle loggé.
- Les métriques de test étaient dans des runs séparés (`*-test-evaluation`), sans precision ni recall, sans matrice de confusion et sans tags.
- Registry : `FarmPulse-efficientnet_b0` v1 avait **`run_id = None`** (pas de traçabilité). Les 3 versions n'avaient que l'alias `staging`.
- 2 runs de notebook étaient bloqués en état `RUNNING`.
- L'API renvoyait `model_version: "onnx-1"`, sans lien avec le Registry.

### Traçabilité vérifiée (hashes)
- `models/best.pt` a le même SHA-256 que l'artifact `best.pt` du run `938ebc3d`.
- `dvc.lock` : stage `export`, dépendance `best.pt` md5 `c192d8b3…` → sortie `model.onnx` md5 `87126ad1…`.
- Le `model.onnx` déployé en staging et en production (`deploy-models/<sha>/`) a le même md5, `87126ad1…`.
- Les valeurs `accuracy` et `f1_weighted` des JSON de test sont égales à celles des runs MLflow d'évaluation (écart < 1e-12).
- La meilleure val_accuracy par epoch (0.99612, epoch 9) est égale à celle de `val_metrics.json`.

### Corrections apportées
1. **Code (entraînements futurs)** : `src/utils/tracking.py`, `train.py`, `baseline.py`, `evaluate.py`, `export_onnx.py`.
   - Une expérience par architecture.
   - Les 14 paramètres demandés.
   - Métriques par epoch : `train_loss`, `train_accuracy`, `val_loss`, `val_accuracy`, `val_f1_weighted`.
   - Métriques de test (`test_accuracy`, `test_precision`, `test_recall`, `test_f1_score`, `test_weighted_*`) loggées **dans le run d'entraînement**, grâce à l'identifiant de run stocké dans le checkpoint.
   - Les 10 tags demandés, avec `training_status` qui passe de running à completed ou failed.
   - Artifacts : courbes, matrice de confusion, classification report, ONNX + `.data` + métadonnées, `params.yaml`, `dvc.yaml`, `dvc.lock`, checkpoint.
   - Modèle PyTorch loggé avec signature et input example.
   - Version du Registry décrite et taguée (`training_run_id`, métriques).
   - Validé de bout en bout sur un mini-échantillon (1 epoch), dans un store MLflow séparé : un seul run contient l'entraînement, le test et l'ONNX, et `version.run_id == run_id`.
2. **Reprise des runs existants** (`python -m src.models.backfill_mlflow`) :
   - Crée un run consolidé par expérience : `FarmPulse-EfficientNet-B0` (`33b6b1ba…`), `FarmPulse-DenseNet121` (`cb21eb1e…`), `FarmPulse-Baseline-CNN` (`dc656c87…`).
   - N'utilise que des valeurs réellement enregistrées. Chaque run porte les tags `backfilled=true`, `source_run_id` et `missing_metrics`, plus une note de description.
   - **Ni entraînement ni nouvelle version de Registry.**
   - Le script est idempotent et vérifie hashes et métriques avant d'écrire (`--dry-run` disponible).
3. **Registry** : descriptions et tags ajoutés aux 3 modèles et à leurs versions (`training_run_id`, `consolidated_run_id`, `test_evaluation_run_id`, `test_accuracy`, `checkpoint_sha256`, `onnx_sha256`). Alias `production` posé sur `FarmPulse-efficientnet_b0` v1 via `src.models.promote`, car c'est le modèle réellement servi.
4. **Nettoyage** : les 2 runs bloqués sont passés en `KILLED` (avec une note) et les 3 runs d'origine sont renommés `*-training-10ep (original)`. Sauvegarde préalable : `mlflow.db-backup-20261215`.
5. **API** : `model_version` vaut désormais `FarmPulse-efficientnet_b0/v1` et `/model/metadata` expose `mlflow_run_id`. Ces valeurs sont lues dans `models/model.json`.

### Ce qui ne peut pas être complété sans réentraîner
- `train_accuracy` et `val_loss` n'ont jamais été calculées (aucun des 3 modèles). `train_loss` manque aussi pour EfficientNet.
- Le `run_id` natif de la version 1 d'EfficientNet ne peut pas être modifié dans le Registry (MLflow ne le permet pas). La traçabilité passe par les tags de version.
- Le modèle pt2 loggé fixe la taille du batch à 1 (avertissement `torch.export`) : `load_model` fonctionne en batch 1 (vérifié).

### Démonstration dans l'interface MLflow
```powershell
.\venv\Scripts\Activate.ps1
mlflow ui --backend-store-uri sqlite:///mlflow.db --port 5000
```
Ouvrir `http://127.0.0.1:5000` :
1. **Experiments** (barre latérale) : `FarmPulse-EfficientNet-B0`, `FarmPulse-DenseNet121`, `FarmPulse-Baseline-CNN`, `Default`.
2. Une expérience → **Training runs** → le run `*-training-10ep` → onglets **Overview** (Parameters, Metrics, Tags, description), **Model metrics** (courbes par epoch), **Artifacts** (`evaluation/`, `training/`, `onnx/`, `config/`).
3. Comparaison : sélectionner les runs des 3 expériences (vue *Training runs* multi-expériences), puis **Compare**.
4. Filtres : `tags.experiment_type = 'deep_learning'`, `metrics.test_accuracy > 0.99`.
5. **Models** (Model Registry) : les 3 modèles, version 1, alias `staging` / `production`, description et tags. Lien vers le run source via le tag `training_run_id`.

Les figures exportées depuis le serveur se trouvent dans `reports/figures/mlflow/`.

## 5. DVC et pipeline
- `dvc status` était à jour avant les modifications. Remote `dagshub` : *in sync*. Remote `storage` : seuls `densenet121.onnx(.data)` manquent.
- **Corrigé** : les fichiers `.onnx.data` étaient suivis par des `.dvc` séparés, alors qu'ils sont produits par les stages `export` / `export_densenet`. Un ré-export aurait laissé un pointeur périmé et déployé un `.data` incohérent. Ils sont maintenant déclarés comme sorties de ces stages (`dvc commit export export_densenet` ; hashes inchangés : `651c21fe…`, `a2900f03…`). `dvc fetch` et `dvc status -c` ont été vérifiés.
- Le code exécuté par le stage d'export (`torch.onnx.export`) est inchangé ; le script ajoute seulement des métadonnées et le logging MLflow.
- **Conséquence voulue** : `train.py`, `tracking.py` et `evaluate.py` sont des dépendances DVC. Les stages `train*` et `evaluate*` apparaissent donc « changed ». Ils n'ont pas été recommités : les modèles actuels viennent de la version précédente du code. Le prochain `dvc repro` réentraînera avec le tracking complet.
- Limite (préexistante) : les manifestes `data/processed/*.csv` générés par `prepare` contiennent des chemins Windows absolus (`C:\Users\HP\...`). Un `dvc pull` de `data/processed` sur une autre machine produit donc des chemins invalides ; il faut relancer le stage `prepare`.

## 6. CI / CT / CD (historique réel via l'API GitHub)
- **CI** : 43 runs, tous réussis. Ruff, pytest (51 tests en local), Flutter analyze/test, import des flows Prefect, build des 2 images.
- **CT** : 4 succès, 4 échecs (anciens) et 9 annulations. Le dernier run planifié (15/12, 01:12) a réussi, étapes *Retraining preflight* et *Execute DVC training* comprises. Epochs configurables (1 par défaut). `params.yaml` est restauré par un `trap`. `dvc push` est fait sans commit de modèles expérimentaux. **Corrigé** : le dossier `mlruns/` (artifacts MLflow) n'était pas uploadé avec `mlflow.db`. **Limite** : pas de déclenchement sur dégradation des métriques.
- **CD** : 2 succès complets (staging + production, runner `SYRINE`, 12 et 13/12). Rollback avec health check sur 10 min. Les nombreux runs annulés viennent du groupe de concurrence, quand le runner est indisponible. **Actuellement** : le run CD de `2f029e9` est en attente car le runner self-hosted n'est pas lancé (`C:\actions-runner`, aucun processus `Runner.Listener`).

## 7. Docker / Docker Compose
- `farmpulse-staging` (8001) et `farmpulse-production` (8002) tournent : `/health` → 200, `model_loaded: true`, prédiction réelle correcte. Le premier appel prend 74 s (démarrage à froid), les suivants environ 0,7 s.
- `docker compose -f docker-compose.yml -f docker-compose.monitoring.yml up -d --build` : build OK avec le nouveau code, `/health` → `FarmPulse-efficientnet_b0/v1`, 3 prédictions sur des images de test toutes correctes, fichier non-image rejeté en 400.
- Images : `farmpulse-api` (local), `ghcr.io/syrinhamdouni/projet-deep_mlops:<sha>`, `prom/prometheus:v2.55.1`, `grafana/grafana:11.4.0`.
- Pas de service MLflow dans Compose : les URIs d'artifacts sont des chemins Windows absolus, et `mlflow ui` se lance en local (§13).

## 8. Prefect
- Les flows `FarmPulse Monitoring` et `FarmPulse Data Lifecycle` (avec sous-flows Ingestion, Retraining, Pipeline Audit et Ingestion Check) sont exécutés en local : tous `Completed`.
- Les deux runs de deployment du 13/12 étaient `CRASHED` (« Process exited with status code 1 »). **Cause** : la variable Prefect `farmpulse_project_dir`, utilisée par l'étape `pull` de `prefect.yaml`, n'existait pas sur le serveur. Après `prefect variable set farmpulse_project_dir …`, les deployments exécutés par un worker sont `Completed` (`olive-fossa`, `emotional-walrus`).
- Plannings : quotidien à 08:00 et hebdomadaire le lundi à 09:00 (Africa/Tunis). L'import et l'entraînement sont désactivés par défaut. Retries sur les tâches d'E/S.

## 9. Prometheus / Grafana
- Cible `api:8000/metrics` en état `up`. La requête `farmpulse_predictions_total` renvoie 67.
- Datasource Grafana : *Successfully queried the Prometheus API*. Requête Grafana → Prometheus : 67.
- Dashboard *FarmPulse MLOps Monitoring* (7 panels : volume, distribution des classes, PSI, latence, confiance, erreurs, luminosité). 6 règles d'alerte en état `ok`.

## 10. Backend / Flutter
- Endpoints `/health`, `/model/metadata`, `/predict` (ONNX + Grad-CAM en base64), `/metrics`, `/monitoring/metrics`, `/chat` (Groq, authentification Firebase), `/weather/current`, `/docs`.
- Flutter : analyze et tests réussis en CI. Non testé sur appareil pendant cet audit.
- Deux fichiers non suivis sans rapport avec le projet (`frontend/bi_ai11/android/app/src/main/new` et `new.dart`, un script d'agent) : **non commités**, à supprimer manuellement.

## 11. Corrections effectuées (fichiers)
- `src/utils/tracking.py` : conventions d'expérience, tags, métriques, artifacts et Registry.
- `src/models/train.py` et `src/models/baseline.py` : paramètres, métriques par epoch, tags, artifacts, statut.
- `src/models/evaluate.py` : métriques de test complètes, artifacts, rattachement au run d'entraînement.
- `src/models/export_onnx.py` : lignée Registry dans les métadonnées, ONNX loggé, correctif d'encodage Windows (emoji `torch.onnx` en cp1252).
- `src/models/backfill_mlflow.py` (nouveau) : consolidation vérifiée des runs existants.
- `backend/app/inference.py` et `backend/app/main.py` : version du Registry servie par l'API.
- `models/model.json` et `models/densenet121.json` : `registered_model`, `model_version`, `mlflow_run_id`, hashes.
- `backend/requirements.txt` : `mlflow==3.18.0` (le code utilise l'API MLflow 3 ; corrige `Dockerfile.train`).
- `.github/workflows/ct.yml` : upload de `mlruns/`.
- `dvc.yaml` et `dvc.lock` : `.onnx.data` déclarés comme sorties ; suppression des 2 `.dvc` séparés.
- Tests : `backend/tests/test_evaluate.py` (mis à jour), `backend/tests/test_tracking.py` (nouveau).
- `README.md` : section MLflow ; suppression de l'option inexistante `--max-images-per-class`.
- `reports/figures/mlflow/*.png` et ce rapport.

Modifications d'état local, non versionnées : `mlflow.db` (expériences, runs, Registry), variable Prefect `farmpulse_project_dir`.

## 12. Éléments encore manquants
- Validation croisée (non réalisée).
- CT déclenché par une dégradation des métriques (les alertes existent, mais rien ne relance l'entraînement).
- `train_accuracy` et `val_loss` historiques (nécessitent un réentraînement : environ 21 h pour DenseNet sur CPU).
- Portabilité des manifestes `data/processed/*.csv` (chemins Windows absolus).
- Runner self-hosted à démarrer pour terminer le CD en attente.

## 13. Commandes
```powershell
.\venv\Scripts\Activate.ps1
python -m pytest backend/tests -q ; python -m ruff check backend src
dvc status ; dvc status -c -r dagshub
mlflow ui --backend-store-uri sqlite:///mlflow.db --port 5000
python -m src.models.backfill_mlflow --dry-run
docker compose -f docker-compose.yml -f docker-compose.monitoring.yml up -d --build
prefect server start
prefect worker start --pool farmpulse-process-pool
prefect deployment run "FarmPulse Monitoring/farmpulse-monitoring-daily"
C:\actions-runner\run.cmd
```

## 14. URLs
| Interface | URL |
|---|---|
| API dev (Swagger) | http://127.0.0.1:8000/docs |
| API staging / production | http://127.0.0.1:8001/health, http://127.0.0.1:8002/health |
| MLflow | http://127.0.0.1:5000 |
| Prefect | http://127.0.0.1:4200 |
| Prometheus | http://127.0.0.1:9090/targets |
| Grafana | http://127.0.0.1:3001 (dashboard *FarmPulse MLOps Monitoring*) |
| GitHub Actions | https://github.com/syrinhamdouni/projet-deep_mlops/actions |

## 15. Checklist de soutenance
- [ ] Lancer Docker Desktop, la stack Compose (API + Prometheus + Grafana), `mlflow ui`, `prefect server` et le worker, et le runner GitHub.
- [ ] **Ingestion** : montrer `data/raw.dvc`, `dvc status -c -r dagshub`, et le flow Prefect *Data Lifecycle* (`NO_NEW_DATA` / `VALIDATED_NOT_IMPORTED`).
- [ ] **Entraînement** : montrer `dvc.yaml` et `params.yaml`, le dernier run CT réussi, puis dans MLflow les 3 expériences, la comparaison des runs et le run DenseNet (courbes par epoch, matrice de confusion).
- [ ] **Registry** : `FarmPulse-efficientnet_b0` v1 `@production`, avec description et `training_run_id`.
- [ ] **Déploiement** : un run CD réussi (staging puis production) et la logique de rollback dans `cd.yml`.
- [ ] **Prédiction** : `/docs` → `/predict` avec une image de test ; montrer `model_version = FarmPulse-efficientnet_b0/v1` et Grad-CAM.
- [ ] **Monitoring** : Prometheus `/targets` et `/alerts`, dashboard Grafana après quelques prédictions.
- [ ] Préparer la réponse sur les limites : validation croisée, `train_accuracy` / `val_loss` historiques, CT non déclenché par dégradation.
- [ ] Faire une première requête `/predict` avant la démo, pour éviter le démarrage à froid de 74 s.
