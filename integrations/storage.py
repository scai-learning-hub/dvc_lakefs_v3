"""Storage abstraction for local filesystem, MinIO, and AWS S3.

This module centralizes all storage configuration so the pipeline,
scripts, and orchestration layer never hardcode backend details.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

try:
    import yaml
except ImportError:  # pragma: no cover - yaml is a core dep
    yaml = None


# ---------------------------------------------------------------------------
# Configuration loading
# ---------------------------------------------------------------------------

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_DIR = _PROJECT_ROOT / "config"


@dataclass
class StorageConfig:
    """Normalised storage configuration consumed by DVC and lakeFS."""

    backend: str  # "local" | "minio" | "s3"
    dvc_remote: str  # logical DVC remote name
    # Local
    local_root: Optional[str] = None
    local_dvc_subdir: str = "dvc"
    local_lakefs_subdir: str = "lakefs"
    # MinIO / S3
    endpoint: Optional[str] = None
    endpoint_internal: Optional[str] = None
    access_key: Optional[str] = None
    secret_key: Optional[str] = None
    bucket: Optional[str] = None
    region: str = "us-east-1"
    dvc_prefix: str = "dvc/"
    lakefs_prefix: str = "lakefs/"
    path_style: bool = True
    # lakeFS namespace base (everything before the repo name)
    lakefs_namespace_base: Optional[str] = None
    # Raw config for reference
    raw: Dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Constructors
    # ------------------------------------------------------------------
    @classmethod
    def from_env(cls, config_path: Optional[Path] = None) -> "StorageConfig":
        """Build a StorageConfig from .env + a storage.*.yaml file.

        Resolution order:
          1. ``STORAGE_BACKEND`` env var selects the yaml file.
          2. Environment variables override yaml values.
          3. The yaml file provides defaults.
        """
        backend = os.environ.get("STORAGE_BACKEND", "minio").lower().strip()
        if config_path is None:
            config_path = _CONFIG_DIR / f"storage.{backend}.yaml"

        raw: Dict[str, Any] = {}
        if config_path.exists() and yaml is not None:
            raw = yaml.safe_load(config_path.read_text()) or {}

        dvc_remote = os.environ.get("DVC_REMOTE", raw.get("dvc_remote", backend))

        cfg = cls(backend=backend, dvc_remote=dvc_remote, raw=raw)

        if backend == "local":
            local_section = raw.get("local", {})
            cfg.local_root = os.environ.get(
                "LOCAL_STORAGE_ROOT", local_section.get("root", "../mlops-storage")
            )
            cfg.local_dvc_subdir = local_section.get("dvc_subdir", "dvc")
            cfg.local_lakefs_subdir = local_section.get("lakefs_subdir", "lakefs")
            cfg.lakefs_namespace_base = local_section.get(
                "lakefs_storage_namespace"
            )
        elif backend in ("minio", "s3"):
            section = raw.get(backend, {})
            cfg.bucket = os.environ.get(
                "MINIO_BUCKET" if backend == "minio" else "S3_BUCKET",
                section.get("bucket", "mlops-storage"),
            )
            cfg.region = os.environ.get(
                "AWS_REGION" if backend == "s3" else "MINIO_REGION",
                section.get("region", "us-east-1"),
            )
            cfg.dvc_prefix = section.get("dvc_prefix", "dvc/")
            cfg.lakefs_prefix = section.get("lakefs_prefix", "lakefs/")
            cfg.path_style = section.get("path_style", True if backend == "minio" else False)

            if backend == "minio":
                cfg.endpoint = os.environ.get(
                    "MINIO_ENDPOINT", section.get("endpoint", "http://localhost:9000")
                )
                cfg.endpoint_internal = section.get(
                    "endpoint_internal", "http://minio:9000"
                )
                cfg.access_key = os.environ.get(
                    "MINIO_ACCESS_KEY", section.get("access_key", "minioadmin")
                )
                cfg.secret_key = os.environ.get(
                    "MINIO_SECRET_KEY", section.get("secret_key", "minioadmin")
                )
            else:  # s3
                cfg.endpoint = os.environ.get("AWS_ENDPOINT", None)  # usually None for real S3
                cfg.endpoint_internal = None
                cfg.access_key = os.environ.get(
                    "AWS_ACCESS_KEY_ID", section.get("access_key")
                )
                cfg.secret_key = os.environ.get(
                    "AWS_SECRET_ACCESS_KEY", section.get("secret_key")
                )

        return cfg

    # ------------------------------------------------------------------
    # Derived paths / URLs
    # ------------------------------------------------------------------
    @property
    def project_name(self) -> str:
        return os.environ.get("PROJECT_NAME", "proj-1")

    @property
    def local_dvc_path(self) -> Path:
        root = Path(self.local_root or "../mlops-storage").resolve()
        return root / self.local_dvc_subdir

    @property
    def local_lakefs_path(self) -> Path:
        root = Path(self.local_root or "../mlops-storage").resolve()
        return root / self.local_lakefs_subdir

    def dvc_remote_url(self, project: Optional[str] = None) -> str:
        """Return the DVC remote URL for this backend."""
        proj = project or self.project_name
        if self.backend == "local":
            return str((self.local_dvc_path / proj).resolve())
        if self.backend == "minio":
            # DVC expects s3:// scheme for S3-compatible remotes
            return f"s3://{self.bucket}/{self.dvc_prefix}{proj}"
        if self.backend == "s3":
            return f"s3://{self.bucket}/{self.dvc_prefix}{proj}"
        raise ValueError(f"Unknown backend: {self.backend}")

    def lakefs_storage_namespace(self, project: Optional[str] = None) -> str:
        """Return the lakeFS storage namespace for a project repository."""
        proj = project or self.project_name
        if self.backend == "local":
            base = self.lakefs_namespace_base or f"local://mlops-storage/lakefs"
            return f"{base}/{proj}"
        if self.backend == "minio":
            return f"s3://{self.bucket}/{self.lakefs_prefix}{proj}"
        if self.backend == "s3":
            return f"s3://{self.bucket}/{self.lakefs_prefix}{proj}"
        raise ValueError(f"Unknown backend: {self.backend}")


# ---------------------------------------------------------------------------
# DVC remote configuration helpers
# ---------------------------------------------------------------------------

def _dvc_bin() -> str:
    """Return the DVC executable path."""
    # Prefer the standalone dvc.exe in user Scripts, then python -m dvc
    candidates = [
        os.path.join(os.path.dirname(sys.executable), "Scripts", "dvc.exe"),
        os.path.join(
            os.environ.get("APPDATA", ""), "Python", f"Python{sys.version_info.major}{sys.version_info.minor}", "Scripts", "dvc.exe"
        ),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return "dvc"


def run_dvc(args: list[str], cwd: Optional[str] = None, check: bool = True) -> subprocess.CompletedProcess:
    """Run a DVC command with argument list (no shell)."""
    cmd = [_dvc_bin()] + args
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        cwd=cwd or str(_PROJECT_ROOT),
        check=check,
    )


def configure_dvc_remote(
    cfg: Optional[StorageConfig] = None,
    project: Optional[str] = None,
    replace: bool = True,
) -> str:
    """Configure the DVC remote for the selected storage backend.

    Returns the remote name configured.
    """
    cfg = cfg or StorageConfig.from_env()
    proj = project or cfg.project_name
    remote_name = cfg.dvc_remote
    remote_url = cfg.dvc_remote_url(proj)

    # Check existing remotes
    result = run_dvc(["remote", "list"], check=False)
    existing = {}
    for line in (result.stdout or "").strip().splitlines():
        if "\t" in line:
            name, url = line.split("\t", 1)
            existing[name.strip()] = url.strip()

    if remote_name in existing:
        if replace:
            run_dvc(["remote", "remove", remote_name], check=False)
        elif existing[remote_name] == remote_url:
            return remote_name

    run_dvc(["remote", "add", "-d", remote_name, remote_url], check=False)

    # Configure backend-specific settings
    if cfg.backend in ("minio", "s3"):
        run_dvc(["remote", "modify", remote_name, "endpointurl", cfg.endpoint], check=False)
        run_dvc(["remote", "modify", remote_name, "--local", "access_key_id", cfg.access_key or ""], check=False)
        run_dvc(["remote", "modify", remote_name, "--local", "secret_access_key", cfg.secret_key or ""], check=False)
        if cfg.region:
            run_dvc(["remote", "modify", remote_name, "region", cfg.region], check=False)
        if cfg.path_style:
            run_dvc(["remote", "modify", remote_name, "sse", "off"], check=False)
            # Force path-style addressing for MinIO
            os.environ.setdefault("AWS_S3_ADDRESSING_STYLE", "path")
    elif cfg.backend == "local":
        # Ensure directory exists
        cfg.local_dvc_path.mkdir(parents=True, exist_ok=True)

    return remote_name


def keep_dagshub_reference() -> None:
    """Ensure the DagsHub remote is preserved as 'dagshub' for reference."""
    result = run_dvc(["remote", "list"], check=False)
    has_dagshub = any(
        line.startswith("dagshub\t") for line in (result.stdout or "").splitlines()
    )
    if not has_dagshub:
        run_dvc(
            ["remote", "add", "dagshub",
             "https://dagshub.com/dwivediavivek/august_demo_dagster.dvc"],
            check=False,
        )


# ---------------------------------------------------------------------------
# Storage connectivity checks
# ---------------------------------------------------------------------------

def check_storage(cfg: Optional[StorageConfig] = None) -> Dict[str, Any]:
    """Verify storage connectivity and return a status dict."""
    cfg = cfg or StorageConfig.from_env()
    result: Dict[str, Any] = {"backend": cfg.backend, "ok": False, "message": ""}

    if cfg.backend == "local":
        dvc_path = cfg.local_dvc_path
        lakefs_path = cfg.local_lakefs_path
        try:
            dvc_path.mkdir(parents=True, exist_ok=True)
            lakefs_path.mkdir(parents=True, exist_ok=True)
            result["ok"] = True
            result["message"] = f"Local storage ready: {dvc_path}"
        except Exception as exc:
            result["message"] = f"Cannot create local storage: {exc}"
        return result

    # MinIO / S3: try to list the bucket via boto3
    try:
        import boto3
        from botocore.client import Config as BotoConfig

        boto_kwargs: Dict[str, Any] = {}
        if cfg.endpoint:
            boto_kwargs["endpoint_url"] = cfg.endpoint
        if cfg.access_key:
            boto_kwargs["aws_access_key_id"] = cfg.access_key
        if cfg.secret_key:
            boto_kwargs["aws_secret_access_key"] = cfg.secret_key
        if cfg.region:
            boto_kwargs["region_name"] = cfg.region
        # Path-style for MinIO
        if cfg.path_style:
            boto_kwargs["config"] = BotoConfig(s3={"addressing_style": "path"})

        s3 = boto3.client("s3", **boto_kwargs)
        s3.head_bucket(Bucket=cfg.bucket)
        result["ok"] = True
        result["message"] = f"Connected to bucket '{cfg.bucket}' at {cfg.endpoint or 'AWS S3'}"
    except Exception as exc:
        result["message"] = f"Storage connectivity failed: {exc}"

    return result


def ensure_bucket(cfg: Optional[StorageConfig] = None) -> bool:
    """Create the storage bucket if it doesn't exist (MinIO/S3 only)."""
    cfg = cfg or StorageConfig.from_env()
    if cfg.backend == "local":
        return True

    try:
        import boto3
        from botocore.client import Config as BotoConfig

        boto_kwargs: Dict[str, Any] = {}
        if cfg.endpoint:
            boto_kwargs["endpoint_url"] = cfg.endpoint
        if cfg.access_key:
            boto_kwargs["aws_access_key_id"] = cfg.access_key
        if cfg.secret_key:
            boto_kwargs["aws_secret_access_key"] = cfg.secret_key
        if cfg.region:
            boto_kwargs["region_name"] = cfg.region
        if cfg.path_style:
            boto_kwargs["config"] = BotoConfig(s3={"addressing_style": "path"})

        s3 = boto3.client("s3", **boto_kwargs)
        try:
            s3.head_bucket(Bucket=cfg.bucket)
            return True
        except Exception:
            s3.create_bucket(Bucket=cfg.bucket)
            return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# lakeFS API helpers
