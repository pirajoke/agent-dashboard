#!/usr/bin/env python3
"""Process the owner-approved Instagram queue on the Mac mini."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import time

from dashboard_builder import media_direct_publish, media_factory, media_schedule, media_schedule_runtime
from media_direct_publish import TOKEN_NAMES, api_request


def release_has_worker(state_dir: Path | None = None, repo: Path | None = None) -> bool:
    state_dir = state_dir or Path.home() / ".agent-bridge" / "auto-deploy"
    repo = repo or Path.home() / "agent-dashboard"
    try:
        if (state_dir / "lock").exists():
            return False
        sha = json.loads((state_dir / "state.json").read_text())["deployed_sha"]
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha):
            return False
        result = subprocess.run(
            ["git", "-C", str(repo), "cat-file", "-e", f"{sha}:builder/media_schedule_worker.py"],
            capture_output=True, timeout=5,
        )
        return result.returncode == 0
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return False


def main() -> int:
    os.umask(0o077)
    schedule = media_schedule_runtime.config()
    if schedule is None or not release_has_worker():
        return 0
    token = os.environ.get(TOKEN_NAMES["instagram"], "").strip()
    filter_path = Path.home() / "ai-singularity-news-bot" / "app" / "services" / "topic_guard.py"
    db = media_factory.default_db_path()
    if not token:
        media_schedule_runtime.record_health(provider_configured=False, editorial_filter=filter_path.is_file())
        media_schedule.dispatch_due(schedule, None, db_path=db, provider_configured=False)
        return 0
    try:
        blocked_topic = runpy.run_path(str(filter_path))["blocked_topic"]
    except (OSError, KeyError, ValueError):
        media_schedule_runtime.record_health(provider_configured=True, editorial_filter=False)
        media_schedule.dispatch_due(schedule, None, db_path=db, provider_configured=False)
        return 1
    media_schedule_runtime.record_health(provider_configured=True, editorial_filter=True)
    request = api_request("instagram", token)

    def publish(manifest: dict) -> dict:
        if blocked_topic(manifest["title"], manifest["caption"]):
            raise media_direct_publish.PublishError("editorial_topic_blocked")
        journal = db.parent / "direct-publisher" / f'{manifest["id"]}.json'
        deadline = media_direct_publish.parse_timestamp(manifest["publish_at"]) + media_schedule.GRACE

        def request_in_slot(method: str, path: str, body: dict | None) -> dict:
            if method == "POST" and path.endswith("/media_publish"):
                if datetime.now(timezone.utc) > deadline:
                    raise media_direct_publish.PublishError("slot_expired")
                if not release_has_worker() or media_schedule_runtime.config() != schedule:
                    raise media_direct_publish.PublishError("schedule_inactive")
            return request(method, path, body)

        for attempt in range(6):
            try:
                return media_direct_publish.publish(
                    manifest, journal, request_in_slot, lambda row: media_factory.create_publication(row, db_path=db),
                )
            except media_direct_publish.PublishError as error:
                if str(error) != "instagram_carousel_not_ready" or attempt == 5:
                    raise
                # The provider is preparing the already-journaled carousel. No public POST happened.
                time.sleep(5)
        raise AssertionError("unreachable carousel retry state")

    media_schedule.dispatch_due(schedule, publish, db_path=db, provider_configured=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError):
        raise SystemExit("media_schedule_unavailable") from None
