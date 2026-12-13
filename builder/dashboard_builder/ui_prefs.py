"""One look of Command Center on every device (Max 2026-12-13: «не синхронизированы 2 аккаунта на мак про
и мак мини по всем вкладкам … сделай как на мак про»).

The menu order and names, the «Ещё» count, the Platforms order, archive and card size, the services
archive and style, hidden links, the theme and the «Сегодня» «Ещё» choice used to live only in each
browser's localStorage, so the MacBook Pro and the Mac mini showed two different sites. They now live
on the Mac mini as well. The page keeps localStorage as its fast copy and mirrors it here.

Until a device says «взять вид отсюда» the store is not seeded and nothing is mirrored, so the first
device that happens to load the page cannot overwrite the look Max set up on another one.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading

# Only these localStorage keys are shared. Owner tokens, caches of server data and per-session UI state
# (an open details block, the last Jarvis run) stay on their device.
SYNC_KEYS = (
    "command-center.tab-names.v2",
    "command-center.tab-order.v2",
    "command-center.tab-menu-count.v2",
    "command-center.platform-order.v1",
    "command-center.platform-archive.v1",
    "command-center.platform-card-scale.v1",
    "command-center.service-archive.v1",
    "command-center.service-style.v1",
    "command-center.links-hidden.v1",
    "command-center.theme.v3",
    "command-center.today-more.v1",
)
MAX_VALUE_CHARS = 8192
MAX_BODY_BYTES = 64 * 1024

_STORE_LOCK = threading.Lock()


def _clean_values(values: object) -> dict[str, str | None]:
    if not isinstance(values, dict):
        raise ValueError("prefs_expected")
    clean: dict[str, str | None] = {}
    for key, value in values.items():
        if key not in SYNC_KEYS:
            raise ValueError("unknown_key")
        if value is not None and (not isinstance(value, str) or len(value) > MAX_VALUE_CHARS):
            raise ValueError("invalid_value")
        clean[key] = value
    return clean


def validate_change(payload: object) -> tuple[dict[str, str | None], bool]:
    """``{"set": {key: value-or-null}}`` changes some keys; ``{"replace": {...}}`` makes this device's look the shared one."""
    if not isinstance(payload, dict) or len(payload) != 1 or not set(payload) <= {"set", "replace"}:
        raise ValueError("change_expected")
    replace = "replace" in payload
    return _clean_values(payload["replace" if replace else "set"]), replace


def load_prefs(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        prefs = {key: value for key, value in _clean_values(data.get("prefs", {})).items() if value is not None}
        stamp = data.get("updated_at")
        return {"seeded": bool(data.get("seeded")), "prefs": prefs, "updated_at": stamp if isinstance(stamp, str) else None}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"seeded": False, "prefs": {}, "updated_at": None}


def save_prefs(path: Path, payload: object, *, now: datetime | None = None) -> dict:
    values, replace = validate_change(payload)
    path = Path(path)
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with _STORE_LOCK:
        current = load_prefs(path)
        if not replace and not current["seeded"]:
            # Nothing is shared yet: a single change must not decide the look of every device.
            raise ValueError("not_seeded")
        prefs = {} if replace else dict(current["prefs"])
        for key, value in values.items():
            if value is None:
                prefs.pop(key, None)
            else:
                prefs[key] = value
        record = {"seeded": True, "prefs": prefs, "updated_at": stamp}
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".ui-prefs.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(record, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.chmod(temp, 0o600)
            os.replace(temp, path)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise
    return record
