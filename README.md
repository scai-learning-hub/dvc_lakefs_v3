# MLOps Lab — DVC + lakeFS Data Versioning

**Level 1 — Data versioning and browsing with DVC and lakeFS.**

No Dagster. No MLflow. Just DVC for data versioning, MinIO for storage, and lakeFS for browsing.

## Author

**Vivek** — School of Core AI

---

## What You Will Learn

- How DVC tracks data with content-addressed hashes
- How to push/pull data artifacts to MinIO (S3-compatible storage)
- How lakeFS imports DVC snapshots and shows them at logical file paths
- How to browse historical dataset versions in the lakeFS web UI
- How to preview CSV files and run DuckDB queries on dataset versions
- How to compare changes between dataset versions
- How to rollback to any version using Git + DVC

## Architecture (Level 1)

```
GitHub          Source code, Git commits, Git tags
DVC             Data versioning, hashing, pipeline dependencies
lakeFS          Dataset browser UI, version tags, CSV preview, DuckDB
MinIO           S3-compatible physical storage (shared by DVC + lakeFS)
```

### Service Ports

| Service   | Port  | URL                       |
|-----------|-------|---------------------------|
| lakeFS    | 8000  | http://localhost:8000     |
| MinIO API | 9000  | http://localhost:9000     |
| MinIO UI  | 9001  | http://localhost:9001     |

---

## Prerequisites

- Python 3.10+
- Git
- Docker Desktop

---

## Step-by-Step Setup

### Step 1: Install Dependencies

```bash
pip install -r requirements.txt
```

### Step 2: Configure Environment

```bash
copy .env.example .env
```

Edit `.env`:

```env
PROJECT_NAME=proj-1
STORAGE_BACKEND=minio
DVC_REMOTE=minio
MINIO_ACCESS_KEY=minioadmin
MINIO_SECRET_KEY=minioadmin
MINIO_BUCKET=mlops-storage
LAKECTL_SERVER_ENDPOINT_URL=http://localhost:8000
LAKECTL_CREDENTIALS_ACCESS_KEY_ID=AKIAIOSFOLKFSSAMPLES
LAKECTL_CREDENTIALS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY
LAKEFS_REPOSITORY=proj-1
```

### Step 3: Start Docker — MinIO + lakeFS

```bash
docker compose -f docker/compose.lakefs.yml --env-file .env up -d
docker compose -f docker/compose.lakefs.yml ps
```

Wait for both `mlops-minio` and `mlops-lakefs` to show `healthy`.

### Step 4: Create lakeFS Admin (first time only)

```bash
docker exec mlops-lakefs lakefs superuser -c /home/lakefs/.lakefs.yaml --user-name admin --access-key-id AKIAIOSFOLKFSSAMPLES --secret-access-key "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
```

### Step 5: Configure DVC Storage

```bash
python scripts/configure_storage.py --backend minio
```

### Step 6: Run the DVC Pipeline

```bash
dvc repro
dvc status
dvc metrics show
dvc push -r minio
```

The pipeline has three stages:

| Stage | Script | Output |
|-------|--------|--------|
| Generate | `src/generate_data.py` | `data/raw/dataset.csv` |
| Process | `src/process_data.py` | `data/processed/train.csv`, `test.csv` |
| Evaluate | `src/evaluate.py` | `reports/metrics.json`, `reports/feature_importance.csv` |

Expected metrics:

```
accuracy: 0.9375
f1: 0.9432
roc_auc: 0.9907
```

### Step 7: Initialize lakeFS Project

```bash
python scripts/init_project.py --project proj-1
```

### Step 8: Sync Data to lakeFS

```bash
# Sync the current version
python scripts/sync_version.py --tag v1
```

### Step 9: Browse Data in lakeFS

1. Open http://localhost:8000
2. Login: `AKIAIOSFOLKFSSAMPLES` / `wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY`
3. Click **proj-1**
4. Navigate to `data/raw/dataset.csv`
5. Click the file to see:
   - **CSV preview** — 20 rows displayed automatically
   - **DuckDB query box** — run SQL on the CSV
   - **File size** — shown in the file listing
   - **Download button** — download the file