# ---------------------------------------------------------------------------

def _lakefs_headers() -> Dict[str, str]:
    import requests  # local import keeps import cost low
    _ = requests  # ensure available
    key = os.environ.get("LAKECTL_CREDENTIALS_ACCESS_KEY_ID",
                         os.environ.get("LAKEFS_ACCESS_KEY_ID", "AKIAIOSFOLKFSSAMPLES"))
    secret = os.environ.get("LAKECTL_CREDENTIALS_SECRET_ACCESS_KEY",
                            os.environ.get("LAKEFS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"))
    from base64 import b64encode
    token = b64encode(f"{key}:{secret}".encode()).decode()
    return {"Authorization": f"Basic {token}", "Content-Type": "application/json"}


def lakefs_endpoint() -> str:
    return os.environ.get("LAKECTL_SERVER_ENDPOINT_URL",
                          os.environ.get("LAKEFS_ENDPOINT", "http://localhost:8000"))


def check_lakefs() -> Dict[str, Any]:
    """Check lakeFS server connectivity."""
    import requests

    result: Dict[str, Any] = {"ok": False, "message": ""}
    try:
        resp = requests.get(
            f"{lakefs_endpoint()}/api/v1/healthcheck",
            timeout=10,
        )
        if resp.status_code == 204 or resp.status_code == 200:
            result["ok"] = True
            result["message"] = "lakeFS is healthy"
        else:
            result["message"] = f"lakeFS healthcheck returned {resp.status_code}"
    except Exception as exc:
        result["message"] = f"Cannot connect to lakeFS: {exc}"
    return result


