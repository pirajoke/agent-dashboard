"""«Решения» as a kanban of everything that happens (Mark 2026-12-07: «тут канбан доску сделай из того, что
происходит, вся история»).

Read-only projection of two sources that are already collected on the Mac mini, nothing new is stored:
- the open Claude Code and Codex sessions (``live_sessions.projection``, every minute);
- Mark's pull requests of the last weeks (``daily-work/github.json``, written by the Daily Work collector).

Columns: «Ждёт тебя» (a session asks something or waits for a permission), «В работе» (a working session,
an open PR), «Застряло» (a stopped session, an open PR without a step for days) and «Готово» (merged PRs and
finished sessions, newest first, the whole history the snapshot holds). Owner only: the public page gets counts.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .live_sessions import projection as live_sessions_projection

COLUMNS = (
    ("wait", "Ждёт тебя"),
    ("work", "В работе"),
    ("stuck", "Застряло"),
    ("done", "Готово"),
)
# An open PR with no update for this long has stalled.
PR_STUCK_AFTER = timedelta(days=3)
DONE_LIMIT = 400
TITLE_LIMIT = 160


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _iso(moment: datetime | None) -> str | None:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def _text(value: Any, limit: int = TITLE_LIMIT) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _project(repo: Any) -> str:
    return str(repo or "").split("/")[-1]


def _session_cards(live: dict) -> list[dict]:
    cards = []
    for session in live.get("sessions") or []:
        state = session.get("state")
        if state in {"approve", "waiting"} and not session.get("quiet"):
            column = "wait"
        elif state == "working":
            column = "work"
        elif state == "stopped":
            column = "stuck"
        else:
            column = "done"
        tag = {"approve": "Ждёт разрешения", "waiting": "Спрашивает", "working": "Работает",
               "stopped": "Остановилась", "done": "Готово"}.get(state, "")
        if session.get("quiet") and state == "waiting":
            column, tag = "done", "Затихла"
        cards.append({
            "column": column,
            "kind": "session",
            "title": _text(session.get("title") or "Сессия"),
            "project": _text(session.get("project"), 60),
            "tag": tag,
            "need": _text(session.get("need"), 280) or None,
            "where": _text(" · ".join(part for part in (session.get("app"), session.get("machine")) if part), 80),
            "at": session.get("last_at"),
            "url": session.get("link"),
        })
    return cards


def _pr_cards(github: dict, now: datetime) -> list[dict]:
    cards = []
    for pr in github.get("prs") or []:
        if not isinstance(pr, dict) or not pr.get("number"):
            continue
        merged = _parse(pr.get("merged_at"))
        updated = _parse(pr.get("updated_at")) or _parse(pr.get("created_at"))
        if merged:
            column, tag, at = "done", "Слит", merged
        elif pr.get("state") == "closed":
            continue  # closed without merging: not work that happened
        elif updated and now - updated >= PR_STUCK_AFTER:
            column, tag, at = "stuck", "PR без движения", updated
        else:
            column, tag, at = "work", "Черновик PR" if pr.get("draft") else "PR на проверке", updated
        url = pr.get("url")
        cards.append({
            "column": column,
            "kind": "pr",
            "title": _text(pr.get("title") or f"PR #{pr.get('number')}"),
            "project": _text(_project(pr.get("repo")), 60),
            "tag": f"{tag} #{pr.get('number')}",
            "need": None,
            "where": "GitHub",
            "at": _iso(at),
            "url": url if isinstance(url, str) and url.startswith("https://github.com/") else None,
        })
    return cards


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def collect(live_dir: Path, daily_dir: Path, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    live = live_sessions_projection(live_dir, now)
    github = _read_json(daily_dir / "github.json")
    cards = _session_cards(live) + _pr_cards(github, now)
    cards.sort(key=lambda card: card.get("at") or "", reverse=True)
    columns = []
    for key, title in COLUMNS:
        items = [card for card in cards if card["column"] == key]
        if key == "done":
            items = items[:DONE_LIMIT]
        columns.append({"id": key, "title": title, "cards": items})
    sources = {
        "sessions": {"ok": any(m.get("fresh") for m in live.get("machines") or []),
                     "machines": [{"label": m.get("label"), "fresh": m.get("fresh")} for m in live.get("machines") or []]},
        "github": {"ok": bool(github.get("ok")), "collected_at": github.get("collected_at"), "since": github.get("since")},
    }
    return {"state": "ready", "columns": columns, "sources": sources, "read_at": _iso(now)}


def projection(live_dir: Path, daily_dir: Path, *, owner: bool, now: datetime | None = None) -> dict:
    data = collect(live_dir, daily_dir, now)
    if not owner:
        return {"state": "owner_required", "counts": {c["id"]: len(c["cards"]) for c in data["columns"]}}
    return {**data, "owner_view": True}
