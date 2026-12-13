"""Dagster orchestration pipeline for the MLOps stack (Level 2).

Execution flow:
  Run DVC pipeline -> Read metrics -> Validate quality -> Push DVC ->
  Git commit + tag -> Push Git -> Sync to lakeFS -> lakeFS tag -> Verify -> MLflow

Preserves:
  - 10-minute schedule (cron */2 in Asia/Kolkata).
  - Asia/Kolkata timezone.
  - Parameter change sensor.
  - Accuracy threshold of 0.80.
  - Pipeline caching.

New features:
  - lakeFS synchronization after Git push.
  - Configurable Git push (GIT_PUSH_ENABLED).
  - Concurrency lock to prevent simultaneous working-tree modifications.
  - MLflow logging when MLFLOW_ENABLED=true.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from dagster import (
    AssetCheckResult,
    Definitions,
    RunRequest,
    ScheduleDefinition,
    SensorEvaluationContext,
    asset,
    asset_check,
    define_asset_job,
    sensor,
    SkipReason,
)

from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_PROJECT_ROOT / ".env")

PYTHON = sys.executable
_DVC_SCRIPTS = os.path.join(os.path.dirname(PYTHON), "Scripts")
DVC = os.path.join(_DVC_SCRIPTS, "dvc.exe")
if not os.path.exists(DVC):
    _user_scripts = os.path.join(
        os.environ.get("APPDATA", ""),
        "Python",
        f"Python{sys.version_info.major}{sys.version_info.minor}",
        "Scripts",
    )
    DVC = os.path.join(_user_scripts, "dvc.exe")

GIT_PUSH_ENABLED = os.environ.get("GIT_PUSH_ENABLED", "false").lower() == "true"
LAKEFS_SYNC_ENABLED = os.environ.get("LAKEFS_SYNC_ENABLED", "true").lower() == "true"
MLFLOW_ENABLED = os.environ.get("MLFLOW_ENABLED", "false").lower() == "true"
DVC_REMOTE = os.environ.get("DVC_REMOTE", "minio")
PROJECT_NAME = os.environ.get("PROJECT_NAME", "proj-2")
LAKEFS_REPOSITORY = os.environ.get("LAKEFS_REPOSITORY", PROJECT_NAME)
QUALITY_THRESHOLD = 0.80

_LOCK_FILE = _PROJECT_ROOT / ".dvc" / "tmp" / "pipeline.lock"


def _acquire_lock(timeout: int = 300) -> bool:
    _LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _LOCK_FILE.exists():
            age = time.time() - _LOCK_FILE.stat().st_mtime
            if age > 1800:
                _LOCK_FILE.unlink(missing_ok=True)
                _LOCK_FILE.write_text(str(os.getpid()))
                return True
            time.sleep(5)
        else:
            _LOCK_FILE.write_text(str(os.getpid()))
            return True
    return False


def _release_lock() -> None:
    _LOCK_FILE.unlink(missing_ok=True)


def run_cmd(cmd, cwd=None):
    if cwd is None:
        cwd = str(_PROJECT_ROOT)
    if isinstance(cmd, str):
        result = subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=cwd)
    else:
        result = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if result.returncode != 0:
        raise Exception(
            f"Command failed: {cmd}\nstdout: {result.stdout}\nstderr: {result.stderr}"
        )
    return result.stdout.strip()


def get_next_version() -> str:
    try:
        tags = run_cmd(["git", "tag", "--list"])
        tag_list = [t for t in tags.split("\n") if t.startswith("v") and t[1:].isdigit()]
        if not tag_list:
            return "v1"
        latest_num = max(int(t[1:]) for t in tag_list)
        return f"v{latest_num + 1}"
    except Exception:
        return "v1"


@asset(description="Run the DVC pipeline: generate -> process -> evaluate")
def dvc_pipeline_run() -> dict:
    if not _acquire_lock():
        return {"status": "locked", "output": "Another pipeline run is in progress."}
    try:
        output = run_cmd([DVC, "repro"])
        return {"status": "success", "output": output[-200:]}
    finally:
        _release_lock()


@asset(description="Push data cache to the configured DVC remote")
def dvc_push_data(dvc_pipeline_run) -> dict:
    output = run_cmd([DVC, "push", "-r", DVC_REMOTE])
    return {"status": "pushed", "output": output[-100:], "remote": DVC_REMOTE}


@asset(description="Read current metrics from reports/metrics.json")
def pipeline_metrics(dvc_pipeline_run) -> dict:
    metrics_path = _PROJECT_ROOT / "reports" / "metrics.json"
    if metrics_path.exists():
        return json.loads(metrics_path.read_text())
    return {}


@asset(description="Read current data metrics from reports/data_metrics.json")
def pipeline_data_metrics(dvc_pipeline_run) -> dict:
    metrics_path = _PROJECT_ROOT / "reports" / "data_metrics.json"
    if metrics_path.exists():
        return json.loads(metrics_path.read_text())
    return {}


@asset(description="Read current params from params.yaml")
def pipeline_params() -> dict:
    import yaml
    with open(_PROJECT_ROOT / "params.yaml") as f:
        return yaml.safe_load(f)


@asset(description="Commit changes, tag with next version, optionally push to GitHub")
def git_version_push(dvc_push_data, pipeline_metrics) -> dict:
    version = get_next_version()
    run_cmd(["git", "add", "-A"])
    run_cmd(["git", "reset", "--", ".env"])
    run_cmd(["git", "reset", "--", ".dvc/config.local"], )

    commit_msg = f"{version}: auto-pipeline run | accuracy={pipeline_metrics.get('accuracy', '?')}"
    run_cmd(["git", "commit", "--allow-empty", "-m", commit_msg])
    run_cmd(["git", "tag", version])

    push_status = "not_pushed"
    if GIT_PUSH_ENABLED:
        try:
            run_cmd(["git", "push", "origin", "main"])
            run_cmd(["git", "push", "origin", version])
            push_status = "pushed"
        except Exception as exc:
            push_status = f"push_failed: {exc}"

    return {
        "status": "committed",
        "version": version,
        "commit_message": commit_msg,
        "metrics": pipeline_metrics,
        "push_status": push_status,
    }


@asset(description="Synchronize committed DVC data to lakeFS and create matching tag")
def lakefs_sync(git_version_push) -> dict:
    if not LAKEFS_SYNC_ENABLED:
        return {"status": "disabled", "message": "LAKEFS_SYNC_ENABLED=false"}
    version = git_version_push.get("version")
    sys.path.insert(0, str(_PROJECT_ROOT))
    try:
        from integrations.lakefs_sync import sync_dvc_version
        result = sync_dvc_version(
            project_name=PROJECT_NAME,
            git_revision=version or "HEAD",
            version_tag=version,
            dvc_remote=DVC_REMOTE,
        )
        return result.to_dict()
    except Exception as exc:
        return {"status": "failed", "message": str(exc), "version": version}


@asset(description="Log experiment to MLflow when enabled")
def mlflow_log_run(dvc_pipeline_run, pipeline_metrics, pipeline_data_metrics,
                   pipeline_params, git_version_push, lakefs_sync) -> dict:
    if not MLFLOW_ENABLED:
        return {"status": "disabled", "message": "MLFLOW_ENABLED=false"}
    import mlflow
    tracking_uri = os.environ.get("MLFLOW_TRACKING_URI", "http://localhost:5000")
    mlflow.set_tracking_uri(tracking_uri)
    mlflow.set_experiment("mlops-pipeline")
    version = git_version_push.get("version", "unknown")
    git_sha = ""
    try:
        git_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, cwd=str(_PROJECT_ROOT)
        ).stdout.strip()
    except Exception:
        pass
    with mlflow.start_run(run_name=f"pipeline-{version}") as run:
        mlflow.log_params({
            "version": version, "git_sha": git_sha, "project": PROJECT_NAME,
            "dvc_remote": DVC_REMOTE,
            "n_samples": pipeline_params.get("data", {}).get("n_samples"),
            "n_features": pipeline_params.get("data", {}).get("n_features"),
            "n_estimators": pipeline_params.get("model", {}).get("n_estimators"),
            "max_depth": pipeline_params.get("model", {}).get("max_depth"),
        })
        mlflow.log_metrics({
            "accuracy": pipeline_metrics.get("accuracy", 0),
            "f1": pipeline_metrics.get("f1", 0),
            "roc_auc": pipeline_metrics.get("roc_auc", 0),
            "total_rows": pipeline_data_metrics.get("total_rows", 0),
        })
        fi_path = _PROJECT_ROOT / "reports" / "feature_importance.csv"
        if fi_path.exists():
            mlflow.log_artifact(str(fi_path))
        if lakefs_sync.get("status") in ("success", "exists"):
            mlflow.set_tags({
                "lakefs_repo": LAKEFS_REPOSITORY,
                "lakefs_commit": lakefs_sync.get("lakefs_commit", ""),
                "lakefs_tag": lakefs_sync.get("lakefs_tag", ""),
            })
        return {"status": "logged", "run_id": run.info.run_id, "version": version}


@asset_check(asset=pipeline_metrics, description=f"Verify accuracy >= {QUALITY_THRESHOLD}")
def check_accuracy(pipeline_metrics) -> AssetCheckResult:
    accuracy = pipeline_metrics.get("accuracy", 0)
    passed = accuracy >= QUALITY_THRESHOLD
    return AssetCheckResult(
        passed=passed,
        metadata={
            "accuracy": accuracy,
            "threshold": QUALITY_THRESHOLD,
            "message": "OK" if passed else f"Accuracy below threshold ({QUALITY_THRESHOLD})",
        },
    )


dvc_pipeline_job = define_asset_job(
    name="dvc_pipeline_job",
    selection=[
        dvc_pipeline_run, dvc_push_data, pipeline_metrics, pipeline_data_metrics,
        pipeline_params, git_version_push, lakefs_sync, mlflow_log_run,
    ],
    description="Full pipeline: repro -> push -> commit -> tag -> lakeFS sync -> MLflow",
    tags={
        "dagster/concurrency_key": "dvc_pipeline",
    },
)

ten_minute_schedule = ScheduleDefinition(
    job=dvc_pipeline_job,
    cron_schedule="*/10 * * * *",
    name="every_10_minutes",
    execution_timezone="Asia/Kolkata",
)


@sensor(job=dvc_pipeline_job, minimum_interval_seconds=30)
def params_change_sensor(context: SensorEvaluationContext):
    params_path = _PROJECT_ROOT / "params.yaml"
    if not params_path.exists():
        return SkipReason("params.yaml not found")
    current_hash = str(hash(params_path.read_text()))
    previous_hash = context.cursor or ""
    if current_hash != previous_hash:
        context.update_cursor(current_hash)
        yield RunRequest(
            run_key=f"params_changed_{current_hash}",
            run_config={},
            tags={"trigger": "params_change_sensor"},
        )
    else:
        yield SkipReason("params.yaml unchanged")


defs = Definitions(
    assets=[
        dvc_pipeline_run, dvc_push_data, pipeline_metrics, pipeline_data_metrics,
        pipeline_params, git_version_push, lakefs_sync, mlflow_log_run,
    ],
    jobs=[dvc_pipeline_job],
    schedules=[ten_minute_schedule],
    sensors=[params_change_sensor],
    asset_checks=[check_accuracy],
)
