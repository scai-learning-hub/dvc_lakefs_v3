"""Tests for the lakeFS synchronization module."""

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from integrations.lakefs_sync import (
    SyncResult,
    _version_sort_key,
    get_all_tags,
    get_tag_commit_map,
    resolve_git_sha,
    sync_dvc_version,
)


class TestGitHelpers:
    """Tests for Git helper functions."""

    def test_resolve_git_sha_head(self):
        """resolve_git_sha('HEAD') returns a valid SHA."""
        sha = resolve_git_sha("HEAD")
        assert len(sha) == 40
        assert all(c in "0123456789abcdef" for c in sha)

    def test_resolve_git_sha_v5(self):
        """resolve_git_sha('v5') returns the v5 commit SHA."""
        sha = resolve_git_sha("v5")
        assert len(sha) == 40

    def test_get_all_tags(self):
        """get_all_tags returns v1 through v5."""
        tags = get_all_tags()
        assert "v1" in tags
        assert "v2" in tags
        assert "v3" in tags
        assert "v4" in tags
        assert "v5" in tags

    def test_get_tag_commit_map(self):
        """get_tag_commit_map maps each tag to a SHA."""
        tag_map = get_tag_commit_map()
        assert len(tag_map) >= 5
        for tag, sha in tag_map.items():
            assert len(sha) == 40

    def test_resolve_invalid_revision(self):
        """resolve_git_sha raises for invalid revision."""
        with pytest.raises(RuntimeError):
            resolve_git_sha("nonexistent_revision_xyz")


class TestVersionSortKey:
    """Tests for version tag sorting."""

    def test_sort_v1_to_v10(self):
        """Version tags sort numerically, not alphabetically."""
        tags = ["v10", "v2", "v1", "v20", "v5"]
        sorted_tags = sorted(tags, key=_version_sort_key)
        assert sorted_tags == ["v1", "v2", "v5", "v10", "v20"]

    def test_sort_non_version_tag(self):
        """Non-version tags sort after version tags."""
        tags = ["v1", "latest", "v2"]
        sorted_tags = sorted(tags, key=_version_sort_key)
        assert sorted_tags[0] == "v1"
        assert sorted_tags[1] == "v2"


class TestSyncResult:
    """Tests for SyncResult dataclass."""

    def test_to_dict(self):
        """SyncResult.to_dict returns expected structure."""
        result = SyncResult(
            project="proj-1",
            git_tag="v5",
            git_sha="abc123",
            lakefs_commit="def456",
            lakefs_tag="v5",
            status="success",
        )
        d = result.to_dict()
        assert d["project"] == "proj-1"
        assert d["git_tag"] == "v5"
        assert d["git_sha"] == "abc123"
        assert d["lakefs_commit"] == "def456"
        assert d["lakefs_tag"] == "v5"
        assert d["status"] == "success"

    def test_default_values(self):
        """SyncResult has correct defaults."""
        result = SyncResult(project="proj-1", git_tag="v1", git_sha="sha")
        assert result.status == "unknown"
        assert result.lakefs_commit is None
        assert result.verified_files == []
        assert result.missing_files == []


class TestSyncDvcVersion:
    """Tests for sync_dvc_version (without live lakeFS)."""

    def test_sync_dry_run(self, monkeypatch):
        """Dry run validates without connecting to lakeFS."""
        monkeypatch.setenv("STORAGE_BACKEND", "local")
        monkeypatch.setenv("LOCAL_STORAGE_ROOT", str(_PROJECT_ROOT / ".." / "mlops-storage-test"))
        result = sync_dvc_version(
            project_name="proj-1",
            git_revision="v5",
            version_tag="v5",
            dry_run=True,
        )
        # Dry run should not fail on connectivity
        assert result.dry_run is True
        assert result.git_sha  # Should have resolved the SHA

    def test_sync_invalid_revision(self, monkeypatch):
        """Sync with invalid revision fails."""
        monkeypatch.setenv("STORAGE_BACKEND", "local")
        with pytest.raises(RuntimeError):
            sync_dvc_version(
                project_name="proj-1",
                git_revision="nonexistent",
                version_tag="v99",
                dry_run=True,
            )
