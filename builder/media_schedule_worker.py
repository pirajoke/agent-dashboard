#!/usr/bin/env python3
"""Process the owner-approved Instagram and X queues of every project on the Mac mini."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
from threading import Lock
import time

from dashboard_builder import (
    media_buffer, media_direct_publish, media_factory, media_schedule, media_schedule_runtime,
)
from media_direct_publish import TOKEN_NAMES, api_request


ART_X_TOKEN_NAME = "MEDIA_ART_X_ACCESS_TOKEN"
# --check-old-refusals [--dry-run]: one look for posts refused as spam before the network check existed.
OLD_REFUSALS = {"enabled": False, "dry_run": False}
_TOPIC_GUARD_LOAD_LOCK = Lock()


def release_has_worker(state_dir: Path | None = None, repo: Path | None = None, *,
                       platform: str = "instagram") -> bool:
    state_dir = state_dir or Path.home() / ".agent-bridge" / "auto-deploy"
    repo = repo or Path.home() / "agent-dashboard"
    try:
        if (state_dir / "lock").exists():
            return False
        sha = json.loads((state_dir / "state.json").read_text())["deployed_sha"]
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha):
            return False
        command = ["git", "-C", str(repo)]
        if platform != "instagram":
            # A release from before this lane would send, but could not show or stop its posts.
            # X of Art Euphoria is older than the lanes: there its route stood in the server by name.
            before = ["-e", "/api/media/factory/schedule/x"] if platform == "x" else []
            command.extend(["grep", "-qF", "-e", f'"{platform}": Lane(', *before, sha, "--",
                            "builder/dashboard_builder/media_schedule_runtime.py", "builder/dashboard-server-m4.py"])
        else:
            # Earlier deployed releases already had an Instagram-only worker.
            command.extend(["cat-file", "-e", f"{sha}:builder/media_schedule_worker.py"])
        result = subprocess.run(command, capture_output=True, timeout=5)
        return result.returncode == 0
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return False


def _load_blocked_topic(path: Path):
    # run_path temporarily updates sys.argv and sys.modules. Only the local
    # filter load is serialized, so provider calls do not hold this lock.
    with _TOPIC_GUARD_LOAD_LOCK:
        blocked_topic = runpy.run_path(str(path))["blocked_topic"]
    if not callable(blocked_topic):
        raise TypeError("invalid_editorial_filter")
    return blocked_topic


def _process_schedule(platform: str, schedule: dict) -> int:
    lane = media_schedule_runtime.LANES[platform]
    is_x = lane.network == "x"
    # Only Art Euphoria ever had a direct way; its token must not send for another project.
    token_name = {"instagram": TOKEN_NAMES["instagram"], "x": ART_X_TOKEN_NAME}.get(platform)
    token = os.environ.get(token_name, "").strip() if token_name else ""
    filter_path = Path.home() / "ai-singularity-news-bot" / "app" / "services" / "topic_guard.py"
    db = media_factory.default_db_path()
    per_day = media_schedule_runtime.per_day(platform, media_schedule_runtime._slots_a_day(schedule))
    buffer = media_schedule_runtime.buffer_settings(platform)

    def record(row: dict) -> dict:
        return media_factory.create_publication({**row, "platform": lane.publication}, db_path=db)

    def journal_path(job_id: str) -> Path:
        return db.parent / "direct-publisher" / f"{job_id}.json"

    def confirm_network(manifest: dict, since: datetime, *, dry_run: bool = False) -> dict | None:
        # Only reads Buffer; a found post is recorded in «Медиа» like any confirmed one.
        return media_buffer.find_network_copy(manifest, journal_path(manifest["id"]), buffer,
                                              media_buffer.Client(buffer["api_key"]), record,
                                              since=since, dry_run=dry_run)

    if OLD_REFUSALS["enabled"]:
        # A separate run: no sends, no queue moves, no health records.
        if buffer is None or is_x:
            return 0
        for row in media_schedule.check_old_refusals(schedule, confirm_network, db_path=db,
                                                     dry_run=OLD_REFUSALS["dry_run"]):
            print(f"{platform} {row['id']} {row['result']} {row.get('url', '')}".rstrip())
        return 0
    if buffer is None and not token:
        media_schedule_runtime.record_health(platform=platform, provider_configured=False,
                                             editorial_filter=filter_path.is_file())
        media_schedule.dispatch_due(schedule, None, db_path=db, provider_configured=False, per_day=per_day)
        return 0
    try:
        blocked_topic = _load_blocked_topic(filter_path)
    except (OSError, KeyError, SyntaxError, TypeError, ValueError):
        media_schedule_runtime.record_health(platform=platform, provider_configured=True, editorial_filter=False)
        media_schedule.dispatch_due(schedule, None, db_path=db, provider_configured=False,
                                    unavailable_reason="editorial_filter_unavailable", per_day=per_day)
        return 1
    media_schedule_runtime.record_health(platform=platform, provider_configured=True, editorial_filter=True)

    def check_restriction(job_id: str) -> bool:
        return media_buffer.check_restriction(journal_path(job_id), lane.network, buffer,
                                              media_buffer.Client(buffer["api_key"]))

    def publish(manifest: dict, *, delivery_retry: str | None = None, compacted: bool = False,
                check_only: bool = False) -> dict:
        text = manifest["text"] if is_x else manifest["caption"]

        def topic_guard() -> None:
            if blocked_topic(manifest["title"], text):
                raise media_direct_publish.Rejected("editorial_topic_blocked")

        journal = journal_path(manifest["id"])
        deadline = media_direct_publish.parse_timestamp(manifest["publish_at"]) + media_schedule.GRACE

        def buffer_guard() -> None:
            # Runs right before the one send. A later look for the link must not refuse a post that is already out.
            if media_schedule.lane_paused(schedule, db_path=db):
                raise media_direct_publish.NotSent("paused_restriction")
            topic_guard()
            if datetime.now(timezone.utc) > deadline:
                raise media_direct_publish.NotSent("slot_expired")
            if not release_has_worker(platform=platform) or media_schedule_runtime.config(platform) != schedule:
                raise media_direct_publish.NotSent("schedule_inactive")

        if buffer is not None:
            try:
                return media_buffer.publish(manifest, journal, buffer, media_buffer.Client(buffer["api_key"]),
                                            record, guard=buffer_guard, delivery_retry=delivery_retry,
                                            compacted=compacted, check_only=check_only)
            except media_direct_publish.PublishError as error:
                # Reason codes are fixed strings without post text or credentials.
                if str(error) != "awaiting_confirmation":
                    print(f"{platform}_buffer_{error}", file=sys.stderr)
                raise

        if "video" in manifest or manifest.get("ai_generated"):
            # The direct way has no AI label: a labelled post waits for Buffer rather than go out without it.
            raise media_direct_publish.NotSent("waiting_provider")

        # The direct path is called once for a planned post and never repeats a send.
        topic_guard()
        request = api_request(platform, token)

        def request_in_slot(method: str, path: str, body: dict | None) -> dict:
            guarded = path in ("/2/media/upload", "/2/tweets") if is_x else path.endswith("/media_publish")
            if method == "POST" and guarded:
                if datetime.now(timezone.utc) > deadline:
                    raise media_direct_publish.PublishError("slot_expired")
                if not release_has_worker(platform=platform) or media_schedule_runtime.config(platform) != schedule:
                    raise media_direct_publish.PublishError("schedule_inactive")
            return request(method, path, body)

        for attempt in range(6):
            try:
                return media_direct_publish.publish(manifest, journal, request_in_slot, record)
            except media_direct_publish.PublishError as error:
                if str(error) != "instagram_carousel_not_ready" or attempt == 5:
                    raise
                # The provider is preparing the already-journaled carousel. No public POST happened.
                time.sleep(5)
        raise AssertionError("unreachable carousel retry state")

    def record_outcome(outcome: str) -> None:
        media_schedule_runtime.record_health(platform=platform, provider_configured=True,
                                             editorial_filter=True, outcome=outcome)

    # Degraded health is reported to the panel. Scheduled sends still run so a recovered lane
    # can prove it works and clear the refusal streak with a verified publication.
    media_schedule.dispatch_due(schedule, publish, db_path=db, provider_configured=True,
                                resumable=buffer is not None, recover_delivery=buffer is not None,
                                per_day=per_day, on_provider_outcome=record_outcome,
                                check_restriction=check_restriction if buffer is not None and not is_x else None,
                                confirm_network=confirm_network if buffer is not None and not is_x else None)
    return 0


def _return_unsent(job_id: str, dry_run: bool) -> int:
    """--return-unsent: queue one post again after Buffer's list proves that it never went out."""
    db = media_factory.default_db_path()
    for platform in media_schedule_runtime.LANES:
        try:
            schedule = media_schedule_runtime.config(platform)
            if schedule is None:
                continue
            buffer = media_schedule_runtime.buffer_settings(platform)

            def confirm(manifest: dict, now: datetime, dry_run: bool) -> None:
                if buffer is None:
                    raise media_direct_publish.CheckLater("waiting_provider", 60)
                media_buffer.confirm_unsent(manifest, db.parent / "direct-publisher" / f"{manifest['id']}.json",
                                            buffer, media_buffer.Client(buffer["api_key"]), now=now, dry_run=dry_run)

            row = media_schedule.return_unsent(
                schedule, job_id, confirm, db_path=db, dry_run=dry_run,
                per_day=media_schedule_runtime.per_day(platform, media_schedule_runtime._slots_a_day(schedule)))
        except media_schedule.ScheduleError as error:
            if error.message == "job_not_found":
                continue
            print(f"{platform} {job_id} {error.message}", file=sys.stderr)
            return 1
        except media_direct_publish.PublishError as error:
            print(f"{platform} {job_id} {error}", file=sys.stderr)
            return 1
        print(f"{platform} {job_id} {'would_queue' if dry_run else row['status']} {row['due_at']}")
        return 0
    print("job_not_found", file=sys.stderr)
    return 1


def _run_schedule(platform: str) -> int:
    try:
        schedule = media_schedule_runtime.config(platform)
        if schedule is None or (platform != "instagram" and not release_has_worker(platform=platform)):
            return 0
        return _process_schedule(platform, schedule)
    except Exception:
        print(f"{platform}_schedule_unavailable", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    args = argv or []
    if args[:1] == ["--return-unsent"] and (len(args) == 2 or args[2:] == ["--dry-run"]):
        if not release_has_worker():
            print("release_not_ready", file=sys.stderr)
            return 1
        return _return_unsent(args[1], len(args) == 3)
    if args and args not in (["--check-old-refusals"], ["--check-old-refusals", "--dry-run"]):
        print("usage: media_schedule_worker.py [--check-old-refusals [--dry-run] | --return-unsent ID [--dry-run]]",
              file=sys.stderr)
        return 2
    OLD_REFUSALS.update(enabled=bool(args), dry_run="--dry-run" in args)
    if not release_has_worker():
        return 0
    lanes = tuple(media_schedule_runtime.LANES)
    with ThreadPoolExecutor(max_workers=len(lanes)) as workers:
        return max(workers.map(_run_schedule, lanes))


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (OSError, ValueError):
        raise SystemExit("media_schedule_unavailable") from None
