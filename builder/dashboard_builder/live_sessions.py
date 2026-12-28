"""Sessions open right now on Mark's Macs, for «Сессии» in Агенты (Mark 2026-10-25).

Each Mac writes ``~/.agent-bridge/live-sessions/<machine>.json`` every minute
(``live_sessions_collector.py``); the Mac mini serves them together to the owner only.
A Mac whose file is older than ``MACHINE_STALE`` is shown as out of touch and its sessions are left out:
they may long be closed.

Mark 2026-10-26: «Ждут тебя» holds only sessions that really need him, and the card says what for.
A finished turn needs him when its last reply ends with a question or asks for a decision or a
permission (``need``); one that just reports the result is ``done``. An offer such as «Если хочешь,
могу…» is not a need.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .live_replies import apply_answers, latest_by_key

MACHINE_STALE = timedelta(minutes=10)
# A session with no step for this long folds under «Затихли».
QUIET_AFTER = timedelta(hours=2)
MACHINE_LABELS = {"mac-mini": "Mac mini", "macbook-pro": "MacBook Pro", "macbook-air": "MacBook Air"}
STATES = ("approve", "waiting", "working", "done", "stopped")
NEED_LIMIT = 220
# Words of a reply that ask Mark for something, besides a question mark.
# Stems alone («разреш», «подтверд») would also catch reports such as «запускает разрешённые шаги».
ASK_WORDS = ("подтверди", "подтвердишь", "твоё подтверждение", "твое подтверждение", "нужно подтверждение",
             "разреши", "разрешишь", "твоё разрешение", "твое разрешение", "нужно разрешение",
             "нужно твоё", "нужно твое", "нужен твой", "нужна твоя", "нужно от тебя", "выбери", "решай",
             "ответь", "дай знать", "please approve", "your approval", "your permission", "please confirm",
             "let me know", "please choose", "need your", "waiting for you", "waiting for your")
# «Тебе надо только подтвердить…», «нужно, чтобы ты подтвердил…»: the same request in other forms.
ASK_FORMS = (r"(?:нужно|надо|осталось|прошу|можешь)(?:\s+(?:только|лишь|тебе|тебя|вас))?\s+(?:подтвердить|разрешить(?!\s+конфликт)|выбрать)",
             r"чтобы\s+(?:ты|вы)\s+(?:подтвердил|разрешил|выбрал)[аи]?")
# Whole words only: «Проверка подтвердила…» reports, «подтверди» asks. An underscore is Markdown, not a letter.
ASK_RE = re.compile(r"(?<![^\W_])(?:" + "|".join((*map(re.escape, ASK_WORDS), *ASK_FORMS)) + r")(?:те)?(?![^\W_])")
# The start of an optional offer, which does not need an answer.
OFFER_STARTS = ("если ", "если,", "хочешь,", "могу ", "могу,", "if you", "want me to", "would you like",
                "shall i", "should you", "when you")
MAX_SPANS = 60
LINK_RE = re.compile(r"^(?:https://claude\.ai/code/session_[A-Za-z0-9_-]+|codex://threads/[A-Za-z0-9_.-]+)$")
FIELDS = ("id", "tool", "app", "title", "project", "branch", "started_at", "last_at", "reply", "resume")
SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+")
# The campus room a session stands in (Max 2026-12-13): the first rule that matches its title, then its
# project. A session that says nothing about itself stands in «Разработка».
DEPARTMENT_RULES = tuple((department, re.compile(pattern, re.IGNORECASE)) for department, pattern in (
    ("development", r"offrys|job.?radar"),
    ("design", r"\bmedia\b|\bмедиа(?![нтц])|публикац|постинг|\bпост(?:ы|ов)?\b|instagram|linkedin|\bnews|новост|singularity|euphoria"
               r"|design|дизайн|figma|макет|лендинг|landing|maxim-site|pixel"),
    ("finance", r"financ|финанс|деньг|бюджет|налог|accountable|urssaf|бухгалт"),
    ("hq", r"\bhq\b|штаб|main.?manager|координа"),
    ("infrastructure", r"jarvis|hermes|infra|инфра|dashboard|дашборд|command.?cent|командн\w+ центр|mac.?mini|macbook"
                       r"|\bмак\b|нагрузк|резервн|backup|corp-it|\bscripts\b|launchd|docker"),
    ("sales", r"\bcrm\b|sales|продаж|клиент|studio|студи"),
    ("internal", r"obsidian|vault|docxx|документ|health|здоров|family|семь|генеалог|research|исследован|learning"
                 r"|обучен|dictionary|lexi|skill|скилл"),
))
DEFAULT_DEPARTMENT = "development"


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def spans_of(value: object) -> list[list[str]]:
    """The stretches of today a session worked in, as the page may draw them."""
    spans = []
    for pair in value if isinstance(value, list) else []:
        start, end = (_parse(pair[0]), _parse(pair[1])) if isinstance(pair, list) and len(pair) == 2 else (None, None)
        if start and end and start <= end:
            spans.append([pair[0], pair[1]])
    return spans[-MAX_SPANS:]


def ask_of(text: object) -> str | None:
    """The sentence near the end of a reply that asks Mark for something, or None."""
    if not isinstance(text, str) or not text.strip():
        return None
    sentences = [part.strip() for part in SENTENCE_RE.split(" ".join(text.split())) if part.strip()]
    for sentence in reversed(sentences[-3:]):
        lowered = sentence.lower().lstrip("«\"'*-— ")
        if lowered.startswith(OFFER_STARTS):
            continue
        if sentence.rstrip("»\"'*) ").endswith("?") or ASK_RE.search(lowered):
            return sentence if len(sentence) <= NEED_LIMIT else sentence[: NEED_LIMIT - 1].rstrip() + "…"
    return None


def machine_label(machine: str) -> str:
    return MACHINE_LABELS.get(machine, machine.replace("-", " ").title())


def department_of(title: object, project: object) -> str:
    """The campus room for a session: what Mark called it says more than the folder it was opened in."""
    for text in (title, project):
        if not isinstance(text, str):
            continue
        for department, pattern in DEPARTMENT_RULES:
            if pattern.search(text):
                return department
    return DEFAULT_DEPARTMENT


def projection(directory: Path, now: datetime | None = None, replies_dir: Path | None = None,
               local_machine: str | None = None) -> dict[str, Any]:
    """``replies_dir`` and ``local_machine`` add Max's answers and which sessions he can answer here."""
    now = now or datetime.now(timezone.utc)
    sessions: list[dict[str, Any]] = []
    machines: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        if path.name.startswith("."):
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = None
        if not isinstance(record, dict) or not isinstance(record.get("sessions"), list):
            # A Mac whose file cannot be read is a Mac nobody has heard from, not an idle one.
            machines.append({"machine": path.stem, "label": machine_label(path.stem), "fresh": False, "collected_at": None})
            continue
        machine = str(record.get("machine") or path.stem)
        collected = _parse(record.get("collected_at"))
        fresh = collected is not None and now - collected <= MACHINE_STALE
        machines.append({"machine": machine, "label": machine_label(machine), "fresh": fresh,
                         "collected_at": record.get("collected_at")})
        if not fresh:
            continue
        for raw in record["sessions"]:
            if not isinstance(raw, dict) or raw.get("state") not in STATES or raw.get("tool") not in {"claude", "codex"}:
                continue
            last = _parse(raw.get("last_at"))
            if last is None:
                continue
            session = {key: raw.get(key) for key in FIELDS}
            session["machine"] = machine_label(machine)
            session["spans"] = spans_of(raw.get("spans"))
            session["department"] = department_of(session["title"], session["project"])
            state, need = raw["state"], None
            if state == "approve":
                need = raw.get("approval") if isinstance(raw.get("approval"), str) else None
            elif state == "waiting":
                need = ask_of(raw.get("ask")) or ask_of(raw.get("reply"))
                state = "waiting" if need else "done"
            session["state"], session["need"] = state, need
            session["quiet"] = state in {"done", "stopped"} or (state == "waiting" and now - last >= QUIET_AFTER)
            link = raw.get("link")
            session["link"] = link if isinstance(link, str) and LINK_RE.match(link) else None
            session["_key"] = f"{machine}:{raw.get('tool')}:{raw.get('id')}"
            sessions.append(session)
    if replies_dir is not None and local_machine:
        apply_answers(sessions, latest_by_key(replies_dir, now), machine_label(local_machine), now)
    for session in sessions:
        session.pop("_key", None)
    order = {state: index for index, state in enumerate(STATES)}
    sessions.sort(key=lambda s: s["last_at"] or "", reverse=True)
    sessions.sort(key=lambda s: (s["quiet"], order[s["state"]]))
    return {"state": "ready", "sessions": sessions, "machines": machines}