def lakefs_repo_exists(repo: str) -> bool:
    """Check whether a lakeFS repository exists."""
    import requests

    try:
        resp = requests.get(
            f"{lakefs_endpoint()}/api/v1/repositories/{repo}",
            headers=_lakefs_headers(),
            timeout=10,
        )
        return resp.status_code == 200
    except Exception:
        return False


def create_lakefs_repo(repo: str, storage_namespace: str, default_branch: str = "main") -> Dict[str, Any]:
    """Create a lakeFS repository if it doesn't exist. Idempotent."""
    import requests

    if lakefs_repo_exists(repo):
        return {"status": "exists", "repository": repo}

    payload = {
        "name": repo,
        "storage_namespace": storage_namespace,
        "default_branch": default_branch,
    }
    resp = requests.post(
        f"{lakefs_endpoint()}/api/v1/repositories",
        headers=_lakefs_headers(),
        json=payload,
        timeout=30,
    )
    if resp.status_code in (200, 201):
        return {"status": "created", "repository": repo}
    raise RuntimeError(
        f"Failed to create lakeFS repo '{repo}': {resp.status_code} {resp.text}"
    )


def lakefs_create_tag(repo: str, commit_id: str, tag: str) -> Dict[str, Any]:
    """Create a tag on a lakeFS commit. Idempotent: if the tag already
    exists and points to the same commit, returns ``exists``.
    If it points to a *different* commit, raises ``RuntimeError``."""
    import requests

    # Check existing tag
    resp = requests.get(
        f"{lakefs_endpoint()}/api/v1/repositories/{repo}/tags/{tag}",
        headers=_lakefs_headers(),
        timeout=10,
    )
    if resp.status_code == 200:
        existing_commit = resp.json().get("commit_id")
        if existing_commit == commit_id:
            return {"status": "exists", "tag": tag, "commit_id": commit_id}
        raise RuntimeError(
            f"lakeFS tag '{tag}' already exists and points to "
            f"{existing_commit}, not {commit_id}. Refusing to overwrite."
        )

    # Create new tag
    resp = requests.post(
        f"{lakefs_endpoint()}/api/v1/repositories/{repo}/tags",
        headers=_lakefs_headers(),
        json={"id": tag, "ref": commit_id},
        timeout=10,
    )
    if resp.status_code in (200, 201):
        return {"status": "created", "tag": tag, "commit_id": commit_id}
    raise RuntimeError(
        f"Failed to create lakeFS tag '{tag}': {resp.status_code} {resp.text}"
    )


