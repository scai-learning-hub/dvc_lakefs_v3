#!/usr/bin/env python
"""Migrate the Git remote from DagsHub to GitHub.

Usage:
    python scripts/migrate_git_remote.py                                  # show current
    python scripts/migrate_git_remote.py --github-url https://github.com/user/repo.git
    python scripts/migrate_git_remote.py --github-url https://github.com/user/repo.git --push

This script:
  - Preserves all existing Git commits, tags, and branches.
  - Renames the current 'origin' (DagsHub) to 'dagshub' as a reference.
  - Sets the new GitHub URL as 'origin'.
  - Optionally pushes branches and tags when --push is given.
  - Does NOT force-push or rewrite history.
  - Does NOT automatically push during development/testing.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse, urlunparse

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _inject_token(url: str, token: str) -> str:
    """Embed a token into a GitHub HTTPS URL as the username.

    https://github.com/user/repo.git -> https://<token>@github.com/user/repo.git
    """
    if not token:
        return url
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname is None:
        return url
    # Only inject for github.com hosts
    if "github.com" not in parsed.hostname:
        return url
    netloc = f"{token}@{parsed.hostname}"
    if parsed.port:
        netloc += f":{parsed.port}"
    return urlunparse(parsed._replace(netloc=netloc))


def git(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git"] + args,
        capture_output=True,
        text=True,
        cwd=str(_PROJECT_ROOT),
        check=check,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate Git remote to GitHub")
    parser.add_argument("--github-url", default=None,
                        help="GitHub repository URL (e.g. https://github.com/user/repo.git)")
    parser.add_argument("--push", action="store_true",
                        help="Push branches and tags to the new GitHub remote")
    parser.add_argument("--force-push-tags", action="store_true",
                        help="Force-push tags (use with caution)")
    args = parser.parse_args()

    # Show current remotes
    result = git(["remote", "-v"], check=False)
    print("Current Git remotes:")
    print(result.stdout)

    if not args.github_url:
        print("\nNo --github-url provided. Run with --github-url to configure.")
        print("Example:")
        print("  python scripts/migrate_git_remote.py "
              "--github-url https://github.com/youruser/yourrepo.git")
        return 0

    github_url = args.github_url
    github_token = os.environ.get("GITHUB_TOKEN", "").strip()
    print(f"Target GitHub URL: {github_url}")
    if github_token:
        print("GITHUB_TOKEN found — authenticated push will be used.")
    else:
        print("GITHUB_TOKEN not set — push may fail for private repos. "
              "Set GITHUB_TOKEN in .env for authenticated access.")

    # Step 1: Rename current origin to dagshub (preserve reference)
    result = git(["remote"], check=False)
    remotes = (result.stdout or "").strip().splitlines()

    if "origin" in remotes:
        # Check if dagshub remote already exists
        if "dagshub" not in remotes:
            print("Renaming 'origin' (DagsHub) to 'dagshub' for reference...")
            git(["remote", "rename", "origin", "dagshub"])
        else:
            print("'dagshub' remote already exists. Removing current 'origin'...")
            git(["remote", "remove", "origin"])

    # Step 2: Add new GitHub origin
    print(f"Setting 'origin' to {github_url}...")
    # Remove if exists
    git(["remote", "remove", "origin"], check=False)
    git(["remote", "add", "origin", github_url])

    # Verify
    result = git(["remote", "-v"], check=False)
    print("\nUpdated Git remotes:")
    print(result.stdout)

    if args.push:
        # Use token-authenticated URL for pushing if token is available
        push_url = _inject_token(github_url, github_token)
        if push_url != github_url:
            git(["remote", "set-url", "origin", push_url], check=False)
            print(f"Using authenticated URL for push.")

        print("\nPushing branches to GitHub...")
        result = git(["push", "-u", "origin", "--all"], check=False)
        print(f"  Branches: {'OK' if result.returncode == 0 else 'FAILED'}")
        if result.stderr:
            print(f"  {result.stderr.strip()}")

        print("Pushing tags to GitHub...")
        if args.force_push_tags:
            result = git(["push", "origin", "--tags", "--force"], check=False)
        else:
            result = git(["push", "origin", "--tags"], check=False)
        print(f"  Tags: {'OK' if result.returncode == 0 else 'FAILED'}")
        if result.stderr:
            print(f"  {result.stderr.strip()}")

        # Restore the clean URL (without token) after push
        if push_url != github_url:
            git(["remote", "set-url", "origin", github_url], check=False)
            print("Restored clean remote URL (token removed).")
    else:
        print("\nPush not requested. To push existing branches and tags, run:")
        print("  python scripts/migrate_git_remote.py "
              f"--github-url {github_url} --push")

    print("\nMigration script complete.")
    print("The DagsHub remote is preserved as 'dagshub' for historical reference.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
