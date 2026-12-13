#!/usr/bin/env python
"""Migrate existing Git and DVC history into lakeFS.

Usage:
    python scripts/migrate_history.py                    # migrate all version tags
    python scripts/migrate_history.py --dry-run          # validate without importing
    python scripts/migrate_history.py --recover-from-dagshub  # attempt to pull missing data from DagsHub
    python scripts/migrate_history.py --tags v1 v2 v3    # specific tags only

The migration:
  1. Inspects existing Git tags.
  2. Resolves each tag to its Git commit.
  3. Inspects the corresponding DVC metadata.
  4. Checks local cache availability.
  5. Optionally recovers missing artifacts from the DagsHub remote.
  6. Pushes available historical artifacts to the new DVC remote.
  7. Imports each historical dataset snapshot into lakeFS.
  8. Creates matching lakeFS tags.
  9. Generates a migration report.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from dotenv import load_dotenv

load_dotenv(_PROJECT_ROOT / ".env")

from integrations.lakefs_sync import (
    SyncResult,
    get_all_tags,
    get_tag_commit_map,
    sync_dvc_version,
    _version_sort_key,
)
from integrations.storage import (
    StorageConfig,
    check_lakefs,
    check_storage,
    ensure_bucket,
    run_dvc,
)


def recover_from_dagshub(tags: list[str]) -> dict[str, bool]:
    """Attempt to pull missing DVC data from the DagsHub remote."""
    results: dict[str, bool] = {}
    for tag in tags:
        print(f"  Attempting DVC pull from dagshub for {tag}...")
        result = run_dvc(["pull", "-r", "dagshub"], check=False)
        ok = result.returncode == 0
        results[tag] = ok
        if not ok:
            print(f"    FAILED: {result.stderr[:200]}")
        else:
            print(f"    OK")
    return results


def generate_report(results: list[SyncResult], tags: list[str]) -> str:
    """Generate a text migration report table."""
    lines = []
    lines.append("=" * 70)
    lines.append("  Historical Migration Report")
    lines.append("=" * 70)
    lines.append("")
    lines.append(f"{'Git Tag':<10} {'DVC Data':<12} {'lakeFS Tag':<12} {'Status':<10}")
    lines.append("-" * 70)

    result_map = {r.git_tag: r for r in results}
    for tag in tags:
        r = result_map.get(tag)
        if r is None:
            lines.append(f"{tag:<10} {'Unknown':<12} {'-':<12} {'Skipped':<10}")
        elif r.status == "success":
            lines.append(f"{tag:<10} {'Present':<12} {r.lakefs_tag or '-':<12} {'Success':<10}")
        elif r.status == "exists":
            lines.append(f"{tag:<10} {'Present':<12} {r.lakefs_tag or '-':<12} {'Exists':<10}")
        elif r.status == "failed":
            dvc_status = "Missing" if "missing" in r.message.lower() else "Present"
            lines.append(f"{tag:<10} {dvc_status:<12} {'-':<12} {'Failed':<10}")
        else:
            lines.append(f"{tag:<10} {'?':<12} {'-':<12} {r.status:<10}")

    lines.append("-" * 70)
    success_count = sum(1 for r in results if r.status in ("success", "exists"))
    failed_count = sum(1 for r in results if r.status == "failed")
    lines.append(f"Total: {len(tags)} tags | Success: {success_count} | Failed: {failed_count}")
    lines.append("")

    # Detailed messages
    for r in results:
        if r.status == "failed":
            lines.append(f"  {r.git_tag}: {r.message}")

    lines.append("=" * 70)
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate Git/DVC history to lakeFS")
    parser.add_argument("--dry-run", action="store_true", help="Validate without importing")
    parser.add_argument("--recover-from-dagshub", action="store_true",
                        help="Attempt to pull missing DVC data from DagsHub remote")
    parser.add_argument("--tags", nargs="*", default=None,
                        help="Specific tags to migrate (default: all v* tags)")
    parser.add_argument("--project", default=os.environ.get("PROJECT_NAME", "proj-1"))
    args = parser.parse_args()

    cfg = StorageConfig.from_env()
    print(f"{'=' * 70}")
    print(f"  Historical Migration to lakeFS")
    print(f"{'=' * 70}")

    # Determine tags to migrate
    if args.tags:
        tags = args.tags
    else:
        tags = sorted(
            [t for t in get_all_tags() if re.match(r"^v\d+$", t)],
            key=_version_sort_key,
        )

    print(f"  Tags to migrate: {', '.join(tags)}")
    print(f"  Project: {args.project}")
    print(f"  Dry run: {args.dry_run}")
    print()

    # Step 1: Validate storage
    print("[1] Storage check...")
    storage_check = check_storage(cfg)
    if not storage_check["ok"]:
        print(f"  FAILED: {storage_check['message']}")
        return 1
    print(f"  OK: {storage_check['message']}")

    if cfg.backend in ("minio", "s3") and not args.dry_run:
        ensure_bucket(cfg)

    # Step 2: Validate lakeFS
    print("\n[2] lakeFS check...")
    lakefs_check = check_lakefs()
    if not lakefs_check["ok"]:
        print(f"  FAILED: {lakefs_check['message']}")
        return 1
    print(f"  OK: {lakefs_check['message']}")

    # Step 3: Inspect Git tags and DVC metadata
    print("\n[3] Inspecting Git tags...")
    tag_commits = get_tag_commit_map()
    for tag in tags:
        sha = tag_commits.get(tag, "UNRESOLVED")
        print(f"  {tag} -> {sha[:12]}")

    # Step 4: Optionally recover from DagsHub
    if args.recover_from_dagshub and not args.dry_run:
        print("\n[4] Recovering missing artifacts from DagsHub...")
        recover_results = recover_from_dagshub(tags)
        for tag, ok in recover_results.items():
            print(f"  {tag}: {'recovered' if ok else 'still missing'}")
    else:
        print("\n[4] Skipping DagsHub recovery (use --recover-from-dagshub to enable)")

    # Step 5: Push to new DVC remote
    if not args.dry_run:
        print("\n[5] Pushing artifacts to new DVC remote...")
        push_result = run_dvc(["push", "-r", cfg.dvc_remote], check=False)
        if push_result.returncode == 0:
            print(f"  DVC push to '{cfg.dvc_remote}' succeeded.")
        else:
            print(f"  DVC push to '{cfg.dvc_remote}' had issues: {push_result.stderr[:200]}")

    # Step 6: Import each version to lakeFS
    print(f"\n[6] Importing versions to lakeFS...")
    results: list[SyncResult] = []
    for tag in tags:
        print(f"\n  --- {tag} ---")
        try:
            res = sync_dvc_version(
                project_name=args.project,
                git_revision=tag,
                version_tag=tag,
                dvc_remote=cfg.dvc_remote,
                dry_run=args.dry_run,
                cfg=cfg,
            )
            results.append(res)
            print(f"  Status: {res.status}")
            print(f"  Message: {res.message}")
            if res.lakefs_commit:
                print(f"  lakeFS commit: {res.lakefs_commit}")
        except Exception as exc:
            print(f"  ERROR: {exc}")
            results.append(SyncResult(
                project=args.project,
                git_tag=tag,
                git_sha=tag_commits.get(tag, ""),
                status="failed",
                message=str(exc),
            ))

    # Step 7: Generate report
    print("\n[7] Migration report:")
    report = generate_report(results, tags)
    print(report)

    # Save report to file
    report_path = _PROJECT_ROOT / "reports" / "migration_report.txt"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report)
    print(f"\nReport saved to: {report_path}")

    failed = sum(1 for r in results if r.status == "failed")
    return 1 if failed > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
