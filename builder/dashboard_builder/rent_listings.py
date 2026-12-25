"""«Аренда»: статистика объявлений о сдаче квартиры на Циане, Домклике и Яндекс Недвижимости.

Макс 2026-12-25: «сделай дашбордик, который обновляется, как медиа отдел… просмотры, лайки, статистика,
кто написал, кому ответить». Owner only.

Цифры не собираются здесь: их дважды в день снимает проверка объявлений в Chrome Макса и пишет одним
файлом в приватный репозиторий HQ (``hq/rent/kharitonyevsky-stats.json``), а Mac mini подтягивает ``main``
в ``~/HQ``. Формат описан в ``hq/rent/README.md``:

  {"schema": 1, "listing": "...", "price_rub": 250000,
   "platforms": [{"id": "cian", "name": "Циан", "url": "https://...", "status": "active", "until": "2027-01-24"}],
   "snapshots": [{"at": "2026-12-25T18:13:00Z", "cian": {"impressions": 1200, "views": 85, "favorites": 6,
                  "calls": 1, "chats": 2}}],
   "inbox": [{"id": "cian-1", "platform": "cian", "who": "Анна", "text": "...", "at": "...",
              "answered": false, "url": "https://..."}]}

Цифры в снимке — накопленные итоги из кабинета. Неизвестное остаётся неизвестным (``None``), а не нулём.
Страница ничего не отправляет арендаторам и не меняет объявления: только показывает.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PLATFORMS: dict[str, str] = {"cian": "Циан", "domclick": "Домклик", "yandex": "Яндекс Недвижимость"}
METRICS = ("impressions", "views", "favorites", "calls", "chats")
STATUSES = ("active", "moderation", "publishing", "draft", "off")
# Checks run at 10:13 and 19:13 Paris: a gap above 14 h means a run was missed.
STALE_HOURS = 14
DAY_GAP_HOURS = 20
SERIES_DAYS = 14
MAX_SNAPSHOTS = 400
MAX_INBOX = 200
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def store_path() -> Path:
    custom = os.environ.get("DASHBOARD_RENT_FILE")
    return Path(custom) if custom else Path.home() / "HQ" / "hq" / "rent" / "kharitonyevsky-stats.json"


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _url(value: Any) -> str | None:
    text = _text(value, 400)
    return text if text.startswith("https://") else None


def _when(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value < 0 or value > 10**9:  # NaN, negative, absurd
        return None
    return int(value)


def _iso(moment: datetime | None) -> str | None:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if moment else None


def _snapshots(raw: Any) -> list[dict]:
    """Valid snapshots, oldest first: {"at": datetime, "<platform>": {metric: int | None}}."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        at = _when(item.get("at"))
        if not at:
            continue
        snap: dict[str, Any] = {"at": at}
        for pid in PLATFORMS:
            values = item.get(pid)
            if isinstance(values, dict):
                snap[pid] = {metric: _count(values.get(metric)) for metric in METRICS}
        out.append(snap)
    out.sort(key=lambda snap: snap["at"])
    return out[-MAX_SNAPSHOTS:]


def _latest_value(snaps: list[dict], pid: str, metric: str, before: datetime | None = None) -> tuple[int | None, datetime | None]:
    for snap in reversed(snaps):
        if before and snap["at"] > before:
            continue
        value = (snap.get(pid) or {}).get(metric)
        if value is not None:
            return value, snap["at"]
    return None, None


