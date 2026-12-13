"""«Итерации» на странице «Сегодня» (Max 13.12: «тут ничего не могу делать, лучше используй итерации»).

Вместо «Результатов недели», которые можно было только смотреть, страница показывает вложенные итерации плана жизни:
неделя → месяц → год → пять лет → видение. У каждой итерации есть цель и пункты; пункт отмечается, правится, добавляется
и удаляется прямо на сайте. Owner only.

Всё хранится в одном приватном файле на Mac mini, ~/.agent-bridge/iterations.json (0600). В публичный репозиторий и
на публичную страницу текст плана не попадает: здесь только код. Jarvis живёт на той же машине и может читать этот файл.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
LEVELS = ("week", "month", "year", "five", "vision")
LEVEL_NAMES = {"week": "Неделя", "month": "Месяц", "year": "Год", "five": "5 лет", "vision": "10 лет"}
MAX_ITERATIONS = 200
MAX_ITEMS = 30
MAX_TEXT = 200
MAX_TITLE = 80
MAX_BODY_BYTES = 2048
OPS = {"create", "goal", "add", "toggle", "edit", "remove"}
_ID = re.compile(r"^[a-z0-9]{6,16}$")
_LOCK = threading.Lock()


def _home() -> Path:
    custom = os.environ.get("DASHBOARD_TODAY_HOME")
    return Path(custom) if custom else Path.home()


def _path() -> Path:
    return _home() / ".agent-bridge" / "iterations.json"


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    clean = " ".join(value.split())
    return "" if re.search(r"[\x00-\x1f\x7f]", clean) else clean[:limit]


def _day(value: Any) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _new_id() -> str:
    return secrets.token_hex(4)


def _clean_item(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    text = _text(raw.get("text"), MAX_TEXT)
    item_id = raw.get("id") if isinstance(raw.get("id"), str) and _ID.match(raw["id"]) else _new_id()
    return {"id": item_id, "text": text, "done": raw.get("done") is True} if text else None


def _clean_iteration(raw: Any) -> dict | None:
    if not isinstance(raw, dict) or raw.get("level") not in LEVELS:
        return None
    start, end = _day(raw.get("from")), _day(raw.get("to"))
    if not start or not end or end < start:
        return None
    raw_items = raw.get("items") if isinstance(raw.get("items"), list) else []
    items = [item for item in (_clean_item(x) for x in raw_items[:MAX_ITEMS]) if item]
    return {
        "id": raw["id"] if isinstance(raw.get("id"), str) and _ID.match(raw["id"]) else _new_id(),
        "level": raw["level"], "from": start, "to": end,
        "title": _text(raw.get("title"), MAX_TITLE), "goal": _text(raw.get("goal"), MAX_TEXT),
        "items": items,
    }


def _load() -> list[dict]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    raw = data.get("iterations") if isinstance(data, dict) else None
    rows = [it for it in (_clean_iteration(x) for x in (raw if isinstance(raw, list) else [])[:MAX_ITERATIONS]) if it]
    seen, unique = set(), []
    for it in rows:  # повторный id ломал бы правку одной итерации
        if it["id"] not in seen:
            seen.add(it["id"])
            unique.append(it)
    return unique


def _save(rows: list[dict], now: datetime) -> None:
    folder = _path().parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".iterations.", suffix=".tmp", dir=folder)  # сразу 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"iterations": rows, "updated_at": now.isoformat(timespec="seconds")}, fh,
                      ensure_ascii=False, indent=1)
        os.replace(tmp, _path())
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def default_span(level: str, today: date) -> tuple[str, str]:
    """Границы новой итерации, если её заводят со страницы: неделя Пн–Вс, месяц, год, пять лет, десять лет."""
    if level == "week":
        start = today - timedelta(days=today.weekday())
        return start.isoformat(), (start + timedelta(days=6)).isoformat()
    if level == "month":
        nxt = date(today.year + (today.month == 12), today.month % 12 + 1, 1)
        return today.replace(day=1).isoformat(), (nxt - timedelta(days=1)).isoformat()
    years = {"year": 0, "five": 4, "vision": 9}[level]
    return date(today.year, 1, 1).isoformat(), date(today.year + years, 12, 31).isoformat()


def _pick(rows: list[dict], level: str, today: str) -> dict | None:
    """Итерация уровня, которая идёт сегодня; если такой нет — ближайшая будущая (год 2027 в декабре 2026)."""
    same = [it for it in rows if it["level"] == level]
    now = [it for it in same if it["from"] <= today <= it["to"]]
    if now:
        return min(now, key=lambda it: (it["to"], it["from"]))
    ahead = [it for it in same if it["from"] > today]
    return min(ahead, key=lambda it: it["from"]) if ahead else None


def _view(it: dict | None, today: str) -> dict | None:
    if not it:
        return None
    left = (date.fromisoformat(it["to"]) - date.fromisoformat(today)).days
    return {**it, "done": sum(i["done"] for i in it["items"]), "total": len(it["items"]),
            "state": "ahead" if it["from"] > today else "now", "days_left": max(0, left)}


def overview(now: datetime | None = None) -> dict:
    now = (now or datetime.now(PARIS)).astimezone(PARIS)
    today = now.date().isoformat()
    rows = _load()
    levels = [{"level": lv, "name": LEVEL_NAMES[lv], "current": _view(_pick(rows, lv, today), today)} for lv in LEVELS]
    return {"state": "ready", "date": today, "levels": levels, "count": len(rows)}


def _find(rows: list[dict], iteration_id: Any) -> dict:
    for it in rows:
        if it["id"] == iteration_id:
            return it
    raise LookupError("iteration_not_found")


def _find_item(it: dict, item_id: Any) -> dict:
    for item in it["items"]:
        if item["id"] == item_id:
            return item
    raise LookupError("item_not_found")


def change(body: Any, now: datetime | None = None) -> dict:
    """Одна правка со страницы. Ошибка в запросе — ValueError, нет такой итерации или пункта — LookupError."""
    if not isinstance(body, dict) or body.get("op") not in OPS:
        raise ValueError("unknown_op")
    now = (now or datetime.now(PARIS)).astimezone(PARIS)
    op = body["op"]
    with _LOCK:
        rows = _load()
        if op == "create":
            level = body.get("level")
            if level not in LEVELS:
                raise ValueError("bad_level")
            if len(rows) >= MAX_ITERATIONS:
                raise ValueError("too_many_iterations")
            start, end = default_span(level, now.date())
            start, end = _day(body.get("from")) or start, _day(body.get("to")) or end
            if end < start:
                raise ValueError("bad_dates")
            rows.append({"id": _new_id(), "level": level, "from": start, "to": end,
                         "title": _text(body.get("title"), MAX_TITLE), "goal": _text(body.get("goal"), MAX_TEXT),
                         "items": []})
        else:
            it = _find(rows, body.get("iteration"))
            if op == "goal":
                it["goal"] = _text(body.get("text"), MAX_TEXT)
            elif op == "add":
                text = _text(body.get("text"), MAX_TEXT)
                if not text:
                    raise ValueError("text_required")
                if len(it["items"]) >= MAX_ITEMS:
                    raise ValueError("too_many_items")
                it["items"].append({"id": _new_id(), "text": text, "done": False})
            elif op == "toggle":
                if not isinstance(body.get("done"), bool):
                    raise ValueError("done_required")
                _find_item(it, body.get("item"))["done"] = body["done"]
            elif op == "edit":
                text = _text(body.get("text"), MAX_TEXT)
                if not text:
                    raise ValueError("text_required")
                _find_item(it, body.get("item"))["text"] = text
            else:  # remove
                item = _find_item(it, body.get("item"))
                it["items"] = [x for x in it["items"] if x is not item]
        _save(rows, now)
    return overview(now)