### Step 10: Create Multiple Versions

Change parameters and create new versions:

```bash
# Edit params.yaml — change n_samples from 800 to 1000
notepad params.yaml

# Run pipeline
dvc repro
dvc push -r minio

# Commit and tag
git add -A
git reset .env
git commit -m "v2: changed n_samples to 1000"
git tag v2

# Sync to lakeFS
python scripts/sync_version.py --tag v2
```

Repeat for v3, v4, etc. with different parameter changes.

### Step 11: Browse Historical Versions

In lakeFS (http://localhost:8000):

1. Click **proj-1** → **Tags** tab
2. You'll see all version tags: v1, v2, v3, ...
3. Click any tag to switch to that version
4. Navigate to `data/raw/dataset.csv` — the data is different at each version
5. Use the **Compare** tab to diff between two versions

### Step 12: Migrate Git Remote to GitHub (Optional)

```bash
python scripts/migrate_git_remote.py --github-url https://github.com/youruser/yourrepo.git
python scripts/migrate_git_remote.py --github-url https://github.com/youruser/yourrepo.git --push
```

### Step 13: Rollback to Any Version

```bash
# List all versions
git tag

# Rollback to v2
git checkout v2
dvc checkout

# Verify
dvc metrics show

# Go back to latest
git checkout main
dvc checkout
```

### Step 14: Run Tests

```bash
pytest tests/ -v
```

### Step 15: Verify Setup

```bash
python scripts/verify_setup.py
```

### Shutdown

```bash
docker compose -f docker/compose.lakefs.yml down
# Do NOT use "down -v" — it destroys persistent data
```

---

## Project Structure

```
project/
├── .dvc/                        # DVC configuration
├── .env.example                 # Configuration template
├── .gitignore
├── data/
│   ├── raw/dataset.csv          # DVC-tracked
│   └── processed/
│       ├── train.csv
│       └── test.csv
├── reports/
│   ├── metrics.json
│   ├── data_metrics.json
│   └── feature_importance.csv
├── src/
│   ├── generate_data.py         # Stage 1: data generation
│   ├── process_data.py          # Stage 2: train/test split
│   └── evaluate.py              # Stage 3: model evaluation
├── integrations/
│   ├── __init__.py
│   ├── storage.py               # Storage abstraction
│   └── lakefs_sync.py           # DVC-to-lakeFS sync
├── scripts/
│   ├── init_project.py
│   ├── configure_storage.py
│   ├── migrate_git_remote.py
│   ├── migrate_history.py
│   ├── sync_version.py
│   └── verify_setup.py
├── docker/
│   ├── compose.minio.yml
│   ├── compose.lakefs.yml
│   └── lakefs.yaml
├── config/
│   ├── storage.local.yaml
│   ├── storage.minio.yaml
│   └── storage.s3.yaml
├── tests/
│   ├── test_storage.py
│   ├── test_lakefs_sync.py
│   └── test_versioning.py
├── params.yaml
├── dvc.yaml
├── dvc.lock
├── requirements.txt
├── commands_step_by_step.txt
└── README.md
```

---

## Assignment — Cloud Storage Migration

Switch from MinIO to AWS S3:

```bash
# 1. Set in .env:
STORAGE_BACKEND=s3
DVC_REMOTE=s3
AWS_REGION=us-east-1
AWS_ACCESS_KEY_ID=<your-key>
AWS_SECRET_ACCESS_KEY=<your-secret>
S3_BUCKET=<your-bucket>

# 2. Create bucket
aws s3 mb s3://<your-bucket>

# 3. Reconfigure
python scripts/configure_storage.py --backend s3

# 4. Push to S3
dvc push -r s3

# 5. New lakeFS repo
python scripts/init_project.py --project proj-1-s3

# 6. Re-sync
python scripts/migrate_history.py
```

The pipeline (`dvc repro`) works identically — only storage changed.
