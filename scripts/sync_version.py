#!/usr/bin/env python
"""Synchronize a single DVC version to lakeFS.

Usage:
    python scripts/sync_version.py                          # sync current HEAD
    python scripts/sync_version.py --tag v5                  # sync a specific Git tag
    python scripts/sync_version.py --revision HEAD --tag v6  # sync a revision with a custom tag
    python scripts/sync_version.py --dry-run                 # validate only
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from dotenv import load_dotenv

load_dotenv(_PROJECT_ROOT / ".env")

from integrations.lakefs_sync import sync_dvc_version
from integrations.storage import StorageConfig


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync a single DVC version to lakeFS")
    parser.add_argument("--tag", default=None, help="Git version tag to sync (e.g. v5)")
    parser.add_argument("--revision", default=None,
                        help="Git revision to sync (default: HEAD)")
    parser.add_argument("--project", default=os.environ.get("PROJECT_NAME", "proj-1"))
    parser.add_argument("--dry-run", action="store_true", help="Validate without importing")
    parser.add_argument("--output", default=None, help="Write result JSON to this path")
    args = parser.parse_args()

    revision = args.revision or args.tag or "HEAD"
    tag = args.tag or revision

    cfg = StorageConfig.from_env()
    print(f"Syncing {tag} (revision: {revision}) to lakeFS...")
    print(f"  Project: {args.project}")
    print(f"  Dry run: {args.dry_run}")
    print()

    result = sync_dvc_version(
        project_name=args.project,
        git_revision=revision,
        version_tag=tag,
        dvc_remote=cfg.dvc_remote,
        dry_run=args.dry_run,
        cfg=cfg,
    )

    output = result.to_dict()
    print(json.dumps(output, indent=2))

    if args.output:
        Path(args.output).write_text(json.dumps(output, indent=2))
        print(f"\nResult written to {args.output}")

    return 0 if result.status in ("success", "exists") else 1


if __name__ == "__main__":
    sys.exit(main())
