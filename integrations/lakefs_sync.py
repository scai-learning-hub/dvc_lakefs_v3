"""DVC-to-lakeFS synchronization module.

This module bridges DVC's data versioning with lakeFS's browsable
dataset snapshots using the official ``dvc-to-lakefs`` importer.

Key responsibilities:
  - Validate the target Git commit exists.
  - Validate DVC objects for that commit are present (local cache or remote).
  - Validate storage compatibility between DVC and lakeFS.
  - Execute the official DVC-to-lakeFS import for a given Git revision.
  - Capture the resulting lakeFS commit ID.
  - Create a matching lakeFS version tag.
  - Verify expected dataset files are visible at logical paths.
  - Implement idempotency: retries reuse existing snapshots/tags.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .storage import (
    StorageConfig,
    check_lakefs,
    check_storage,
    configure_dvc_remote,
    create_lakefs_repo,
    ensure_bucket,
    lakefs_create_tag,
    lakefs_endpoint,
    lakefs_get_commit,
    lakefs_repo_exists,
    lakefs_verify_files,
    run_dvc,
)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_EXPECTED_DATASET_FILES = [
    "data/raw/dataset.csv",
    "data/processed/train.csv",
    "data/processed/test.csv",
]


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------

@dataclass
class SyncResult:
    project: str
    git_tag: Optional[str]
    git_sha: str
    lakefs_commit: Optional[str] = None
    lakefs_tag: Optional[str] = None
    status: str = "unknown"  # success | exists | failed | skipped
    message: str = ""
    dry_run: bool = False
    verified_files: List[str] = field(default_factory=list)
    missing_files: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "project": self.project,
            "git_tag": self.git_tag,
            "git_sha": self.git_sha,
            "lakefs_commit": self.lakefs_commit,
            "lakefs_tag": self.lakefs_tag,
            "status": self.status,
            "message": self.message,
            "dry_run": self.dry_run,
            "verified_files": self.verified_files,
            "missing_files": self.missing_files,
        }


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------

def _git(args: list[str], cwd: Optional[str] = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git"] + args,
        capture_output=True,
        text=True,
        cwd=cwd or str(_PROJECT_ROOT),
        check=check,
    )


def resolve_git_sha(git_revision: str) -> str:
    """Resolve a Git tag or revision to a full commit SHA."""
    result = _git(["rev-parse", git_revision], check=False)
    if result.returncode != 0:
        raise RuntimeError(f"Cannot resolve Git revision '{git_revision}': {result.stderr}")
    return result.stdout.strip()


def get_tag_commit_map() -> Dict[str, str]:
    """Return a mapping of Git tag -> commit SHA for all version tags."""
    result = _git(["tag", "--list", "--format=%(refname:short) %(objectname)"], check=False)
    tags: Dict[str, str] = {}
    for line in (result.stdout or "").strip().splitlines():
        parts = line.strip().split()
        if len(parts) == 2:
            tags[parts[0]] = parts[1]
    return tags


def get_all_tags() -> List[str]:
    result = _git(["tag", "--list"], check=False)
    return [t.strip() for t in (result.stdout or "").splitlines() if t.strip()]


# ---------------------------------------------------------------------------
# DVC helpers
# ---------------------------------------------------------------------------

def validate_dvc_objects(git_revision: str, remote: Optional[str] = None) -> Dict[str, Any]:
    """Check whether DVC objects for a Git revision are available.

    Uses ``dvc status -c`` to check the remote and local cache.
    """
    # Checkout the lock file at the revision to inspect expected hashes
    result = _git(["show", f"{git_revision}:dvc.lock"], check=False)
    if result.returncode != 0:
        return {"ok": False, "message": "dvc.lock not found at this revision", "missing": []}

    # Check DVC status against the remote
    status_args = ["status", "-c"]
    if remote:
        status_args.extend(["-r", remote])
    status_result = run_dvc(status_args, check=False)
    output = status_result.stdout + status_result.stderr

    # If status reports nothing to push, objects are available
    if "is up to date" in output.lower() or not output.strip():
        return {"ok": True, "message": "All DVC objects available", "missing": []}

    # Parse missing objects
    missing = []
    for line in output.splitlines():
        if "missing" in line.lower():
            missing.append(line.strip())

    if missing:
        return {"ok": False, "message": "Some DVC objects are missing", "missing": missing}
    return {"ok": True, "message": "DVC objects available", "missing": []}


# ---------------------------------------------------------------------------
# dvc-to-lakeFS importer
# ---------------------------------------------------------------------------

def _python_bin() -> str:
    return sys.executable


def run_dvc_to_lakefs(
    repo_path: str,
    lakefs_uri: str,
    remote: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Run the official ``python -m dvc_to_lakefs`` importer.

    Returns a dict with stdout, stderr, returncode, and parsed commit
    information if available.
    """
    cmd = [_python_bin(), "-m", "dvc_to_lakefs", repo_path, lakefs_uri]
    if remote:
        cmd.extend(["--remote", remote])
    if dry_run:
        cmd.append("--dry-run")

    # The lakefs SDK reads LAKECTL_* env vars — propagate our LAKEFS_* settings
    env = os.environ.copy()
    if "LAKEFS_ENDPOINT" in env and "LAKECTL_SERVER_ENDPOINT_URL" not in env:
        env["LAKECTL_SERVER_ENDPOINT_URL"] = env["LAKEFS_ENDPOINT"]
    if "LAKEFS_ACCESS_KEY_ID" in env and "LAKECTL_CREDENTIALS_ACCESS_KEY_ID" not in env:
        env["LAKECTL_CREDENTIALS_ACCESS_KEY_ID"] = env["LAKEFS_ACCESS_KEY_ID"]
    if "LAKEFS_SECRET_ACCESS_KEY" in env and "LAKECTL_CREDENTIALS_SECRET_ACCESS_KEY" not in env:
        env["LAKECTL_CREDENTIALS_SECRET_ACCESS_KEY"] = env["LAKEFS_SECRET_ACCESS_KEY"]

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        cwd=repo_path,
        check=False,
        env=env,
    )

    # Try to extract lakeFS commit ID from output
    commit_id = None
    # The importer prints: "Imported 3 objects to lakefs://proj-1/main (commit 905d92ab2cde)"
    commit_match = re.search(r'commit\s+([0-9a-f]{12,64})', result.stdout + result.stderr)
    if commit_match:
        commit_id = commit_match.group(1)

    return {
        "returncode": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "commit_id": commit_id,
    }


