"""«Сегодня»: приветствие, погода и три уровня дня — Тело, Дела, Общение (Max 06.12: «мне не важны часы»,
«погоду, приветствие, lvl продуктивности по спорту, коммуникациям, делам, должно быть соединено с тем, что делает
сейчас Jarvis»). Owner only.

Сервер живёт на том же Mac mini и под тем же пользователем, что и Jarvis, поэтому читает его файлы напрямую и
ничего в них не меняет:

  ~/hermes-jarvis/day-plan-live/plans/<день>.json        план дня: блок kind "main" — до трёх главных дел
  ~/hermes-jarvis/day-plan-live/state/summary-cache.json погода (раз в день) и время последнего прохода плана
  ~/hermes-jarvis/state/close-journal.jsonl              какие дела Jarvis завёл и закрыл
  ~/HQ/hq/jarvis-topics/week.md (+ week-marks.json)      три результата недели и ручные отметки
  ~/HQ/corp-crm/telegram/messages.db                     личные чаты: только счёт, текст и имена не читаются
  ~/.agent-bridge/today-sport.json                       дни тренировок; единственный файл, куда пишет страница

Проценты считаются только там, где есть знаменатель: дела — сделано из главных дел дня; общение — доля личных
чатов за окно, где собеседник не ждёт ответа дольше суток; тело — тренировки недели из цели. Нет данных — уровня
нет, а не 0. План, погода и результаты недели за чужой день или неделю не показываются.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")  # день Jarvis и доски задач считается по Парижу
SPORT_GOAL = 3  # тренировок в неделю = 100 %
TALK_WINDOW_DAYS = 14
MAX_MAIN = 3
MAX_WEEK = 3
MAX_ACTIONS = 8
MAX_SPORT_DAYS = 800
MAX_BODY_BYTES = 512
JOURNAL_TAIL_BYTES = 128 * 1024
CARD_TTL_S = 60
ACTION_KINDS = {"cc_create": "created", "cc_create_tax": "created", "cc_close": "closed",
                "pos_close_twin_done": "closed"}
WEEK_MARKS = {"✅": "done", "✖": "open"}
_WEEK_HEAD = re.compile(r"(\d{1,2})\.(\d{1,2})\s*[–—-]\s*(\d{1,2})\.(\d{1,2})\.(\d{4})")
_WEEK_ROW = re.compile(r"^(\d)[.)]\s+(.+)$")
_CARD = re.compile(r"cc(\d{1,7})")
_MARKUP = re.compile(r"</?[a-zA-Z][^<>]{0,60}>|\*\*|__|`")
_SPORT_LOCK = threading.Lock()
_CARDS: dict[str, tuple[bool, float]] = {}


def _home() -> Path:
    custom = os.environ.get("DASHBOARD_TODAY_HOME")
    return Path(custom) if custom else Path.home()


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _text(value: Any, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _plain(value: Any, limit: int) -> str:
    """Строка плана или week.md без разметки Telegram и Markdown: страница показывает её как текст."""
    return _text(_MARKUP.sub("", value), limit) if isinstance(value, str) else ""


def _int(value: Any, low: int, high: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    return int(round(value)) if low <= value <= high else None


def _day(value: Any) -> str | None:
    try:
        return date.fromisoformat(value).isoformat() if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        return None


def _clock(value: Any) -> str:
    text = _text(value, 5)
    return text if len(text) == 5 and text[2] == ":" and text.replace(":", "").isdigit() else ""


def _stamp(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1e9 < value < 1e11:
        return None
    return datetime.fromtimestamp(value, PARIS)


def card_states(pages: list[str]) -> dict[str, bool | None]:
    """Закрыта ли карточка Канбана ccNNN. Ответ живёт минуту; GitHub молчит — статус неизвестен (None)."""
    from dashboard_builder.personal_kanban import Board

    fresh = {p: _CARDS[p][0] for p in pages if p in _CARDS and time.monotonic() - _CARDS[p][1] < CARD_TTL_S}
    missing = [p for p in pages if p not in fresh]
    if not missing:
        return fresh
    try:
        board = Board()
    except Exception:
        return {**{p: None for p in missing}, **fresh}

    def one(page: str) -> bool | None:
        try:
            issue = board.api("GET", f"{board.root}/issues/{int(_CARD.fullmatch(page)[1])}")
        except Exception:
            return None
        return issue.get("state") == "closed" if isinstance(issue, dict) else None

    with ThreadPoolExecutor(max_workers=3) as pool:
        for page, done in zip(missing, pool.map(one, missing)):
            fresh[page] = done
            if done is not None:
                _CARDS[page] = (done, time.monotonic())
    return fresh


def _main(home: Path, today: str, cards: Callable[[list[str]], dict]) -> dict | None:
    plan = _read(home / "hermes-jarvis" / "day-plan-live" / "plans" / f"{today}.json")
    if _day(plan.get("date")) != today:
        return None
    blocks = plan.get("blocks") if isinstance(plan.get("blocks"), list) else []
    items = next((b.get("items") for b in blocks if isinstance(b, dict) and b.get("kind") == "main"), None)
    rows = []
    for item in items if isinstance(items, list) else []:
        text = _plain(item.get("text"), 160) if isinstance(item, dict) else ""
        if text and len(rows) < MAX_MAIN:
            page = item.get("page") if isinstance(item.get("page"), str) and _CARD.fullmatch(item["page"]) else ""
            # У пункта без карточки отметку ставит сам Jarvis; у старой страницы Notion статус отсюда не узнать.
            done = True if item.get("done") is True else None if item.get("page") else False
            rows.append({"text": text, "goal": _text(item.get("goal"), 12), "done": done, "page": page})
    if not rows:
        return None
    pages = [r["page"] for r in rows if r["page"] and r["done"] is not True]
    states = cards(pages) if pages else {}
    for row in rows:
        page = row.pop("page")
        if page and row["done"] is not True:
            row["done"] = states.get(page)
    known = all(r["done"] is not None for r in rows)
    return {"items": rows, "done": sum(r["done"] is True for r in rows), "total": len(rows), "known": known}


def _week(home: Path, today: str) -> dict | None:
    folder = home / "HQ" / "hq" / "jarvis-topics"
    try:
        lines = (folder / "week.md").read_text(encoding="utf-8").splitlines()[:40]
    except (OSError, ValueError):
        return None
    head = _WEEK_HEAD.search(lines[0]) if lines else None
    if not head:
        return None
    d1, m1, d2, m2, year = map(int, head.groups())
    try:
        end = date(year, m2, d2)
        start = date(year if m1 <= m2 else year - 1, m1, d1)
    except ValueError:
        return None
    if not start.isoformat() <= today <= end.isoformat():
        return None  # в файле прошлая неделя: новые результаты ещё не выбраны, чужие не показываем
    marks = _read(folder / "week-marks.json")
    rows = []
    for line in lines[1:]:
        row = _WEEK_ROW.match(line.strip())
        if row and len(rows) < MAX_WEEK and _plain(row[2], 160):
            rows.append({"text": _plain(row[2], 160), "mark": WEEK_MARKS.get(str(marks.get(row[1])), "unknown")})
    if not rows:
        return None
    return {"items": rows, "done": sum(r["mark"] == "done" for r in rows), "total": len(rows), "to": end.isoformat()}


def _weather(cache: dict, today: str) -> dict | None:
    raw = cache.get("weather")
    if _day(cache.get("day")) != today or not isinstance(raw, dict) or _int(raw.get("now"), -60, 60) is None:
        return None
    return {"now": _int(raw.get("now"), -60, 60), "min": _int(raw.get("min"), -60, 60),
            "max": _int(raw.get("max"), -60, 60), "rain": _int(raw.get("rain"), 0, 100),
            "text": _text(raw.get("text"), 60), "sunrise": _clock(raw.get("sunrise")),
            "sunset": _clock(raw.get("sunset"))}


def _talk(home: Path, now: datetime) -> dict | None:
    """Счёт личных чатов за окно и тех, где последнее слово за собеседником дольше суток. Только числа."""
    path = home / "HQ" / "corp-crm" / "telegram" / "messages.db"
    if not path.is_file():
        return None
    utc = now.astimezone(timezone.utc)
    since = (utc - timedelta(days=TALK_WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    day_ago = (utc - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        db = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=2)
        try:
            active, waiting, oldest = db.execute(
                "WITH last AS (SELECT direction, date, row_number() OVER "
                "(PARTITION BY chat_id ORDER BY date DESC, msg_id DESC) AS rn FROM messages WHERE date >= ?) "
                "SELECT count(*), coalesce(sum(direction = 'in' AND date < ?), 0), "
                "min(CASE WHEN direction = 'in' AND date < ? THEN date END) FROM last WHERE rn = 1",
                (since, day_ago, day_ago)).fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return None
    oldest_days = None
    if isinstance(oldest, str) and _day(oldest[:10]):
        oldest_days = max(1, (utc.date() - date.fromisoformat(oldest[:10])).days)
    return {"active": int(active), "waiting": int(waiting), "window_days": TALK_WINDOW_DAYS,
            "oldest_days": oldest_days}


def _actions(home: Path, today: str) -> list:
    path = home / "hermes-jarvis" / "state" / "close-journal.jsonl"
    try:
        with path.open("rb") as fh:
            fh.seek(max(0, path.stat().st_size - JOURNAL_TAIL_BYTES))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        moment = _stamp(item.get("at")) if isinstance(item, dict) else None
        title = _text(item.get("title"), 140) if moment else ""
        if title and item.get("kind") in ACTION_KINDS and moment.date().isoformat() == today:
            rows.append({"time": moment.strftime("%H:%M"), "kind": ACTION_KINDS[item["kind"]], "title": title})
    return sorted(rows, key=lambda r: r["time"], reverse=True)[:MAX_ACTIONS]


def _sport_days(home: Path) -> list:
    raw = _read(home / ".agent-bridge" / "today-sport.json").get("days")
    return sorted({d for d in (_day(x) for x in (raw if isinstance(raw, list) else [])) if d})[-MAX_SPORT_DAYS:]


def _sport(home: Path, today: date) -> dict:
    days = _sport_days(home)
    monday = today - timedelta(days=today.weekday())
    week = sum(monday.isoformat() <= d <= today.isoformat() for d in days)
    return {"today": today.isoformat() in days, "week": week, "goal": SPORT_GOAL,
            "days": [d for d in days if d.startswith(today.isoformat()[:8])]}


def _percent(part: int, whole: int) -> int | None:
    return round(100 * min(part, whole) / whole) if whole > 0 else None


def overview(now: datetime | None = None, cards: Callable[[list[str]], dict] | None = None) -> dict:
    home, now = _home(), (now or datetime.now(PARIS)).astimezone(PARIS)
    today = now.date().isoformat()
    cache = _read(home / "hermes-jarvis" / "day-plan-live" / "state" / "summary-cache.json")
    seen = _stamp(cache.get("at"))
    main, talk, sport = _main(home, today, cards or card_states), _talk(home, now), _sport(home, now.date())
    levels = {
        "body": _percent(sport["week"], sport["goal"]),
        "tasks": _percent(main["done"], main["total"]) if main and main["known"] else None,
        "talk": _percent(talk["active"] - talk["waiting"], talk["active"]) if talk else None,
    }
    known = [value for value in levels.values() if value is not None]
    return {
        "state": "ready", "date": today,
        "weather": _weather(cache, today),
        # Среднее по одному уровню выдавало бы его за весь день, поэтому нужно хотя бы два.
        "levels": {**levels, "day": round(sum(known) / len(known)) if len(known) > 1 else None},
        "main": main, "week": _week(home, today), "talk": talk, "sport": sport,
        "jarvis": {"seen": seen.strftime("%H:%M") if seen and seen.date().isoformat() == today else None,
                   "actions": _actions(home, today)},
    }


def mark_sport(body: Any, now: datetime | None = None, cards: Callable[[list[str]], dict] | None = None) -> dict:
    """Отметка «тренировка была» / «не было» за день не позже сегодня. Пишет только today-sport.json."""
    if not isinstance(body, dict) or not isinstance(body.get("done"), bool):
        raise ValueError("day_and_done_required")
    now = (now or datetime.now(PARIS)).astimezone(PARIS)
    day = _day(body.get("day"))
    if not day or day > now.date().isoformat() or day < (now.date() - timedelta(days=62)).isoformat():
        raise ValueError("day_out_of_range")
    folder = _home() / ".agent-bridge"
    with _SPORT_LOCK:
        days = set(_sport_days(_home()))
        days.add(day) if body["done"] else days.discard(day)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".today-sport.", suffix=".tmp", dir=folder)  # сразу 0600, своё имя
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"days": sorted(days), "updated_at": now.isoformat(timespec="seconds")}, fh, indent=1)
            os.replace(tmp, folder / "today-sport.json")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return overview(now, cards)
