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

import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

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


# github.json is written every 2 hours, so a PR merged a minute ago would stay in «Застряло» or «В работе»
# until then (Mark 2026-12-07: «когда я смержил карточка не пропала»). On each read the server asks GitHub
# which of Mark's PRs are open now (one search, cached for a minute) and looks up the ones that closed.
LIVE_TTL = 60
LIVE_LOOKUPS = 15
GITHUB_API = "https://api.github.com"
TOKEN_FILE = Path.home() / ".agent-bridge" / "dashboard_github_token"
_live_lock = threading.Lock()
_live_open: dict[str, Any] = {"login": None, "at": 0.0, "open": None}
_live_closed: dict[str, dict] = {}  # "owner/repo#N" -> {"merged_at": ...}; a closed PR stays closed


def _github_token() -> str:
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "JARVIS_GITHUB_TOKEN"):
        token = os.environ.get(name, "").strip()
        if token:
            return token
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _github_get(path: str, params: dict[str, str] | None = None) -> Any:
    url = GITHUB_API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "command-center-work-board"}
    token = _github_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=8) as response:
        return json.load(response)


def live_pr_check(login: str, keys: list[str]) -> dict[str, dict] | None:
    """For the given "owner/repo#N" PRs that the snapshot still has open, return those that are no longer open,
    each with its "merged_at" (None when closed without merging). None when GitHub can't be asked."""
    if not login or not keys:
        return {}
    with _live_lock:
        try:
            if _live_open["login"] != login or time.monotonic() - _live_open["at"] > LIVE_TTL or _live_open["open"] is None:
                found: set[str] = set()
                for page in (1, 2, 3):
                    data = _github_get("/search/issues", {"q": f"author:{login} is:pr is:open", "per_page": "100", "page": str(page)})
                    items = data.get("items") or []
                    for item in items:
                        repo = str(item.get("repository_url") or "").split("/repos/")[-1]
                        found.add(f"{repo}#{item.get('number')}")
                    if len(items) < 100:
                        break
                _live_open.update(login=login, at=time.monotonic(), open=found)
            still_open = _live_open["open"]
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
            return None
        closed: dict[str, dict] = {}
        lookups = 0
        for key in keys:
            if key in still_open:
                continue
            if key not in _live_closed and lookups < LIVE_LOOKUPS:
                lookups += 1
                repo, _, number = key.rpartition("#")
                try:
                    pr = _github_get(f"/repos/{repo}/pulls/{int(number)}")
                except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
                    pr = None
                if isinstance(pr, dict) and pr.get("state") == "closed":
                    _live_closed[key] = {"merged_at": pr.get("merged_at"), "closed_at": pr.get("closed_at")}
            # Not in the open list even when the lookup failed: closed, merge state unknown.
            closed[key] = _live_closed.get(key, {"merged_at": None, "closed_at": None, "unknown": True})
        return closed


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


def _pr_key(pr: dict) -> str:
    return f"{pr.get('repo')}#{pr.get('number')}"


def _pr_cards(github: dict, now: datetime, pr_check: Callable[[str, list[str]], dict | None] | None = None) -> list[dict]:
    prs = [pr for pr in github.get("prs") or [] if isinstance(pr, dict) and pr.get("number")]
    closed_now: dict[str, dict] = {}
    if pr_check:
        open_keys = [_pr_key(pr) for pr in prs if not pr.get("merged_at") and pr.get("state") != "closed"]
        closed_now = pr_check(str(github.get("login") or ""), open_keys) or {}
    cards = []
    for pr in prs:
        late = closed_now.get(_pr_key(pr))
        if late is not None:
            if late.get("unknown"):
                continue  # closed since the snapshot; shows up in «Готово» after the next collection if merged
            pr = {**pr, "state": "closed", "merged_at": late.get("merged_at")}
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


def collect(live_dir: Path, daily_dir: Path, now: datetime | None = None, pr_check=None) -> dict:
    now = now or datetime.now(timezone.utc)
    live = live_sessions_projection(live_dir, now)
    github = _read_json(daily_dir / "github.json")
    cards = _session_cards(live) + _pr_cards(github, now, pr_check)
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


def projection(live_dir: Path, daily_dir: Path, *, owner: bool, now: datetime | None = None, pr_check=None) -> dict:
    data = collect(live_dir, daily_dir, now, pr_check if owner else None)
    if not owner:
        return {"state": "owner_required", "counts": {c["id"]: len(c["cards"]) for c in data["columns"]}}
    return {**data, "owner_view": True}