# ---------------------------------------------------------------------------
# Temporary worktree mechanism for historical tags
# ---------------------------------------------------------------------------

def create_temp_worktree(git_revision: str, tag: str) -> str:
    """Create a temporary Git worktree at a specific revision.

    The dvc-to-lakefs importer only imports the current branch HEAD.
    To import a historical tag, we create a temporary worktree with
    a temporary branch pointing at the tag's commit, so the tag's
    commit becomes the HEAD of that worktree.

    We also copy the current .dvc/config and .dvc/config.local into
    the worktree and commit the config change, because historical
    commits only have the DagsHub remote in their .dvc/config.

    Returns the path to the temporary worktree.
    """
    import shutil

    sha = resolve_git_sha(git_revision)
    temp_branch = f"_lakefs_sync_{tag}_{sha[:8]}"
    worktree_dir = tempfile.mkdtemp(prefix=f"lakefs_sync_{tag}_")

    # Create a temporary branch at the commit and a worktree for it
    _git(["worktree", "add", "-B", temp_branch, worktree_dir, sha], check=True)

    # Copy current .dvc/config and .dvc/config.local into the worktree.
    # Historical commits only have the DagsHub remote — we need MinIO.
    dvc_dir = Path(worktree_dir) / ".dvc"
    for fname in ["config", "config.local"]:
        src = _PROJECT_ROOT / ".dvc" / fname
        dst = dvc_dir / fname
        if src.exists():
            shutil.copy2(str(src), str(dst))

    # Commit the config change so the importer sees it when it
    # does repo.switch(branch) and reads .dvc/config from git.
    _git(["add", ".dvc/config"], cwd=worktree_dir, check=False)
    _git(["commit", "-m", "fix dvc config for lakefs import"], cwd=worktree_dir, check=False)

    return worktree_dir


