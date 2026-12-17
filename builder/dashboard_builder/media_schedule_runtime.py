"""Private schedule configuration and worker health in Command Center."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import tempfile
from typing import NamedTuple

from . import media_buffer, media_factory, media_schedule


class Lane(NamedTuple):
    """One account with its own calendar, queue and Buffer access."""

    network: str  # what the post is made for: instagram or x
    config: str
    health: str
    buffer: str
    publication: str  # the platform of its published posts in the content factory
    account: str | None = None  # the only account this lane may ever send to


ART_X_ACCOUNT = "arteuphoriaclub"
# The first two keep the names they had when Art Euphoria was the only project.
LANES = {
    "instagram": Lane("instagram", "posting-schedule.json", "posting-schedule-runtime.json", "art-buffer.json",
                      "instagram"),
    "x": Lane("x", "posting-schedule-x.json", "posting-schedule-x-runtime.json", "art-buffer.json",
              media_factory.ART_X_PLATFORM, ART_X_ACCOUNT),
    "instagram-ai": Lane("instagram", "posting-schedule-instagram-ai.json",
                         "posting-schedule-instagram-ai-runtime.json", "ai-buffer.json",
                         media_factory.AI_INSTAGRAM_PLATFORM, media_schedule.AI_INSTAGRAM_ACCOUNT),
    "x-ai": Lane("x", "posting-schedule-x-ai.json", "posting-schedule-x-ai-runtime.json", "ai-buffer.json",
                 "x", media_schedule.AI_X_ACCOUNT),
}
PER_DAY_FILE = "posting-per-day.json"
DEFAULT_PER_DAY = 1  # until the owner says otherwise


def _read(name: str) -> dict | None:
    return _read_private(media_factory.default_db_path().with_name(name))


def _read_private(path: Path) -> dict | None:
    try:
        raw = _private_bytes(path)
    except FileNotFoundError:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid_schedule_file")
    return data


def _private_bytes(path: Path) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("unsafe_schedule_file")
        raw = handle.read(16 * 1024 + 1)
    if len(raw) > 16 * 1024:
        raise ValueError("schedule_file_too_large")
    return raw


def _lane(platform):
    if platform not in LANES:
        raise media_schedule.ScheduleError("invalid_schedule_platform")
    return LANES[platform]


def config(platform: str = "instagram") -> dict | None:
    lane = _lane(platform)
    data = _read(lane.config)
    if data is None:
        return None
    schedule = media_schedule.validate_config(data, platform=lane.network)
    # Without a fixed name Art Euphoria may rename its Instagram, but not into the other project's.
    if schedule["account"] != lane.account if lane.account else schedule["account"] == media_schedule.AI_INSTAGRAM_ACCOUNT:
        raise ValueError("unexpected_schedule_account")
    return schedule


def per_day(platform: str, slots: int) -> int:
    """How many posts a day whoever prepares them should plan; never more than the day has slots."""
    _lane(platform)
    try:
        wanted = (_read(PER_DAY_FILE) or {}).get(platform)
    except (OSError, ValueError):
        wanted = None
    return min(wanted if type(wanted) is int and wanted >= 0 else DEFAULT_PER_DAY, slots)


def _slots_a_day(schedule: dict) -> int:
    return min(len(day) for day in schedule["week"].values())


def set_per_day(platform: str, schedule: dict, value: object) -> dict:
    """The owner's number. Posts that are already planned stay where they are."""
    _lane(platform)
    most = _slots_a_day(schedule)
    if type(value) is not int or not 0 <= value <= most:
        raise media_schedule.ScheduleError("invalid_per_day")
    _write(media_factory.default_db_path().with_name(PER_DAY_FILE), {**(_read(PER_DAY_FILE) or {}), platform: value})
    return {"per_day": value, "max_per_day": most}


def buffer_settings_path(platform: str = "instagram") -> Path:
    # Never beside the database: CONTENT_FACTORY_DB may point into a served folder, while the
    # web server refuses everything under ~/.agent-bridge.
    return Path.home() / ".agent-bridge" / LANES[platform].buffer


