#!/usr/bin/env python
"""Train script - runs the DVC pipeline, tags the next version, syncs to lakeFS.

Usage:
    python train.py                Train, tag next version, sync to lakeFS
    python train.py --rollback v2  Rollback to v2 (deletes tags after v2, restores data)
    python train.py --list         Show all versions with metrics
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent
PYTHON = sys.executable
DVC_SCRIPTS = os.path.join(os.path.dirname(PYTHON), "Scripts")
DVC = os.path.join(DVC_SCRIPTS, "dvc.exe")
if not os.path.exists(DVC):
    _user_scripts = os.path.join(
        os.environ.get("APPDATA", ""),
        "Python",
        f"Python{sys.version_info.major}{sys.version_info.minor}",
        "Scripts",
    )
    DVC = os.path.join(_user_scripts, "dvc.exe")

DVC_REMOTE = os.environ.get("DVC_REMOTE", "minio")
LAKEFS_SYNC_ENABLED = os.environ.get("LAKEFS_SYNC_ENABLED", "true").lower() == "true"


def run(cmd, check=True):
    if isinstance(cmd, str):
        result = subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    else:
        result = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    if check and result.returncode != 0:
        print(f"FAILED: {cmd}")
        print(f"  stdout: {result.stdout}")
        print(f"  stderr: {result.stderr}")
        sys.exit(1)
    return result.stdout.strip()


def get_current_version():
    result = run(["git", "tag", "--points-at", "HEAD"], check=False)
    for t in result.split("\n"):
        m = re.match(r"^v(\d+)$", t.strip())
        if m:
            return int(m.group(1))
    return 0


def get_all_tags():
    tags = run(["git", "tag", "--list"], check=False)
    result = []
    for t in tags.split("\n"):
        m = re.match(r"^v(\d+)$", t.strip())
        if m:
            result.append((int(m.group(1)), t.strip()))
    return sorted(result)


def get_next_version():
    return f"v{get_current_version() + 1}"


def get_metrics():
    p = PROJECT_ROOT / "reports" / "metrics.json"
    if p.exists():
        return json.loads(p.read_text())
    return {}


def get_params():
    import yaml
    p = PROJECT_ROOT / "params.yaml"
    if p.exists():
        with open(p) as f:
            return yaml.safe_load(f)
    return {}


def sync_to_lakefs(version):
    if not LAKEFS_SYNC_ENABLED:
        print("  lakeFS sync: skipped")
        return
    sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from integrations.lakefs_sync import sync_dvc_version
        r = sync_dvc_version(git_revision=version, version_tag=version, dvc_remote=DVC_REMOTE)
        cid = r.lakefs_commit[:12] if r.lakefs_commit else "N/A"
        print(f"  lakeFS sync: {r.status} (commit {cid})")
    except Exception as exc:
        print(f"  lakeFS sync: failed - {exc}")


def do_rollback(target):
    tags = get_all_tags()
    tnum = int(target.replace("v", ""))
    for num, tag in reversed(tags):
        if num > tnum:
            print(f"  Deleting tag {tag}...")
            run(["git", "tag", "-d", tag], check=False)
            try:
                sys.path.insert(0, str(PROJECT_ROOT))
                from integrations.storage import lakefs_endpoint, _lakefs_headers
                import requests
                repo = os.environ.get("LAKEFS_REPOSITORY", "proj-2")
                requests.delete(f"{lakefs_endpoint()}/api/v1/repositories/{repo}/tags/{tag}", headers=_lakefs_headers(), timeout=10)
                print(f"  Deleted lakeFS tag {tag}")
            except Exception:
                pass
    print(f"  Checking out {target}...")
    run(["git", "checkout", target])
    run([DVC, "checkout"])
    run(["git", "checkout", "-B", "main"])
    params = get_params()
    print(f"\n  Rolled back to {target}")
    print(f"  Current params: n_samples={params.get('data', {}).get('n_samples', '?')}")
    print(f"  Next train will create v{tnum + 1}")


def do_list():
    tags = get_all_tags()
    if not tags:
        print("No versions yet. Run: python train.py")
        return
    print(f"{'Version':<10} {'Accuracy':<12} {'F1':<12} {'ROC AUC':<12} {'Samples':<10}")
    print("-" * 56)
    for num, tag in tags:
        r = run(["git", "show", f"{tag}:reports/metrics.json"], check=False)
        pr = run(["git", "show", f"{tag}:params.yaml"], check=False)
        acc = f1 = roc = "?"
        samples = "?"
        if r:
            try:
                m = json.loads(r)
                acc = f"{m.get('accuracy', 0):.4f}"
                f1 = f"{m.get('f1', 0):.4f}"
                roc = f"{m.get('roc_auc', 0):.4f}"
            except Exception:
                pass
        if pr:
            for line in pr.split("\n"):
                if "n_samples" in line:
                    samples = line.split(":")[1].strip()
                    break
        print(f"{tag:<10} {acc:<12} {f1:<12} {roc:<12} {samples:<10}")


def do_train():
    version = get_next_version()
    print(f"{'=' * 50}")
    print(f"  Training - Version {version}")
    print(f"{'=' * 50}")
    print(f"\n[1/5] Running DVC pipeline (dvc repro)...")
    run([DVC, "repro"])
    print("  Pipeline completed.")
    print(f"\n[2/5] Reading metrics...")
    metrics = get_metrics()
    params = get_params()
    accuracy = metrics.get("accuracy", 0)
    f1 = metrics.get("f1", 0)
    roc_auc = metrics.get("roc_auc", 0)
    n_samples = params.get("data", {}).get("n_samples", "?")
    print(f"  Accuracy: {accuracy}")
    print(f"  F1:       {f1}")
    print(f"  ROC AUC:  {roc_auc}")
    print(f"  Samples:  {n_samples}")
    print(f"\n[3/5] Pushing data to {DVC_REMOTE}...")
    run([DVC, "push", "-r", DVC_REMOTE])
    print("  Pushed.")
    print(f"\n[4/5] Git commit + tag {version}...")
    run(["git", "add", "-A"])
    run(["git", "reset", "--", ".env"], check=False)
    run(["git", "reset", "--", ".dvc/config.local"], check=False)
    msg = f"{version}: train | accuracy={accuracy:.4f} | n_samples={n_samples}"
    run(["git", "commit", "--allow-empty", "-m", msg])
    run(["git", "tag", version])
    print(f"  Tagged {version}.")
    print(f"\n[5/5] Syncing to lakeFS...")
    sync_to_lakefs(version)
    print(f"\n{'=' * 50}")
    print(f"  Done - Version {version}")
    print(f"  Accuracy: {accuracy:.4f}")
    print(f"  F1:       {f1:.4f}")
    print(f"  ROC AUC:  {roc_auc:.4f}")
    print(f"  Samples:  {n_samples}")
    print(f"{'=' * 50}")
    print(f"\nTo rollback:  python train.py --rollback v1")
    print(f"To list:      python train.py --list")


def main():
    parser = argparse.ArgumentParser(description="Train and version the DVC pipeline")
    parser.add_argument("--rollback", metavar="VERSION", help="Rollback to a version (e.g., v2)")
    parser.add_argument("--list", action="store_true", help="Show all versions with metrics")
    args = parser.parse_args()
    if args.list:
        do_list()
    elif args.rollback:
        do_rollback(args.rollback)
    else:
        do_train()


if __name__ == "__main__":
    main()