def _platform_view(meta: dict, snaps: list[dict], now: datetime) -> dict:
    pid = meta["id"]
    latest: dict[str, int | None] = {}
    day: dict[str, int | None] = {}
    for metric in METRICS:
        value, at = _latest_value(snaps, pid, metric)
        latest[metric] = value
        day[metric] = None
        if value is not None and at is not None:
            old, _ = _latest_value(snaps, pid, metric, before=at - timedelta(hours=DAY_GAP_HOURS))
            if old is not None and old <= value:
                day[metric] = value - old
    # Views per day for the bars: the day's last total minus the previous day's last total.
    by_day: dict[str, int] = {}
    for snap in snaps:
        value = (snap.get(pid) or {}).get("views")
        if value is not None:
            by_day[snap["at"].date().isoformat()] = value
    series = []
    today = now.date()
    previous: int | None = None
    days = sorted(by_day)
    start = (today - timedelta(days=SERIES_DAYS - 1)).isoformat()
    for key in days:
        # The listings went up on 2026-12-25, so the first day's total is that day's views.
        if key >= start:
            series.append({"day": key, "views": max(0, by_day[key] - (previous or 0))})
        previous = by_day[key]
    # «Проверено» = the last snapshot that actually carried a number for this site, not an empty check.
    seen = [snap["at"] for snap in snaps if any(v is not None for v in (snap.get(pid) or {}).values())]
    seen_at = seen[-1] if seen else None
    return {**meta, "latest": latest, "day": day, "series": series, "seen_at": _iso(seen_at),
            "stale": seen_at is not None and now - seen_at > timedelta(hours=STALE_HOURS)}


def _platforms(raw: Any) -> list[dict]:
    listed = {}
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and item.get("id") in PLATFORMS and item["id"] not in listed:
            status = item.get("status") if item.get("status") in STATUSES else None
            until = item.get("until") if isinstance(item.get("until"), str) and _DAY.match(item["until"]) else None
            listed[item["id"]] = {"id": item["id"], "name": _text(item.get("name"), 40) or PLATFORMS[item["id"]],
                                  "url": _url(item.get("url")), "status": status, "until": until}
    # All three platforms are always shown, so a missing one reads «нет данных», not silence.
    return [listed.get(pid) or {"id": pid, "name": name, "url": None, "status": None, "until": None}
            for pid, name in PLATFORMS.items()]


def _inbox(raw: Any) -> list[dict]:
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or item.get("platform") not in PLATFORMS:
            continue
        at = _when(item.get("at"))
        out.append({"id": _text(item.get("id"), 80), "platform": item["platform"],
                    "who": _text(item.get("who"), 60) or "Без имени", "text": _text(item.get("text"), 280),
                    "at": _iso(at), "answered": item.get("answered") is True, "url": _url(item.get("url"))})
    out.sort(key=lambda item: item["at"] or "", reverse=True)
    return out[:MAX_INBOX]


def _sum(platforms: list[dict], field: str, metric: str) -> int | None:
    values = [p[field][metric] for p in platforms if p[field][metric] is not None]
    return sum(values) if values else None


def _covered(platforms: list[dict], field: str, metric: str) -> list[str]:
    """Which sites a total is made of, so a partial sum never reads as the total of all three."""
    return [p["id"] for p in platforms if p[field][metric] is not None]


def overview(path: Path | None = None, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    path = path or store_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"state": "missing", "platforms": [], "to_reply": [], "answered": 0}
    except (OSError, ValueError):
        return {"state": "unreadable", "platforms": [], "to_reply": [], "answered": 0}
    if not isinstance(data, dict):
        return {"state": "unreadable", "platforms": [], "to_reply": [], "answered": 0}
    snaps = _snapshots(data.get("snapshots"))
    platforms = [_platform_view(meta, snaps, now) for meta in _platforms(data.get("platforms"))]
    inbox = _inbox(data.get("inbox"))
    # Fresh only if some site gave real numbers recently; an empty check does not refresh old figures.
    observed = [_when(p["seen_at"]) for p in platforms if p["seen_at"]]
    updated = max(observed) if observed else None
    price = _count(data.get("price_rub"))
    return {
        "state": "ready",
        "listing": _text(data.get("listing"), 120),
        "price_rub": price,
        "updated_at": _iso(updated),
        "stale": updated is None or now - updated > timedelta(hours=STALE_HOURS),
        "snapshots": len(snaps),
        "platforms": platforms,
        "totals": {"latest": {m: _sum(platforms, "latest", m) for m in METRICS},
                   "day": {m: _sum(platforms, "day", m) for m in METRICS},
                   "covered": {m: _covered(platforms, "latest", m) for m in METRICS},
                   "day_covered": {m: _covered(platforms, "day", m) for m in METRICS}},
        "to_reply": [item for item in inbox if not item["answered"]],
        "answered": sum(1 for item in inbox if item["answered"]),
    }