def _shared_key(source: object) -> str:
    """The key of a service that already uses this Buffer account, read in its own private file.

    The key stays in one place: a second copy would be forgotten when the key is replaced.
    """
    if not isinstance(source, dict) or set(source) != {"file", "name"} or not all(
            isinstance(value, str) and value for value in source.values()):
        raise ValueError("invalid_buffer_key_source")
    path = (Path.home() / source["file"]).resolve()
    if not path.is_relative_to(Path.home().resolve()):
        raise ValueError("invalid_buffer_key_source")
    # The last line wins, as it does for the service that owns the file.
    for line in reversed(_private_bytes(path).decode("utf-8").splitlines()):
        name, found, value = line.partition("=")
        if found and name.strip() == source["name"]:
            return value.strip().strip("\"'")
    raise ValueError("buffer_key_not_found")


def buffer_settings(platform: str) -> dict | None:
    """Private Buffer access for this platform; None means that Buffer is not connected."""
    data = _read_private(buffer_settings_path(platform))
    if data is None:
        return None
    if "key_from" in data:
        data = {**data, "api_key": _shared_key(data["key_from"])}
    settings = media_buffer.validate_config(data)
    return settings if LANES[platform].network in settings["channels"] else None


def save_buffer_settings(settings: dict) -> Path:
    path = buffer_settings_path()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    _write(path, media_buffer.validate_config(settings))
    return path


def _health(platform: str) -> dict:
    try:
        health = _read(LANES[platform].health) or {}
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
    most = _slots_a_day(schedule)
    limit = per_day(platform, most)
    data = media_schedule.overview(schedule, provider_configured=available, per_day=limit)
    return {**data, "state": "ready", "per_day": limit, "max_per_day": most, "worker_online": bool(health),
            "provider_configured": credentials, "editorial_filter": health.get("editorial_filter") is True}


def act(platform: str, schedule: dict, body: dict) -> dict:
    """An owner request. «Publish now» needs a working sender, otherwise it would only lose its slot."""
    if set(body) == {"per_day"}:
        return set_per_day(platform, schedule, body["per_day"])
    if "now_id" in body:
        health = _health(platform)
        # A lane red only from Buffer refusals still takes «publish now»: it is how the owner checks
        # a repaired channel right away, and a success clears the streak.
        access = health.get("credentials", health.get("provider_configured"))
        if access is not True or health.get("editorial_filter") is not True:
            raise media_schedule.ScheduleError("sender_unavailable", 409)
    return media_schedule.act(schedule, body, per_day=per_day(platform, _slots_a_day(schedule)))


def record_health(*, provider_configured: bool, editorial_filter: bool, platform: str = "instagram",
                  outcome: str | None = None) -> None:
    name = LANES[platform].health
    path = media_factory.default_db_path().with_name(name)
    try:
        # Keep the refusal streak across idle ticks, worker restarts and stale heartbeats.
        previous = _read(name) or {}
    except (OSError, ValueError):
        previous = {}
    refusals = previous.get("consecutive_refusals")
    refusals = refusals if type(refusals) is int and 0 <= refusals <= 2 else 0
    last_success = previous.get("last_success_at")
    checked_at = datetime.now(timezone.utc).isoformat()
    if outcome == "published":
        refusals, last_success = 0, checked_at
    elif outcome == "provider_refused":
        refusals = min(refusals + 1, 2)
    # «credentials» is the access itself; «provider_configured» also turns false after two refusals.
    _write(path, {"checked_at": checked_at, "provider_configured": provider_configured and refusals < 2,
                  "credentials": provider_configured,
                  "editorial_filter": editorial_filter, "consecutive_refusals": refusals,
                  "last_success_at": last_success, "last_error": "provider_refused" if refusals else None})


def _write(path: Path, payload: dict) -> None:
    # NamedTemporaryFile creates the file readable by its owner only.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        try:
            json.dump(payload, handle)
            handle.flush()
            os.replace(handle.name, path)
        finally:
            Path(handle.name).unlink(missing_ok=True)