def cleanup_temp_worktree(worktree_dir: str) -> None:
    """Remove a temporary worktree and its branch."""
    # Extract branch name from the worktree's HEAD
    result = _git(["branch", "--list", "--format=%(refname:short)"], check=False)
    # Find the _lakefs_sync_ branch
    branch = None
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("_lakefs_sync_"):
            branch = line
            break

    # Also clean up the lakeFS branch created by the importer
    if branch:
        try:
            import requests
            from .storage import _lakefs_headers, lakefs_endpoint
            requests.delete(
                f"{lakefs_endpoint()}/api/v1/repositories/{os.environ.get('LAKEFS_REPOSITORY', 'proj-1')}/branches/{branch}",
                headers=_lakefs_headers(),
                timeout=10,
            )
        except Exception:
            pass

    _git(["worktree", "remove", "--force", worktree_dir], check=False)
    if branch and branch.startswith("_lakefs_sync_"):
        _git(["branch", "-D", branch], check=False)


# ---------------------------------------------------------------------------
# Core synchronization function
# ---------------------------------------------------------------------------

def sync_dvc_version(
    project_name: Optional[str] = None,
    git_revision: str = "HEAD",
    version_tag: Optional[str] = None,
    dvc_remote: Optional[str] = None,
    dry_run: bool = False,
    cfg: Optional[StorageConfig] = None,
) -> SyncResult:
    """Synchronize a DVC version snapshot to lakeFS.

    Steps:
      1. Validate the target Git commit.
      2. Validate DVC objects exist.
      3. Validate storage compatibility.
      4. Resolve the lakeFS repository.
      5. Execute/validate the DVC-to-lakeFS import.
      6. Capture the lakeFS commit ID.
      7. Create a matching lakeFS tag.
      8. Verify expected dataset files.
      9. Return structured results.

    Idempotency: if the tag already exists and points to a commit
    that has correct files, returns ``status="exists"``.
    """
    cfg = cfg or StorageConfig.from_env()
    project = project_name or cfg.project_name
    lakefs_repo = os.environ.get("LAKEFS_REPOSITORY", project)

    git_sha = resolve_git_sha(git_revision)
    tag = version_tag or git_revision
    result = SyncResult(project=project, git_tag=tag, git_sha=git_sha, dry_run=dry_run)

    # Step 1: Validate Git commit (done above via resolve_git_sha)

    # Step 2: Validate DVC objects
    dvc_check = validate_dvc_objects(git_revision, dvc_remote or cfg.dvc_remote)
    if not dvc_check["ok"] and not dry_run:
        result.status = "failed"
        result.message = f"DVC objects missing: {dvc_check['missing']}"
        return result

    # Step 3: Validate storage compatibility
    storage_check = check_storage(cfg)
    if not storage_check["ok"] and not dry_run:
        result.status = "failed"
        result.message = f"Storage check failed: {storage_check['message']}"
        return result

    # Step 4: Validate lakeFS connectivity
    lakefs_check = check_lakefs()
    if not lakefs_check["ok"] and not dry_run:
        result.status = "failed"
        result.message = f"lakeFS check failed: {lakefs_check['message']}"
        return result

    # Step 5: Ensure lakeFS repository exists
    if not dry_run:
        if not lakefs_repo_exists(lakefs_repo):
            namespace = cfg.lakefs_storage_namespace(lakefs_repo)
            create_lakefs_repo(lakefs_repo, namespace)

    # Step 6: Check idempotency — does the tag already exist?
    if not dry_run:
        import requests
        from .storage import _lakefs_headers
        tag_resp = requests.get(
            f"{lakefs_endpoint()}/api/v1/repositories/{lakefs_repo}/tags/{tag}",
            headers=_lakefs_headers(),
            timeout=10,
        )
        if tag_resp.status_code == 200:
            existing_commit = tag_resp.json().get("commit_id")
            # Verify files exist at this commit
            verify = lakefs_verify_files(lakefs_repo, existing_commit, _EXPECTED_DATASET_FILES)
            if verify["ok"]:
                result.lakefs_commit = existing_commit
                result.lakefs_tag = tag
                result.status = "exists"
                result.message = "Snapshot already synchronized"
                result.verified_files = verify["found"]
                return result
            # Tag exists but files missing — fail, don't overwrite
            result.status = "failed"
            result.message = (
                f"Tag '{tag}' exists (commit {existing_commit}) but "
                f"expected files are missing: {verify['missing']}"
            )
            return result

    # Step 7: Execute DVC-to-lakeFS import
    # If git_revision is HEAD, import directly from the working tree.
    # Otherwise, use a temporary worktree to make the historical commit the HEAD.
    lakefs_uri = f"lakefs://{lakefs_repo}"

    use_worktree = git_revision != "HEAD" and not _is_current_head(git_sha)

    if use_worktree and not dry_run:
        worktree_dir = create_temp_worktree(git_revision, tag)
        try:
            # Ensure DVC data is pulled into the worktree
            run_dvc(["pull"], cwd=worktree_dir, check=False)
            import_result = run_dvc_to_lakefs(
                worktree_dir, lakefs_uri,
                remote=dvc_remote or cfg.dvc_remote,
                dry_run=dry_run,
            )
        finally:
            cleanup_temp_worktree(worktree_dir)
    else:
        import_result = run_dvc_to_lakefs(
            str(_PROJECT_ROOT), lakefs_uri,
            remote=dvc_remote or cfg.dvc_remote,
            dry_run=dry_run,
        )

    if import_result["returncode"] != 0 and not dry_run:
        result.status = "failed"
        result.message = (
            f"dvc-to-lakefs import failed (rc={import_result['returncode']}): "
            f"{import_result['stderr'][:500]}"
        )
        return result

    if dry_run:
        result.status = "success"
        result.message = "Dry-run validation completed"
        return result

    # Step 8: Capture lakeFS commit ID
    lakefs_commit = import_result.get("commit_id")
    if not lakefs_commit:
        # Try to get the latest commit on the main branch via the API
        try:
            import requests
            from .storage import _lakefs_headers
            branch_resp = requests.get(
                f"{lakefs_endpoint()}/api/v1/repositories/{lakefs_repo}/branches/main",
                headers=_lakefs_headers(),
                timeout=10,
            )
            if branch_resp.status_code == 200:
                lakefs_commit = branch_resp.json().get("commit_id")
        except Exception:
            pass

    if not lakefs_commit:
        result.status = "failed"
        result.message = "Could not determine lakeFS commit ID after import"
        return result

    result.lakefs_commit = lakefs_commit

    # Step 9: Create matching lakeFS tag
    tag_result = lakefs_create_tag(lakefs_repo, lakefs_commit, tag)
    result.lakefs_tag = tag

    # Step 10: Verify expected dataset files
    verify = lakefs_verify_files(lakefs_repo, lakefs_commit, _EXPECTED_DATASET_FILES)
    result.verified_files = verify["found"]
    result.missing_files = verify["missing"]

    if verify["ok"]:
        result.status = "success"
        result.message = "Synchronization completed and verified"
    else:
        result.status = "failed"
        result.message = f"Synchronized but missing files: {verify['missing']}"

    return result


def _is_current_head(sha: str) -> bool:
    """Check whether the given SHA is the current HEAD."""
    result = _git(["rev-parse", "HEAD"], check=False)
    return result.stdout.strip() == sha


# ---------------------------------------------------------------------------
# Convenience: sync all historical tags
# ---------------------------------------------------------------------------

def sync_all_tags(
    project_name: Optional[str] = None,
    dvc_remote: Optional[str] = None,
    dry_run: bool = False,
    cfg: Optional[StorageConfig] = None,
) -> List[SyncResult]:
    """Synchronize all Git version tags (v1, v2, ...) to lakeFS."""
    cfg = cfg or StorageConfig.from_env()
    tags = sorted(get_all_tags(), key=_version_sort_key)
    results: List[SyncResult] = []
    for tag in tags:
        if not re.match(r"^v\d+$", tag):
            continue
        res = sync_dvc_version(
            project_name=project_name,
            git_revision=tag,
            version_tag=tag,
            dvc_remote=dvc_remote,
            dry_run=dry_run,
            cfg=cfg,
        )
        results.append(res)
    return results


def _version_sort_key(tag: str) -> tuple:
    m = re.match(r"^v(\d+)$", tag)
    return (int(m.group(1)) if m else 999, tag)