def lakefs_list_objects(repo: str, ref: str, path: str = "") -> list[Dict[str, Any]]:
    """List objects under a path in a lakeFS repository at a given ref."""
    import requests

    params = {"prefix": path, "amount": 1000}
    resp = requests.get(
        f"{lakefs_endpoint()}/api/v1/repositories/{repo}/refs/{ref}/objects/ls",
        headers=_lakefs_headers(),
        params=params,
        timeout=30,
    )
    if resp.status_code == 200:
        return resp.json().get("results", [])
    raise RuntimeError(
        f"Failed to list objects in lakeFS: {resp.status_code} {resp.text}"
    )


def lakefs_verify_files(repo: str, ref: str, expected_files: list[str]) -> Dict[str, Any]:
    """Verify that expected logical dataset files exist in lakeFS at a ref."""
    listed = {obj["path"] for obj in lakefs_list_objects(repo, ref)}
    missing = [f for f in expected_files if f not in listed]
    return {
        "ok": len(missing) == 0,
        "missing": missing,
        "found": [f for f in expected_files if f in listed],
    }


def lakefs_get_commit(repo: str, commit_id: str) -> Dict[str, Any]:
    """Get commit metadata from lakeFS."""
    import requests

    resp = requests.get(
        f"{lakefs_endpoint()}/api/v1/repositories/{repo}/commits/{commit_id}",
        headers=_lakefs_headers(),
        timeout=10,
    )
    if resp.status_code == 200:
        return resp.json()
    raise RuntimeError(f"Failed to get lakeFS commit: {resp.status_code} {resp.text}")
