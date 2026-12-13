"""Tests for DVC and Git versioning integrity."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))


def git(args, cwd=None):
    return subprocess.run(
        ["git"] + args,
        capture_output=True, text=True,
        cwd=cwd or str(_PROJECT_ROOT),
    )


class TestGitHistory:
    """Verify Git history and tags are preserved."""

    def test_git_repo_exists(self):
        """The .git directory exists."""
        assert (_PROJECT_ROOT / ".git").exists()

    def test_has_five_version_tags(self):
        """Tags v1 through v5 exist."""
        result = git(["tag", "--list"])
        tags = [t.strip() for t in result.stdout.splitlines() if t.strip()]
        for expected in ["v1", "v2", "v3", "v4", "v5"]:
            assert expected in tags, f"Missing tag {expected}"

    def test_main_branch_exists(self):
        """The main branch exists."""
        result = git(["branch", "--list", "main"])
        assert "main" in result.stdout

    def test_git_log_has_commits(self):
        """Git log has at least 5 commits."""
        result = git(["log", "--oneline"])
        commits = [c for c in result.stdout.strip().splitlines() if c]
        assert len(commits) >= 5

    def test_latest_tag_points_at_head(self):
        """The latest version tag (highest v-number) points at HEAD."""
        result = git(["tag", "--list"])
        tags = [t.strip() for t in result.stdout.splitlines() if t.strip()]
        version_tags = [t for t in tags if t.startswith("v") and t[1:].isdigit()]
        assert version_tags, "No version tags found"
        latest_tag = max(version_tags, key=lambda t: int(t[1:]))
        head_sha = git(["rev-parse", "HEAD"]).stdout.strip()
        latest_sha = git(["rev-parse", latest_tag]).stdout.strip()
        assert head_sha == latest_sha, f"HEAD ({head_sha[:12]}) != {latest_tag} ({latest_sha[:12]})"


class TestDVCConfig:
    """Verify DVC configuration."""

    def test_dvc_initialized(self):
        """DVC is initialized (.dvc/config exists)."""
        assert (_PROJECT_ROOT / ".dvc" / "config").exists()

    def test_dvc_yaml_exists(self):
        """dvc.yaml exists and has three stages."""
        assert (_PROJECT_ROOT / "dvc.yaml").exists()
        import yaml
        with open(_PROJECT_ROOT / "dvc.yaml") as f:
            dvc_config = yaml.safe_load(f)
        stages = dvc_config.get("stages", {})
        assert "generate" in stages
        assert "process" in stages
        assert "evaluate" in stages

    def test_dvc_lock_exists(self):
        """dvc.lock exists."""
        assert (_PROJECT_ROOT / "dvc.lock").exists()

    def test_dagshub_remote_preserved(self):
        """DagsHub remote is preserved as a reference."""
        result = subprocess.run(
            [sys.executable, "-m", "dvc", "remote", "list"],
            capture_output=True, text=True, cwd=str(_PROJECT_ROOT),
        )
        assert "dagshub" in result.stdout

    def test_minio_remote_configured(self):
        """MinIO remote is configured."""
        result = subprocess.run(
            [sys.executable, "-m", "dvc", "remote", "list"],
            capture_output=True, text=True, cwd=str(_PROJECT_ROOT),
        )
        assert "minio" in result.stdout


class TestPipelineFiles:
    """Verify pipeline script files exist and have expected content."""

    def test_generate_data_exists(self):
        assert (_PROJECT_ROOT / "src" / "generate_data.py").exists()

    def test_process_data_exists(self):
        assert (_PROJECT_ROOT / "src" / "process_data.py").exists()

    def test_evaluate_exists(self):
        assert (_PROJECT_ROOT / "src" / "evaluate.py").exists()

    def test_params_yaml_exists(self):
        assert (_PROJECT_ROOT / "params.yaml").exists()
        import yaml
        with open(_PROJECT_ROOT / "params.yaml") as f:
            params = yaml.safe_load(f)
        assert "data" in params
        assert "model" in params
        assert params["data"]["n_samples"] == 800
        assert params["data"]["n_features"] == 10
        assert params["model"]["n_estimators"] == 200

    def test_reports_exist(self):
        """Report files exist with expected metrics."""
        metrics_path = _PROJECT_ROOT / "reports" / "metrics.json"
        assert metrics_path.exists()
        metrics = json.loads(metrics_path.read_text())
        assert "accuracy" in metrics
        assert "f1" in metrics
        assert "roc_auc" in metrics

    def test_data_files_exist(self):
        """Dataset files exist."""
        assert (_PROJECT_ROOT / "data" / "raw" / "dataset.csv").exists()
        assert (_PROJECT_ROOT / "data" / "processed" / "train.csv").exists()
        assert (_PROJECT_ROOT / "data" / "processed" / "test.csv").exists()


class TestOrchestration:
    """Verify Dagster pipeline file."""

    def test_pipeline_py_exists(self):
        assert (_PROJECT_ROOT / "orchestration" / "pipeline.py").exists()

    def test_pipeline_has_job(self):
        """Pipeline defines dvc_pipeline_job."""
        content = (_PROJECT_ROOT / "orchestration" / "pipeline.py").read_text()
        assert "dvc_pipeline_job" in content
        assert "define_asset_job" in content

    def test_pipeline_has_schedule(self):
        """Pipeline has the every_10_minutes schedule."""
        content = (_PROJECT_ROOT / "orchestration" / "pipeline.py").read_text()
        assert "every_10_minutes" in content
        assert "Asia/Kolkata" in content

    def test_pipeline_has_sensor(self):
        """Pipeline has params_change_sensor."""
        content = (_PROJECT_ROOT / "orchestration" / "pipeline.py").read_text()
        assert "params_change_sensor" in content

    def test_pipeline_has_quality_check(self):
        """Pipeline has accuracy check with 0.80 threshold."""
        content = (_PROJECT_ROOT / "orchestration" / "pipeline.py").read_text()
        assert "check_accuracy" in content
        assert "0.80" in content or "0.8" in content

    def test_pipeline_has_lakefs_sync(self):
        """Pipeline includes lakeFS synchronization."""
        content = (_PROJECT_ROOT / "orchestration" / "pipeline.py").read_text()
        assert "lakefs_sync" in content

    def test_pipeline_has_concurrency_lock(self):
        """Pipeline has concurrency lock mechanism."""
        content = (_PROJECT_ROOT / "orchestration" / "pipeline.py").read_text()
        assert "_acquire_lock" in content
        assert "_release_lock" in content
