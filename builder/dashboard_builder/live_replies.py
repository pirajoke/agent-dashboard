"""Max answers a waiting agent from Command Center (Max 2026-12-28, «сделай, чтобы я мог сразу давать ок»).

A session on the Mac mini that finished its turn with a question gets the answer as its next prompt:
the page sends ``POST /api/live-sessions/reply``, the server checks the owner and that the session is
still there, writes a request to ``~/.agent-bridge/live-replies/<id>.json`` and starts
``live_session_reply.py`` for it, which hands the text to the session's own CLI
(``claude --bg --resume`` or ``codex exec resume``). The page reads the outcome back with the sessions.

Only the sessions of the machine the server runs on can be answered: the other Macs have no runner.
One answer per session at a time.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import shlex
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TEXT_LIMIT = 2000
# A finished turn takes a prompt; a running one or an open permission prompt does not.
REPLYABLE_STATES = {"waiting", "done"}
OPEN_STATES = {"sending", "sent"}
# How long the page keeps a session shown as «берёт в работу» after the answer went, without a new step.
PICKUP_WINDOW = timedelta(minutes=15)
# An answer older than this is no news any more.
SHOW_FOR = timedelta(hours=12)
# A runner that wrote nothing for this long is taken as lost.
SENDING_LIMIT = timedelta(minutes=5)
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{5,127}$")
REQUEST_ID_RE = re.compile(r"^r[0-9]{14}-[0-9a-f]{8}$")
CD_RE = re.compile(r"^cd (.+?) && (?:claude|codex) ")
MACHINE_STALE = timedelta(minutes=10)


class ReplyRefused(Exception):
    """Why an answer can't go; ``code`` is for the page, the text for the log."""

    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.status = status


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def iso_z(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def session_key(machine: str, tool: str, session_id: str) -> str:
    return f"{machine}:{tool}:{session_id}"


def clean_text(value: object) -> str:
    """The answer as the agent will read it, or ReplyRefused."""
    if not isinstance(value, str):
        raise ReplyRefused("text_required", 400)
    text = value.replace("\r\n", "\n").strip()
    if not text:
        raise ReplyRefused("text_required", 400)
    if len(text) > TEXT_LIMIT:
        raise ReplyRefused("text_too_long", 400)
    # Claude Code does not send a prompt that starts with «/» or «!» to a session: that is a command.
    if text[0] in "/!":
        raise ReplyRefused("text_is_command", 400)
    return text


def cwd_of(raw: dict[str, Any]) -> str | None:
    """The folder a session runs in: the collector's ``cwd``, or the one in its resume command."""
    cwd = raw.get("cwd")
    if isinstance(cwd, str) and cwd.startswith("/"):
        return cwd
    match = CD_RE.match(str(raw.get("resume") or ""))
    if not match:
        return None
    try:
        parts = shlex.split(match.group(1))
    except ValueError:
        return None
    return parts[0] if len(parts) == 1 and parts[0].startswith("/") else None


def find_session(sessions_dir: Path, machine: str, tool: str, session_id: str,
                 now: datetime | None = None) -> dict[str, Any]:
    """The session as this machine's collector last saw it, or ReplyRefused."""
    now = now or datetime.now(timezone.utc)
    if tool not in {"claude", "codex"} or not SESSION_ID_RE.match(session_id or ""):
        raise ReplyRefused("bad_session", 400)
    try:
        record = json.loads((sessions_dir / f"{machine}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ReplyRefused("machine_unavailable", 503) from None
    collected = _parse(record.get("collected_at")) if isinstance(record, dict) else None
    if collected is None or now - collected > MACHINE_STALE:
        raise ReplyRefused("machine_unavailable", 503)
    for raw in record.get("sessions") or []:
        if isinstance(raw, dict) and raw.get("tool") == tool and raw.get("id") == session_id:
            if raw.get("state") not in REPLYABLE_STATES:
                raise ReplyRefused("session_busy" if raw.get("state") == "working" else "session_not_waiting")
            cwd = cwd_of(raw)
            if not cwd:
                raise ReplyRefused("session_folder_unknown")
            return {**raw, "cwd": cwd}
    raise ReplyRefused("session_gone", 404)


def _write(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(temp, 0o600)
    temp.replace(path)


def load(replies_dir: Path, request_id: str) -> dict[str, Any] | None:
    if not REQUEST_ID_RE.match(request_id or ""):
        return None
    try:
        record = json.loads((replies_dir / f"{request_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def all_records(replies_dir: Path) -> list[dict[str, Any]]:
    records = []
    for path in sorted(replies_dir.glob("r*.json")) if replies_dir.is_dir() else []:
        record = load(replies_dir, path.stem)
        if record:
            records.append(record)
    return records


def is_open(record: dict[str, Any], now: datetime) -> bool:
    if record.get("state") == "sending":
        changed = _parse(record.get("updated_at")) or _parse(record.get("at"))
        return changed is not None and now - changed < SENDING_LIMIT
    if record.get("state") == "sent" and record.get("tool") == "codex":
        # `codex exec` holds the session until its turn ends; the runner then writes done or failed.
        changed = _parse(record.get("updated_at"))
        return changed is not None and now - changed < timedelta(hours=2)
    return False


def create(replies_dir: Path, machine: str, session: dict[str, Any], text: str,
           now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    key = session_key(machine, session["tool"], session["id"])
    replies_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    # One lock around the check and the write: two tabs pressing «Ок» together get one runner (Codex P1, #431).
    with open(replies_dir / ".create.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return _create_locked(replies_dir, key, machine, session, text, now)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _create_locked(replies_dir: Path, key: str, machine: str, session: dict[str, Any], text: str,
                   now: datetime) -> dict[str, Any]:
    if any(r.get("key") == key and is_open(r, now) for r in all_records(replies_dir)):
        raise ReplyRefused("reply_in_progress")
    request_id = f"r{now.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4)}"
    record = {
        "id": request_id, "key": key, "machine": machine, "tool": session["tool"], "session_id": session["id"],
        "cwd": session["cwd"], "text": text, "state": "sending", "at": iso_z(now), "updated_at": iso_z(now),
        "session_last_at": session.get("last_at"), "detail": None, "copy_id": None,
    }
    _write(replies_dir / f"{request_id}.json", record)
    return record


def update(replies_dir: Path, request_id: str, now: datetime | None = None, **fields: Any) -> dict[str, Any] | None:
    record = load(replies_dir, request_id)
    if record is None:
        return None
    record.update(fields, updated_at=iso_z(now or datetime.now(timezone.utc)))
    _write(replies_dir / f"{request_id}.json", record)
    return record


def latest_by_key(replies_dir: Path, now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """The newest answer per session of the last hours, as the page may show it."""
    now = now or datetime.now(timezone.utc)
    latest: dict[str, dict[str, Any]] = {}
    for record in all_records(replies_dir):
        at = _parse(record.get("at"))
        if at is None or now - at > SHOW_FOR or not isinstance(record.get("key"), str):
            continue
        if record["key"] not in latest or latest[record["key"]]["at"] < record["at"]:
            latest[record["key"]] = record
    return {key: public(record, now) for key, record in latest.items()}


def public(record: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    state = record.get("state")
    if state == "sending" and not is_open(record, now):
        state, detail = "failed", "lost"
    else:
        detail = record.get("detail")
    text = str(record.get("text") or "")
    return {"state": state, "at": record.get("at"), "text": text if len(text) <= 160 else text[:159] + "…",
            "detail": detail, "copy": bool(record.get("copy_id"))}


def apply_answers(sessions: list[dict[str, Any]], answers: dict[str, dict[str, Any]], local_label: str,
                  now: datetime | None = None) -> None:
    """Puts each session's answer on it and says whether the page may answer it.

    A session that got the answer and has not stepped since is shown as working for a short while: the
    agent is picking it up. After that, or when sending failed, it shows its own state again.
    """
    now = now or datetime.now(timezone.utc)
    for session in sessions:
        session["can_reply"] = session.get("machine") == local_label and session.get("state") in REPLYABLE_STATES
        answer = answers.get(session.pop("_key", None) or "")
        if not answer:
            continue
        at, last = _parse(answer.get("at")), _parse(session.get("last_at"))
        fresh = at is not None and (last is None or at >= last)
        if not fresh and answer["state"] != "sending":
            continue  # the agent has stepped since: that answer belongs to an earlier turn (Codex P2, #431)
        session["answer"] = answer
        if answer["state"] in OPEN_STATES and fresh and now - at < PICKUP_WINDOW and session["state"] in REPLYABLE_STATES:
            session["state"], session["need"], session["quiet"], session["can_reply"] = "working", None, False, False
