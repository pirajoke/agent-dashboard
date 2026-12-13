#!/usr/bin/env python3
"""Scheduled Content Factory collector for Command Center «Медиа».

Runs on the Mac mini via launchd (com.pirajoke.media-factory-collect) every 30 minutes
and at load so metrics history grows without manual button clicks.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from dashboard_builder import media_factory  # noqa: E402

SELF_LABEL = "com.pirajoke.media-factory-collect"
DEFAULT_DEPLOY_STATE = Path.home() / ".agent-bridge" / "auto-deploy" / "state.json"
DEFAULT_REPO_DIR = Path.home() / "agent-dashboard"
DEFAULT_AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)

    def exit(self, status: int = 0, message: str | None = None) -> None:
        raise ValueError(message or f"exit {status}")


def release_has_collector(
    state_file: Path = DEFAULT_DEPLOY_STATE,
    repo_dir: Path = DEFAULT_REPO_DIR,
) -> bool | None:
    """Whether the currently deployed commit ships this collector; None if unknown."""
    try:
        sha = json.loads(state_file.read_text(encoding="utf-8")).get("deployed_sha")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(sha, str) or not sha:
        return None
    try:
        has_commit = subprocess.run(
            ["git", "-C", str(repo_dir), "cat-file", "-e", f"{sha}^{{commit}}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if has_commit.returncode != 0:
            return None
        has_file = subprocess.run(
            ["git", "-C", str(repo_dir), "cat-file", "-e", f"{sha}:builder/media_factory_collector.py"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return has_file.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None


def remove_self(
    agents_dir: Path = DEFAULT_AGENTS_DIR,
    run_cmd=subprocess.run,
) -> None:
    """Rolled back to a release without this collector: unload and remove its LaunchAgent."""
    (agents_dir / f"{SELF_LABEL}.plist").unlink(missing_ok=True)
    try:
        run_cmd(
            ["launchctl", "bootout", f"gui/{os.getuid()}/{SELF_LABEL}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def main(
    argv: list[str] | None = None,
    *,
    state_file: Path = DEFAULT_DEPLOY_STATE,
    repo_dir: Path = DEFAULT_REPO_DIR,
    agents_dir: Path = DEFAULT_AGENTS_DIR,
    run_cmd=subprocess.run,
) -> int:
    parser = _JsonArgumentParser(
        description="Collect Content Factory snapshots.",
        add_help=False,
    )
    parser.add_argument("--pages", type=int, default=2, help="Telegram pages to fetch (1..10)")
    parser.add_argument("--db", default=None, help="Optional SQLite DB path")
    parser.add_argument("--corp-media", default=None, help="Optional corp-media folder path")
    try:
        args = parser.parse_args(argv)
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    if release_has_collector(state_file=state_file, repo_dir=repo_dir) is False:
        remove_self(agents_dir=agents_dir, run_cmd=run_cmd)
        print(json.dumps({"status": "removed", "reason": "deployed release has no media-factory-collect"}, ensure_ascii=False))
        return 0

    try:
        result = media_factory.collect(
            pages=args.pages,
            db_path=args.db,
            corp_media_dir=args.corp_media,
        )
    except media_factory.FactoryError as exc:
        if exc.status == 409:
            print(json.dumps({"status": "skipped", "reason": exc.message}, ensure_ascii=False))
            return 0
        print(json.dumps({"status": "error", "error": exc.message, "code": exc.status}, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as exc:  # pragma: no cover - defensive CLI barrier
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False))
    return 1 if result.get("status") == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
