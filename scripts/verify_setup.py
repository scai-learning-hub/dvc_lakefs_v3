#!/usr/bin/env python
"""Verify the complete MLOps setup.

Checks:
  1. Python and required packages.
  2. DVC installation and configuration.
  3. Git repository state.
  4. Storage backend connectivity.
  5. lakeFS connectivity.
  6. Docker availability.
  7. Pipeline files integrity.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from dotenv import load_dotenv

load_dotenv(_PROJECT_ROOT / ".env")

from integrations.storage import (
    StorageConfig,
    check_lakefs,
    check_storage,
    run_dvc,
)


def check_python_packages() -> list[tuple[str, bool]]:
    packages = ["dvc", "dagster", "mlflow", "boto3", "pandas", "sklearn", "yaml", "dotenv"]
    results = []
    for pkg in packages:
        try:
            if pkg == "yaml":
                import yaml
            elif pkg == "dotenv":
                import dotenv
            elif pkg == "sklearn":
                import sklearn
            else:
                __import__(pkg)
            results.append((pkg, True))
        except ImportError:
            results.append((pkg, False))
    return results


def main() -> int:
    print(f"{'=' * 60}")
    print(f"  MLOps Setup Verification")
    print(f"{'=' * 60}")

    all_ok = True

    # 1. Python
    print(f"\n[1] Python: {sys.version.split()[0]}")
    print(f"    Executable: {sys.executable}")

    # 2. Python packages
    print(f"\n[2] Python packages:")
    pkg_results = check_python_packages()
    for pkg, ok in pkg_results:
        status = "OK" if ok else "MISSING"
        print(f"    {pkg:<15} {status}")
        if not ok:
            all_ok = False

    # 3. DVC
    print(f"\n[3] DVC:")
    result = run_dvc(["--version"], check=False)
    if result.returncode == 0:
        print(f"    Version: {result.stdout.strip()}")
    else:
        print(f"    DVC not found: {result.stderr.strip()}")
        all_ok = False

    result = run_dvc(["remote", "list"], check=False)
    print(f"    Remotes:")
    for line in (result.stdout or "").strip().splitlines():
        print(f"      {line}")

    # 4. Git
    print(f"\n[4] Git:")
    git_result = subprocess.run(
        ["git", "remote", "-v"],
        capture_output=True, text=True, cwd=str(_PROJECT_ROOT)
    )
    for line in git_result.stdout.strip().splitlines():
        print(f"    {line}")

    git_result = subprocess.run(
        ["git", "tag", "--list"],
        capture_output=True, text=True, cwd=str(_PROJECT_ROOT)
    )
    tags = [t.strip() for t in git_result.stdout.splitlines() if t.strip()]
    print(f"    Tags: {', '.join(tags) if tags else '(none)'}")

    # 5. Storage
    print(f"\n[5] Storage backend:")
    cfg = StorageConfig.from_env()
    print(f"    Backend: {cfg.backend}")
    print(f"    DVC remote: {cfg.dvc_remote}")
    storage_check = check_storage(cfg)
    print(f"    Status: {'OK' if storage_check['ok'] else 'FAILED'}")
    print(f"    {storage_check['message']}")
    if not storage_check["ok"]:
        all_ok = False

    # 6. lakeFS
    print(f"\n[6] lakeFS:")
    lakefs_check = check_lakefs()
    print(f"    Status: {'OK' if lakefs_check['ok'] else 'NOT RUNNING'}")
    print(f"    {lakefs_check['message']}")

    # 7. Docker
    print(f"\n[7] Docker:")
    docker_result = subprocess.run(["docker", "--version"], capture_output=True, text=True)
    if docker_result.returncode == 0:
        print(f"    {docker_result.stdout.strip()}")
        compose_result = subprocess.run(
            ["docker", "compose", "version"],
            capture_output=True, text=True
        )
        if compose_result.returncode == 0:
            print(f"    {compose_result.stdout.strip()}")
        else:
            print(f"    Docker Compose: NOT AVAILABLE")
    else:
        print(f"    Docker: NOT AVAILABLE")
        all_ok = False

    # 8. Pipeline files
    print(f"\n[8] Pipeline files:")
    expected_files = [
        "params.yaml", "dvc.yaml", "dvc.lock",
        "src/generate_data.py", "src/process_data.py", "src/evaluate.py",
        "orchestration/pipeline.py",
        "integrations/storage.py", "integrations/lakefs_sync.py",
        ".env.example",
    ]
    for f in expected_files:
        path = _PROJECT_ROOT / f
        exists = path.exists()
        print(f"    {'OK' if exists else 'MISSING':<8} {f}")
        if not exists:
            all_ok = False

    # Summary
    print(f"\n{'=' * 60}")
    print(f"  Verification {'PASSED' if all_ok else 'INCOMPLETE'}")
    print(f"{'=' * 60}")
    print(f"\nNote: lakeFS and Docker checks are informational. Start services as needed:")
    print(f"  docker compose -f docker/compose.full.yml up -d")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
