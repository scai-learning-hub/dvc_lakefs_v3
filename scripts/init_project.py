#!/usr/bin/env python
"""Initialize a lakeFS project repository.

Usage:
    python scripts/init_project.py --project proj-1
    python scripts/init_project.py --project proj-1 --dry-run

Steps:
  1. Validate storage configuration.
  2. Validate lakeFS connectivity.
  3. Check whether the target repository exists.
  4. Create the repository if necessary.
  5. Configure the correct storage namespace.
  6. Verify that the repository is accessible.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# Ensure project root is on the path
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from dotenv import load_dotenv

load_dotenv(_PROJECT_ROOT / ".env")

from integrations.storage import (
    StorageConfig,
    check_lakefs,
    check_storage,
    create_lakefs_repo,
    ensure_bucket,
    lakefs_repo_exists,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize a lakeFS project repository")
    parser.add_argument("--project", default=os.environ.get("PROJECT_NAME", "proj-1"),
                        help="Project / lakeFS repository name")
    parser.add_argument("--dry-run", action="store_true", help="Validate without creating")
    args = parser.parse_args()

    project = args.project
    print(f"{'=' * 60}")
    print(f"  lakeFS Project Initialization: {project}")
    print(f"{'=' * 60}")

    cfg = StorageConfig.from_env()
    print(f"\n[1/6] Storage backend: {cfg.backend}")

    # Step 1: Validate storage
    storage_check = check_storage(cfg)
    print(f"  Storage check: {'OK' if storage_check['ok'] else 'FAILED'}")
    print(f"  {storage_check['message']}")
    if not storage_check["ok"]:
        print("\nStorage is not accessible. Start MinIO or configure the backend.")
        return 1

    # Ensure bucket exists for MinIO/S3
    if cfg.backend in ("minio", "s3") and not args.dry_run:
        if ensure_bucket(cfg):
            print(f"  Bucket '{cfg.bucket}' is ready.")
        else:
            print(f"  WARNING: Could not ensure bucket '{cfg.bucket}' exists.")

    # Step 2: Validate lakeFS
    print(f"\n[2/6] lakeFS connectivity check")
    lakefs_check = check_lakefs()
    print(f"  lakeFS: {'OK' if lakefs_check['ok'] else 'FAILED'}")
    print(f"  {lakefs_check['message']}")
    if not lakefs_check["ok"]:
        print("\nlakeFS is not running. Start it with:")
        print("  docker compose -f docker/compose.lakefs.yml up -d")
        return 1

    # Step 3: Check whether repo exists
    print(f"\n[3/6] Checking repository '{project}'")
    exists = lakefs_repo_exists(project)
    print(f"  Repository exists: {exists}")

    if exists:
        print(f"\n[4/6] Repository already exists — skipping creation.")
        print(f"[5/6] Storage namespace already configured.")
        print(f"\n[6/6] Repository '{project}' is accessible.")
        print(f"\nDone: lakeFS repository '{project}' is ready.")
        return 0

    if args.dry_run:
        print(f"\n[4/6] DRY RUN — would create repository '{project}'")
        namespace = cfg.lakefs_storage_namespace(project)
        print(f"[5/6] DRY RUN — storage namespace: {namespace}")
        print(f"\n[6/6] DRY RUN complete. Repository would be created.")
        return 0

    # Step 4+5: Create repository
    print(f"\n[4/6] Creating repository '{project}'")
    namespace = cfg.lakefs_storage_namespace(project)
    print(f"[5/6] Storage namespace: {namespace}")
    try:
        result = create_lakefs_repo(project, namespace)
        print(f"  Repository {result['status']}: '{project}'")
    except Exception as exc:
        print(f"  FAILED: {exc}")
        return 1

    # Step 6: Verify
    print(f"\n[6/6] Verifying repository accessibility")
    if lakefs_repo_exists(project):
        print(f"  Repository '{project}' is accessible.")
        print(f"\nDone: lakeFS repository '{project}' is ready.")
        return 0
    else:
        print(f"  Repository '{project}' is NOT accessible after creation.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
