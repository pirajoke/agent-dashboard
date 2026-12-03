"""«Где сейчас работа» for Техника → Mac mini (Макс 2026-12-03, HQ «видеть, где что исполняется», «го»).

``hq/scripts/mac-jobs/env_router.py`` in pirajoke/hq runs inside every mac-jobs pass on the Mac mini and, every
few minutes, writes ``~/.agent-bridge/env-routing.json``: open agent tasks grouped by environment (☁ cloud,
🖥 Mac mini, 💻 MacBook, none) and the mac-jobs queue. This module turns it into ``/api/env/routing``.
Task titles and links stay owner only; a public viewer sees counts.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# The router writes every ~3 minutes; 15 minutes without a write means the Mac mini (or mac-jobs) is silent.
STALE_AFTER_SECONDS = 15 * 60
ENVS = ("cloud", "macmini", "macbook", "none")
STATES = ("working", "queued", "blocked")
MAX_ITEMS = 12


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("repo"), str) or _int(raw.get("number")) is None:
        return None
    url = raw.get("url")
    return {
        "repo": raw["repo"],
        "number": raw["number"],
        "title": str(raw.get("title") or "")[:140],
        "url": url if isinstance(url, str) and url.startswith("https://github.com/") else None,
        "state": raw.get("state") if raw.get("state") in STATES else "queued",
        "queue": raw.get("queue") if isinstance(raw.get("queue"), str) else None,
        "needs_macmini": raw.get("needs_macmini") is True,
        "fallback": raw.get("fallback") is True,
    }


def env_routing_projection(path: Path, *, owner: bool, now: datetime | None = None) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"ok": True, "state": "not_installed"}
    except (OSError, json.JSONDecodeError):
        return {"ok": False, "state": "unreadable"}
    if not isinstance(data, dict):
        return {"ok": False, "state": "unreadable"}
    generated = _parse_time(data.get("at"))
    if generated is None:
        return {"ok": False, "state": "unreadable"}
    now = now or datetime.now(timezone.utc)
    age = int((now - generated).total_seconds())
    raw_groups = data.get("groups") if isinstance(data.get("groups"), dict) else {}
    groups: dict[str, Any] = {}
    for env in ENVS:
        items = [x for x in (_item(r) for r in raw_groups.get(env) or []) if x] if isinstance(raw_groups.get(env), list) else []
        entry: dict[str, Any] = {
            "total": len(items),
            "working": sum(1 for x in items if x["state"] == "working"),
            "blocked": sum(1 for x in items if x["state"] == "blocked"),
        }
        if owner:
            entry["items"] = items[:MAX_ITEMS]
        groups[env] = entry
    envs = {}
    raw_envs = data.get("envs") if isinstance(data.get("envs"), dict) else {}
    for env, meta in raw_envs.items():
        if env in ENVS and isinstance(meta, dict):
            envs[env] = {"icon": str(meta.get("icon") or "")[:4], "name": str(meta.get("name") or env)[:30],
                         "label": str(meta.get("label") or "")[:30]}
    mm = data.get("macmini") if isinstance(data.get("macmini"), dict) else {}
    seen = _parse_time(mm.get("seen_at"))
    limit = _int(data.get("offline_after_minutes")) or 10
    # The Mac mini's own pulse decides «на связи», not the age of the task list.
    seen_age = int((now - seen).total_seconds()) if seen else None
    macmini = {
        "seen_at": mm.get("seen_at") if seen else None,
        "seen_age_seconds": seen_age,
        "online": None if seen_age is None else seen_age <= limit * 60,
        "slots": _int(mm.get("slots")),
        "queued": _int(mm.get("queued")),
        "paused": bool(mm.get("paused")),
    }
    return {
        "ok": True,
        "state": "stale" if age > STALE_AFTER_SECONDS else "fresh",
        "generated_at": data.get("at"),
        "age_seconds": age,
        "offline_after_minutes": _int(data.get("offline_after_minutes")),
        "owner": owner,
        "envs": envs,
        "groups": groups,
        "macmini": macmini,
    }
