"""Private schedule configuration and worker health in Command Center."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import tempfile

from . import media_buffer, media_factory, media_schedule


ART_X_ACCOUNT = "arteuphoriaclub"
SCHEDULE_FILES = {
    "instagram": ("posting-schedule.json", "posting-schedule-runtime.json"),
    "x": ("posting-schedule-x.json", "posting-schedule-x-runtime.json"),
}


def _read(name: str) -> dict | None:
    return _read_private(media_factory.default_db_path().with_name(name))


def _read_private(path: Path) -> dict | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("unsafe_schedule_file")
        raw = handle.read(16 * 1024 + 1)
    if len(raw) > 16 * 1024:
        raise ValueError("schedule_file_too_large")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid_schedule_file")
    return data


def config(platform: str = "instagram") -> dict | None:
    data = _read(SCHEDULE_FILES[platform][0])
    if data is None:
        return None
    schedule = media_schedule.validate_config(data, platform=platform)
    if platform == "x" and schedule["account"] != ART_X_ACCOUNT:
        raise ValueError("unexpected_schedule_account")
    return schedule


def buffer_settings_path() -> Path:
    # Never beside the database: CONTENT_FACTORY_DB may point into a served folder, while the
    # web server refuses everything under ~/.agent-bridge.
    return Path.home() / ".agent-bridge" / "art-buffer.json"


def buffer_settings(platform: str) -> dict | None:
    """Private Buffer access for this platform; None means that Buffer is not connected."""
    data = _read_private(buffer_settings_path())
    if data is None:
        return None
    settings = media_buffer.validate_config(data)
    return settings if platform in settings["channels"] else None


def save_buffer_settings(settings: dict) -> Path:
    path = buffer_settings_path()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    _write(path, media_buffer.validate_config(settings))
    return path


def _health(platform: str) -> dict:
    try:
        health = _read(SCHEDULE_FILES[platform][1]) or {}
        when = datetime.fromisoformat(health["checked_at"])
        age = datetime.now(timezone.utc) - when
        if not timedelta(0) <= age < timedelta(minutes=3):
            return {}
        return health
    except (OSError, KeyError, TypeError, ValueError):
        return {}


def overview(platform: str = "instagram") -> dict:
    schedule = config(platform)
    if schedule is None:
        return {"state": "unconfigured"}
    health = _health(platform)
    credentials = health.get("provider_configured") is True
    available = credentials and health.get("editorial_filter") is True
    data = media_schedule.overview(schedule, provider_configured=available)
    return {**data, "state": "ready", "worker_online": bool(health),
            "provider_configured": credentials, "editorial_filter": health.get("editorial_filter") is True}


def act(platform: str, schedule: dict, body: dict) -> dict:
    """An owner request. «Publish now» needs a working sender, otherwise it would only lose its slot."""
    if "now_id" in body:
        health = _health(platform)
        if health.get("provider_configured") is not True or health.get("editorial_filter") is not True:
            raise media_schedule.ScheduleError("sender_unavailable", 409)
    return media_schedule.act(schedule, body)


def record_health(*, provider_configured: bool, editorial_filter: bool, platform: str = "instagram") -> None:
    path = media_factory.default_db_path().with_name(SCHEDULE_FILES[platform][1])
    payload = {"checked_at": datetime.now(timezone.utc).isoformat(),
               "provider_configured": provider_configured, "editorial_filter": editorial_filter}
    _write(path, payload)


def _write(path: Path, payload: dict) -> None:
    # NamedTemporaryFile creates the file readable by its owner only.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        try:
            json.dump(payload, handle)
            handle.flush()
            os.replace(handle.name, path)
        finally:
            Path(handle.name).unlink(missing_ok=True)
