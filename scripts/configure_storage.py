#!/usr/bin/env python
"""Configure DVC and lakeFS storage backends.

Usage:
    python scripts/configure_storage.py                     # use .env STORAGE_BACKEND
    python scripts/configure_storage.py --backend minio
    python scripts/configure_storage.py --backend local
    python scripts/configure_storage.py --backend s3

This script:
  - Loads .env configuration.
  - Configures the DVC remote for the selected backend.
  - Preserves the DagsHub remote as a reference.
  - Optionally ensures the MinIO/S3 bucket exists.
  - Runs connectivity checks.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from dotenv import load_dotenv

load_dotenv(_PROJECT_ROOT / ".env")

from integrations.storage import (
    StorageConfig,
    check_storage,
    configure_dvc_remote,
    ensure_bucket,
    keep_dagshub_reference,
    run_dvc,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Configure DVC storage backend")
    parser.add_argument("--backend", choices=["local", "minio", "s3"],
                        default=None, help="Storage backend to configure")
    parser.add_argument("--project", default=os.environ.get("PROJECT_NAME", "proj-1"))
    parser.add_argument("--no-bucket", action="store_true",
                        help="Skip bucket creation for MinIO/S3")
    args = parser.parse_args()

    if args.backend:
        os.environ["STORAGE_BACKEND"] = args.backend

    cfg = StorageConfig.from_env()
    print(f"{'=' * 60}")
    print(f"  Storage Configuration")
    print(f"{'=' * 60}")
    print(f"  Backend:  {cfg.backend}")
    print(f"  DVC remote: {cfg.dvc_remote}")
    print(f"  Project:  {args.project}")

    if cfg.backend == "local":
        print(f"  Path:     {cfg.local_dvc_path}")
    elif cfg.backend in ("minio", "s3"):
        print(f"  Endpoint: {cfg.endpoint}")
        print(f"  Bucket:   {cfg.bucket}")
        print(f"  DVC URL:  {cfg.dvc_remote_url(args.project)}")

    print()

    # Ensure bucket exists
    if cfg.backend in ("minio", "s3") and not args.no_bucket:
        print("Ensuring bucket exists...")
        if ensure_bucket(cfg):
            print(f"  Bucket '{cfg.bucket}' is ready.")
        else:
            print(f"  WARNING: Could not create/access bucket '{cfg.bucket}'.")
            print("  Start MinIO first: docker compose -f docker/compose.minio.yml up -d")

    # Configure DVC remote
    print("\nConfiguring DVC remote...")
    remote_name = configure_dvc_remote(cfg, args.project, replace=True)
    print(f"  DVC remote '{remote_name}' configured: {cfg.dvc_remote_url(args.project)}")

    # Keep DagsHub as reference
    print("\nPreserving DagsHub remote as reference...")
    keep_dagshub_reference()
    print("  DagsHub remote preserved as 'dagshub'.")

    # Show all remotes
    print("\nCurrent DVC remotes:")
    result = run_dvc(["remote", "list"], check=False)
    for line in (result.stdout or "").strip().splitlines():
        print(f"  {line}")

    # Connectivity check
    print("\nStorage connectivity check:")
    check = check_storage(cfg)
    print(f"  {'OK' if check['ok'] else 'FAILED'}: {check['message']}")

    print(f"\nDone. Use 'dvc push -r {cfg.dvc_remote}' to push artifacts.")
    return 0 if check["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
