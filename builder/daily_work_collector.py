#!/usr/bin/env python3
"""Collect daily Claude Code / Codex work and GitHub outcomes for the Work section.

Tokenless: reads local session logs and the GitHub REST API, never calls a
model. Each run rewrites the per-day files for the last few days, so the
numbers for "today" fill in through the day and "yesterday" settles.

Session files: ``<out>/sessions/<machine>/<YYYY-MM-DD>.json`` (one per local
calendar day of this machine). GitHub snapshot: ``<out>/github.json``. The
Mac mini runs with ``--github``; other Macs run with ``--push-to <host>`` so
their session files land next to the Mac mini's ones.

Prompt text is reduced to a short, redacted topic line, plus a few short
redacted excerpts per day (what Mark asked, the agent's last reply) that only
``daily_work_summarizer.py`` on the Mac mini reads to write the plain-language
day summary. The API never serves those excerpts.

ChatGPT on the web and the phone keeps no local logs. Its data export (Settings
→ Data controls → Export data), the zip as mailed or unpacked, is read once per
new export into ``<out>/sessions/chatgpt/<YYYY-MM-DD>.json``. It is looked for in
~/ChatGPT-export and ~/Downloads; macOS may keep a launchd job out of Downloads,
so ~/ChatGPT-export is the dependable place.
"""
from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

# 3: asks, replies and folders from the newer Codex rollouts; 4: ChatGPT app projects are named
# «ChatGPT · <project>»; 5: scheduled Codex automation turns count only for their own length.
# Older days are collected again.
SCHEMA = 5
HOME = Path.home()
DEFAULT_OUT = HOME / ".agent-bridge" / "daily-work"
CLAUDE_DIRS = [HOME / ".claude" / "projects", HOME / ".config" / "claude" / "projects"]
CODEX_DIRS = [HOME / ".codex" / "sessions", HOME / ".codex" / "archived_sessions"]
GITHUB_TOKEN_FILE = HOME / ".agent-bridge" / "dashboard_github_token"
# daily_work_summarizer.py runs Claude in <out>/summarizer; those sessions are not Mark's work.
SUMMARIZER_DIRNAME = "summarizer"
GITHUB_API = "https://api.github.com"
GITHUB_ATTEMPTS = 3
GITHUB_RETRY_SECONDS = 3
# No new page is asked for once a run has spent this long on GitHub.
GITHUB_BUDGET_SECONDS = 5 * 60
# Two events of one session closer than this count as continuous work.
IDLE_GAP_SECONDS = 30 * 60
# A lone event (one prompt, one reply) still costs about a minute.
EVENT_SECONDS = 60
# Codex turns started by a schedule, not by a person (e.g. the «main-manager» heartbeat every
# 15 minutes). Bridging their 15-minute gaps made one idle thread look like 24 h of work a day
# (Mark 2026-11-02: «160 часов в командный центр»), so such a turn counts only from its start to
# its end, and a turn that did nothing (failed on a usage limit) counts zero.
AUTOMATION_TRIGGER_PREFIX = "automation"
# Bookkeeping Codex writes between turns (settings re-applied before each scheduled turn, late item
# receipts after one). Outside a turn they are not activity.
CODEX_BETWEEN_TURN_EVENTS = {"thread_settings_applied", "item_completed"}
TOPIC_LIMIT = 110
# Inputs for the plain-language summary: a few asks and the last reply per day.
ASK_LIMIT = 280
ASKS_PER_DAY = 8
OUTCOME_LIMIT = 700
PR_BODY_LIMIT = 900
# Day files older than SCHEMA are rewritten once inside this window, so the
# summarizer gets asks and replies for the last two weeks.
UPGRADE_DAYS = 14
# Also ssh host aliases such as git@github.com-agent-dashboard:owner/repo.git (one deploy key per repo).
REMOTE_RE = re.compile(r"github\.com(?:-[A-Za-z0-9_.-]+)?[:/]+([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
SECRET_PATTERNS = [
    re.compile(r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{20,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b"),  # Telegram bot token
    re.compile(r"(?i)\b(api[_ -]?key|token|secret|password|passwd|пароль|секрет)\s*[:=]\s*\S{6,}"),
    re.compile(r"[A-Za-z0-9+/_-]{40,}"),
]
# Commands that change infrastructure, matched at the start of each shell
# segment so that reading a script (cat deploy.sh) or a heredoc body does not
# count. Read-only calls (launchctl list, docker ps, curl) stay out.
INFRA_SEGMENT_RE = re.compile(
    r"(?:launchctl\s+(?:bootstrap|bootout|load|unload|kickstart|enable|disable|start|stop|remove)\b"
    r"|docker(?:-compose|\s+compose)?\s+(?:\S+\s+)*?(?:run|rm|rmi|stop|start|restart|up|down|build|pull|create|kill|update)\b"
    r"|brew\s+(?:services\s+(?:start|stop|restart|run)|install|uninstall|upgrade|reinstall)\b"
    r"|systemctl\s+(?:--user\s+)?(?:start|stop|restart|reload|enable|disable|daemon-reload)\b"
    r"|plutil\s+-(?:replace|insert|remove|convert)\b"
    r"|crontab\s+(?!-l\b)\S+"
    r"|(?:mv|cp|rm|ln)\s.*(?:\.plist|LaunchAgents|LaunchDaemons|\.service\b|compose\.ya?ml|\.env\b)"
    r"|(?:bash\s+|sh\s+|zsh\s+)?[\w./~$-]*(?:deploy|install|bootstrap|provision|migrate|run)[\w-]*\.sh\b"
    r"|(?:kill|pkill|killall)\s"
    r"|git\s+(?:-C\s+\S+\s+)?(?:pull|reset\s+--hard)\b"
    r"|gh\s+pr\s+merge\b"
    r"|cloudflared\s+(?:tunnel\s+(?:create|delete|route|run)|service)\b"
    r"|tailscale\s+(?:up|down|serve|funnel|set)\b"
    r"|sed\s+-i\b.*(?:\.plist|\.env|\.ya?ml|\.conf|\.toml|\.json)"
    r"|(?:scp|rsync)\s"
    r"|(?:pip3?|python3?\s+-m\s+pip)\s+install\b|npm\s+(?:install|i)\s+-g\b"
    r"|(?:chmod|chown)\s)",
)
SEGMENT_PREFIX_RE = re.compile(r"^(?:\s|\(|sudo\s+|nohup\s+|time\s+|exec\s+|[A-Z_][A-Z0-9_]*=\S*\s+)+")
HEREDOC_RE = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?\n\s*\1\b", re.DOTALL)
# OpenSSH options that take a value; every other option letter is a plain switch.
SSH_VALUE_OPTIONS = frozenset("BbcDEeFIiJLlmOoPpQRSWw")
SSH_HOST_RE = re.compile(r"[A-Za-z0-9_.@-]+")
COMMAND_LIMIT = 220
PULL_HEAD_PAGES = 20
INFRA_ACTIONS_PER_DAY = 300
TOPIC_SKIP_PREFIXES = (
    "<", "caveat:", "[request interrupted", "this session is being continued",
    "# agents.md", "# claude.md",
)


# ── small helpers ────────────────────────────────────────────────────────────

def parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _parse_z(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def iso_z(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def local_day(moment: datetime) -> str:
    return moment.astimezone().date().isoformat()


def redact_topic(text: object, limit: int = TOPIC_LIMIT) -> str | None:
    if not isinstance(text, str):
        return None
    line = " ".join(text.split())
    if not line or line.lower().startswith(TOPIC_SKIP_PREFIXES):
        return None
    for pattern in SECRET_PATTERNS:
        line = pattern.sub("[скрыто]", line)
    if len(line) > limit:
        line = line[: limit - 1].rstrip() + "…"
    return line


def redact_command(command: str) -> str:
    line = " ".join(command.split())
    for pattern in SECRET_PATTERNS:
        line = pattern.sub("[скрыто]", line)
    if len(line) > COMMAND_LIMIT:
        line = line[: COMMAND_LIMIT - 1].rstrip() + "…"
    return line


def _split_segments(command: str) -> list[str]:
    """Split on && || ; | and newlines outside quotes."""
    segments, current, quote, i = [], [], None, 0
    while i < len(command):
        char = command[i]
        if quote:
            if char == quote:
                quote = None
            elif char == "\\" and quote == '"' and i + 1 < len(command):
                current.append(char)
                i += 1
                char = command[i]
        elif char in "'\"":
            quote = char
        elif char in ";|\n&":
            if char == "&" and command[i + 1:i + 2] != "&":
                current.append(char)
                i += 1
                continue
            segments.append("".join(current))
            current = []
            if command[i + 1:i + 2] == char:
                i += 1
            i += 1
            continue
        current.append(char)
        i += 1
    segments.append("".join(current))
    return segments


def _ssh_target(segment: str) -> tuple[str, str] | None:
    """Split `ssh [options] destination [command]` into (destination, remote command)."""
    words = list(re.finditer(r"\S+", segment))
    if not words or words[0].group() != "ssh":
        return None
    index = 1
    while index < len(words):
        word = words[index].group()
        if word == "--":
            index += 1
            break
        if not word.startswith("-") or word == "-":
            break
        takes_value = False
        for position, letter in enumerate(word[1:], start=1):
            if letter in SSH_VALUE_OPTIONS:
                # `-p22` carries its value; `-p 22` takes the next word.
                takes_value = position == len(word) - 1
                break
        index += 2 if takes_value else 1
    if index >= len(words) or not SSH_HOST_RE.fullmatch(words[index].group()):
        return None
    return words[index].group(), segment[words[index].end():]


def _changing_segments(command: str) -> tuple[bool, str | None]:
    """Return (changes infra, ssh host) for a shell command line."""
    command = HEREDOC_RE.sub(" ", command)
    host = None
    for segment in _split_segments(command):
        segment = SEGMENT_PREFIX_RE.sub("", segment).strip()
        ssh = _ssh_target(segment)
        if ssh:
            target, remote = ssh
            remote = remote.strip().strip("'\"")
            if remote:
                changes, _ = _changing_segments(remote)
                if changes:
                    return True, target.split("@")[-1]
            continue
        if INFRA_SEGMENT_RE.match(segment):
            return True, host
    return False, None


def infra_action(command: object, moment: datetime) -> dict[str, Any] | None:
    """Reduce an agent shell command to an infra-log entry, or None if it changes nothing."""
    if not isinstance(command, str):
        return None
    changes, host = _changing_segments(command)
    if not changes:
        return None
    return {"at": iso_z(moment), "command": redact_command(command), "host": host}


def repo_from_remote(url: object) -> str | None:
    if not isinstance(url, str):
        return None
    match = REMOTE_RE.search(url.strip())
    if not match:
        return None
    return f"{match.group(1)}/{match.group(2)}"


_REMOTE_CACHE: dict[str, str | None] = {}


# Where local clones live; a deleted worktree like /tmp/agent-dashboard-fix-v1 maps to the
# clone whose folder name starts its name.
CLONE_PARENTS = [HOME, HOME / "Projects", HOME / "Documents" / "GitHub"]


def normalize_cwd(cwd: object) -> str | None:
    """Codex now writes the working folder as a file:// URI."""
    if not isinstance(cwd, str) or not cwd:
        return None
    if cwd.startswith("file://"):
        cwd = urllib.parse.unquote(urllib.parse.urlparse(cwd).path)
    return cwd.rstrip("/") or "/"


def _git_remote(cwd: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", cwd, "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return repo_from_remote(result.stdout) if result.returncode == 0 else None


def _clone_for_name(name: str) -> Path | None:
    best: Path | None = None
    for parent in CLONE_PARENTS:
        try:
            children = list(parent.iterdir())
        except OSError:
            continue
        for child in children:
            if (name == child.name or name.startswith(child.name + "-")) and (child / ".git").exists():
                if best is None or len(child.name) > len(best.name):
                    best = child
    return best


def repo_for_cwd(cwd: str | None) -> str | None:
    if not cwd:
        return None
    if cwd not in _REMOTE_CACHE:
        repo = None
        if Path(cwd).is_dir():
            repo = _git_remote(cwd)
        elif not Path(cwd).exists() and Path(cwd).name:
            # Only a folder that is gone (a deleted worktree); an existing folder outside git stays unmatched.
            clone = _clone_for_name(Path(cwd).name)
            repo = _git_remote(str(clone)) if clone else None
        _REMOTE_CACHE[cwd] = repo
    return _REMOTE_CACHE[cwd]


# The ChatGPT app works in ~/Documents/ChatGPT/<project>; a chat outside a project gets a folder
# named by its id or «new-chat», which says nothing, so those are grouped together.
CHATGPT_PROJECT = "ChatGPT · {}"
CHATGPT_NO_PROJECT = "ChatGPT · без проекта"
_CHAT_ID_RE = re.compile(r"^(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|new[-_ ]?chat(?:[-_ ]?\d+)?)$", re.IGNORECASE)


def _chatgpt_project(cwd: str) -> str | None:
    parts = Path(cwd).parts
    for index in range(1, len(parts)):
        if parts[index] == "ChatGPT" and parts[index - 1] == "Documents":
            folder = parts[index + 1] if index + 1 < len(parts) else ""
            if not folder or _CHAT_ID_RE.match(folder):
                return CHATGPT_NO_PROJECT
            return CHATGPT_PROJECT.format(folder)
    return None


def project_name(cwd: str | None, repo: str | None) -> str:
    if repo:
        return repo.split("/", 1)[1]
    chatgpt = _chatgpt_project(cwd) if cwd else None
    if chatgpt:
        return chatgpt
    if cwd:
        name = Path(cwd).name
        if name and Path(cwd) != HOME:
            return name
    return "без проекта"


def active_intervals(times: Iterable[datetime]) -> list[tuple[datetime, datetime]]:
    """Merge event times into work intervals; gaps over IDLE_GAP_SECONDS are breaks."""
    ordered = sorted(times)
    intervals: list[list[datetime]] = []
    for moment in ordered:
        end = moment + timedelta(seconds=EVENT_SECONDS)
        if intervals and (moment - intervals[-1][1]).total_seconds() <= IDLE_GAP_SECONDS:
            intervals[-1][1] = max(intervals[-1][1], end)
        else:
            intervals.append([moment, end])
    return [(start, end) for start, end in intervals]


def merge_intervals(intervals: Iterable[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Union of overlapping intervals, ordered by start."""
    merged: list[list[datetime]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def session_intervals(session: "Session") -> list[tuple[datetime, datetime]]:
    return merge_intervals(active_intervals(session.events) + list(session.turn_intervals))


def interval_minutes(intervals: Iterable[tuple[datetime, datetime]]) -> int:
    return round(sum((end - start).total_seconds() for start, end in intervals) / 60)


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    yield record
    except OSError:
        return


def recent_files(roots: list[Path], pattern: str, since: datetime) -> tuple[list[Path], bool]:
    found = False
    files: list[Path] = []
    cutoff = since.timestamp()
    for root in roots:
        if not root.is_dir():
            continue
        found = True
        for path in root.rglob(pattern):
            try:
                if path.stat().st_mtime >= cutoff:
                    files.append(path)
            except OSError:
                continue
    return files, found


# ── session parsing ──────────────────────────────────────────────────────────

class Session:
    def __init__(self, tool: str, session_id: str) -> None:
        self.tool = tool
        self.session_id = session_id
        # Set for sessions that are not tied to a folder (ChatGPT export); otherwise derived from cwd.
        self.project: str | None = None
        self.app: str | None = None
        self.cwd: str | None = None
        self.repo: str | None = None
        self.branch: str | None = None
        self.topic: str | None = None
        self.summary: str | None = None
        self.events: list[datetime] = []
        # Exact work spans that must not be stretched by IDLE_GAP_SECONDS (automation turns).
        self.turn_intervals: list[tuple[datetime, datetime]] = []
        self.prompts: list[datetime] = []
        self.infra_actions: list[dict[str, Any]] = []
        self.asks: list[tuple[datetime, str]] = []
        # Latest agent reply per local day: usually its wrap-up of the work.
        self.replies: dict[str, tuple[datetime, str]] = {}

    def note_ask(self, moment: datetime, text: str) -> None:
        ask = redact_topic(text, ASK_LIMIT)
        if ask:
            self.asks.append((moment, ask))

    def note_reply(self, moment: datetime, text: object) -> None:
        reply = redact_topic(text, OUTCOME_LIMIT)
        day = local_day(moment)
        if reply and (day not in self.replies or self.replies[day][0] <= moment):
            self.replies[day] = (moment, reply)


def _claude_prompt_text(record: dict[str, Any]) -> str | None:
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [part.get("text") for part in content if isinstance(part, dict) and part.get("type") == "text"]
        if texts and not any(isinstance(part, dict) and part.get("type") == "tool_result" for part in content):
            return " ".join(t for t in texts if isinstance(t, str))
    return None


def parse_claude_file(path: Path) -> list[Session]:
    sessions: dict[str, Session] = {}
    summary: str | None = None
    for record in iter_jsonl(path):
        if record.get("type") == "summary":
            summary = redact_topic(record.get("summary")) or summary
            continue
        if record.get("type") == "ai-title":
            # Claude Code's own session title; the latest one wins.
            summary = redact_topic(record.get("aiTitle")) or summary
            continue
        moment = parse_ts(record.get("timestamp"))
        if moment is None or record.get("isSidechain"):
            continue
        session_id = str(record.get("sessionId") or path.stem)
        session = sessions.setdefault(session_id, Session("claude", session_id))
        session.events.append(moment)
        if isinstance(record.get("cwd"), str):
            session.cwd = record["cwd"]
        branch = record.get("gitBranch")
        if isinstance(branch, str) and branch:
            session.branch = branch
        message = record.get("message") if isinstance(record.get("message"), dict) else {}
        if record.get("type") == "assistant" and isinstance(message.get("content"), list):
            for part in message["content"]:
                if isinstance(part, dict) and part.get("type") == "tool_use" and part.get("name") == "Bash":
                    action = infra_action((part.get("input") or {}).get("command"), moment)
                    if action:
                        session.infra_actions.append(action)
            texts = [part.get("text") for part in message["content"] if isinstance(part, dict) and part.get("type") == "text"]
            session.note_reply(moment, " ".join(t for t in texts if isinstance(t, str)))
        if record.get("type") == "user" and not record.get("isMeta"):
            text = _claude_prompt_text(record)
            if text is not None:
                topic = redact_topic(text)
                if topic:
                    session.prompts.append(moment)
                    session.topic = session.topic or topic
                    session.note_ask(moment, text)
    for session in sessions.values():
        session.summary = summary
        session.repo = repo_for_cwd(session.cwd)
    return list(sessions.values())


def _codex_prompt_text(record: dict[str, Any]) -> str | None:
    payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
    if record.get("type") == "event_msg" and payload.get("type") == "user_message":
        message = payload.get("message")
        return message if isinstance(message, str) else None
    # Older rollouts wrote bare message records without the payload envelope.
    if record.get("type") == "message" and record.get("role") == "user":
        content = record.get("content")
        if isinstance(content, list):
            return " ".join(
                part.get("text", "") for part in content
                if isinstance(part, dict) and part.get("type") in {"input_text", "text"}
            )
    return None


def _codex_command(payload: dict[str, Any]) -> str | None:
    kind = payload.get("type")
    if kind == "local_shell_call":
        action = payload.get("action") if isinstance(payload.get("action"), dict) else {}
        command = action.get("command")
    elif kind in {"function_call", "custom_tool_call"}:
        raw = payload.get("arguments") if kind == "function_call" else payload.get("input")
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            return raw if isinstance(raw, str) else None
        if not isinstance(args, dict):
            return None
        command = args.get("command") or args.get("cmd")
    else:
        return None
    if isinstance(command, list):
        # ["bash", "-lc", "<script>"] -> the script itself
        command = command[-1] if len(command) >= 3 and command[1] in {"-lc", "-c"} else " ".join(map(str, command))
    return command if isinstance(command, str) else None


def _codex_text(content: object) -> str:
    if not isinstance(content, list):
        return ""
    return " ".join(part.get("text", "") for part in content
                    if isinstance(part, dict) and part.get("type") in {"input_text", "output_text", "text", "Text"})


def _codex_task_topic(agent_path: object) -> str | None:
    """A sub-agent's task name, e.g. "/root/dashboard_pr_gate" -> "dashboard pr gate"."""
    if not isinstance(agent_path, str) or "/" not in agent_path.strip("/"):
        return None
    return redact_topic(agent_path.rstrip("/").rsplit("/", 1)[-1].replace("_", " ").replace("-", " "))


def _codex_work_cwd(payload: dict[str, Any]) -> str | None:
    """Where a tool call ran: Codex sessions often start in the home folder and work in a repo."""
    item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
    if payload.get("type") == "item_completed" and item.get("type") == "CommandExecution":
        cwd = item.get("cwd")
        return cwd if isinstance(cwd, str) else None
    if payload.get("type") == "function_call":
        try:
            args = json.loads(payload.get("arguments") or "")
        except (TypeError, json.JSONDecodeError):
            return None
        cwd = args.get("workdir") if isinstance(args, dict) else None
        return cwd if isinstance(cwd, str) else None
    return None


def parse_codex_file(path: Path) -> list[Session]:
    session = Session("codex", path.stem)
    # Newer rollouts drop the user_message / agent_message events and keep only the
    # response items, so collect those too and use them when the events are missing.
    item_asks: list[tuple[datetime, str]] = []
    item_replies: list[tuple[datetime, object]] = []
    has_ask_events = has_reply_events = False
    task_topic: str | None = None
    work_dirs: dict[str, int] = {}
    # The open scheduled-automation turn: [start, last event, did it do anything].
    auto_turn: list | None = None
    in_turn = False

    def close_auto_turn() -> None:
        nonlocal auto_turn
        if auto_turn and auto_turn[2]:
            start, end = auto_turn[0], auto_turn[1]
            session.turn_intervals.append((start, max(end, start + timedelta(seconds=EVENT_SECONDS))))
        auto_turn = None

    for record in iter_jsonl(path):
        payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
        if record.get("type") == "event_msg" and payload.get("type") == "task_started":
            close_auto_turn()
            in_turn = True
            trigger = (payload.get("turn_attribution") or {}).get("turn_trigger") \
                if isinstance(payload.get("turn_attribution"), dict) else None
            moment = parse_ts(record.get("timestamp"))
            if isinstance(trigger, str) and trigger.startswith(AUTOMATION_TRIGGER_PREFIX) and moment:
                auto_turn = [moment, moment, False]
                continue
        if auto_turn is not None:
            # Inside a scheduled turn: only its own span counts, and its prompt and report are
            # not Mark's asks or the day's outcome.
            moment = parse_ts(record.get("timestamp"))
            if moment:
                auto_turn[1] = max(auto_turn[1], moment)
            if record.get("type") == "response_item" and not (
                    payload.get("type") == "message" and payload.get("role") == "user"):
                auto_turn[2] = True
            if record.get("type") == "event_msg" and payload.get("type") == "task_complete":
                close_auto_turn()
                in_turn = False
            continue
        if record.get("type") == "event_msg" and payload.get("type") == "task_complete":
            in_turn = False
        elif not in_turn and record.get("type") == "event_msg" and payload.get("type") in CODEX_BETWEEN_TURN_EVENTS:
            continue
        if record.get("type") == "session_meta" or ("id" in record and "instructions" in record):
            meta = payload or record
            session.session_id = str(meta.get("id") or session.session_id)
            if isinstance(meta.get("cwd"), str):
                session.cwd = normalize_cwd(meta["cwd"])
            git = meta.get("git") if isinstance(meta.get("git"), dict) else {}
            session.repo = repo_from_remote(git.get("repository_url")) or session.repo
            if isinstance(git.get("branch"), str) and git["branch"]:
                session.branch = git["branch"]
            task_topic = _codex_task_topic(meta.get("agent_path")) or task_topic
        if record.get("type") == "turn_context" and isinstance(payload.get("cwd"), str):
            session.cwd = session.cwd or normalize_cwd(payload["cwd"])
        moment = parse_ts(record.get("timestamp"))
        if moment is None:
            continue
        session.events.append(moment)
        work_dir = normalize_cwd(_codex_work_cwd(payload))
        if work_dir:
            work_dirs[work_dir] = work_dirs.get(work_dir, 0) + 1
        if record.get("type") == "response_item":
            action = infra_action(_codex_command(payload), moment)
            if action:
                session.infra_actions.append(action)
            if payload.get("type") == "message" and payload.get("role") == "user":
                item_asks.append((moment, _codex_text(payload.get("content"))))
            if payload.get("type") == "message" and payload.get("role") == "assistant":
                item_replies.append((moment, _codex_text(payload.get("content"))))
        if record.get("type") == "event_msg" and payload.get("type") == "task_complete":
            item_replies.append((moment, payload.get("last_agent_message")))
        if record.get("type") == "event_msg" and payload.get("type") == "agent_message":
            has_reply_events = True
            session.note_reply(moment, payload.get("message"))
        text = _codex_prompt_text(record)
        if text is not None:
            has_ask_events = True
            _codex_note_prompt(session, moment, text)
    close_auto_turn()
    if not has_ask_events:
        for moment, text in item_asks:
            _codex_note_prompt(session, moment, text)
    if not has_reply_events:
        for moment, text in item_replies:
            session.note_reply(moment, text)
    session.topic = session.topic or task_topic
    if work_dirs and (not session.cwd or Path(session.cwd) == HOME):
        session.cwd = max(work_dirs, key=lambda cwd: (Path(cwd) != HOME, work_dirs[cwd]))
    if session.repo is None:
        session.repo = repo_for_cwd(session.cwd)
    if session.repo is None:
        # Started in a plain folder but worked inside a repo below it.
        for work_dir in sorted(work_dirs, key=work_dirs.get, reverse=True):
            repo = repo_for_cwd(work_dir)
            if repo:
                session.cwd, session.repo = work_dir, repo
                break
    return [session] if session.events or session.turn_intervals else []


def _codex_note_prompt(session: Session, moment: datetime, text: str) -> None:
    topic = redact_topic(text)
    if topic:
        session.prompts.append(moment)
        session.topic = session.topic or topic
        session.note_ask(moment, text)


def collect_sessions(since: datetime, out_dir: Path = DEFAULT_OUT) -> tuple[list[Session], dict[str, Any]]:
    sources: dict[str, Any] = {}
    sessions: list[Session] = []
    claude_files, claude_found = recent_files(CLAUDE_DIRS, "*.jsonl", since)
    for path in claude_files:
        sessions.extend(parse_claude_file(path))
    sources["claude"] = {"ok": claude_found, "files": len(claude_files)} if claude_found else {
        "ok": False, "reason": "logs_not_found"}
    codex_files, codex_found = recent_files(CODEX_DIRS, "*.jsonl", since)
    for path in codex_files:
        sessions.extend(parse_codex_file(path))
    sources["codex"] = {"ok": codex_found, "files": len(codex_files)} if codex_found else {
        "ok": False, "reason": "logs_not_found"}
    skip = out_dir.expanduser().resolve() / SUMMARIZER_DIRNAME
    sessions = [session for session in sessions if not _is_inside(session.cwd, skip)]
    return sessions, sources


def _is_inside(cwd: str | None, directory: Path) -> bool:
    return bool(cwd) and (cwd == str(directory) or cwd.startswith(str(directory) + os.sep))


def _day_asks(asks: list[tuple[datetime, str]], day: str) -> list[str]:
    texts: list[str] = []
    for moment, text in asks:
        if local_day(moment) == day and (not texts or texts[-1] != text):
            texts.append(text)
    if len(texts) > ASKS_PER_DAY:
        # The first asks set the goal, the last ones show where it ended up.
        texts = texts[: ASKS_PER_DAY - 3] + texts[-3:]
    return texts


def split_by_local_day(intervals: list[tuple[datetime, datetime]]) -> dict[str, list[tuple[datetime, datetime]]]:
    """Clip work intervals at local midnight so late-night work stays continuous."""
    pieces: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for start, end in intervals:
        while start < end:
            local_start = start.astimezone()
            midnight = datetime.combine(local_start.date() + timedelta(days=1), datetime.min.time(),
                                        tzinfo=local_start.tzinfo).astimezone(timezone.utc)
            piece_end = min(end, midnight)
            pieces[local_day(start)].append((start, piece_end))
            start = piece_end
    return pieces


def day_records(sessions: list[Session], days: set[str]) -> dict[str, list[dict[str, Any]]]:
    """Split sessions by local calendar day into privacy-reduced records."""
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for session in sessions:
        # Intervals are built over the whole session first, then clipped per day.
        for day, intervals in split_by_local_day(session_intervals(session)).items():
            if day not in days:
                continue
            prompts = sum(1 for moment in session.prompts if local_day(moment) == day)
            project = session.project or project_name(session.cwd, session.repo)
            app = session.app or ("chatgpt" if project.startswith(CHATGPT_PROJECT.format("")) or project == CHATGPT_NO_PROJECT else None)
            by_day[day].append({
                "tool": session.tool,
                **({"app": app} if app else {}),
                "session_id": session.session_id,
                "project": project,
                "repo": session.repo,
                "branch": session.branch,
                "start": iso_z(intervals[0][0]),
                "end": iso_z(intervals[-1][1]),
                "active_minutes": interval_minutes(intervals),
                "prompts": prompts,
                "topic": session.summary or session.topic,
                "intervals": [[iso_z(start), iso_z(end)] for start, end in intervals],
                "infra_actions": [a for a in session.infra_actions if local_day(_parse_z(a["at"])) == day],
                "asks": _day_asks(session.asks, day),
                "outcome": session.replies[day][1] if day in session.replies else None,
            })
    for records in by_day.values():
        records.sort(key=lambda item: item["start"])
    return by_day


# ── ChatGPT data export ──────────────────────────────────────────────────────

CHATGPT_EXPORT_DIRS = [HOME / "ChatGPT-export", HOME / "Downloads"]
CHATGPT_MACHINE = "chatgpt"
# Optional names for ChatGPT projects, {"g-p-…": "SHOPIFY"}, when the export does not carry them.
CHATGPT_PROJECT_NAMES = "chatgpt_projects.json"
_CONVERSATIONS_RE = re.compile(r"(?:^|/)conversations(?:-\d+)?\.json$")


def _export_members(path: Path) -> list[str]:
    try:
        if path.is_dir():
            return [str(p.relative_to(path)) for p in path.rglob("*.json") if _CONVERSATIONS_RE.search(str(p.relative_to(path)))]
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                return [name for name in archive.namelist() if _CONVERSATIONS_RE.search(name)]
    except (OSError, zipfile.BadZipFile):
        pass
    return []


def find_chatgpt_export(dirs: list[Path] | None = None) -> Path | None:
    """The newest ChatGPT export: each one holds the whole history, so older ones add nothing."""
    found: list[tuple[float, Path]] = []
    for directory in dirs if dirs is not None else CHATGPT_EXPORT_DIRS:
        try:
            entries = list(directory.iterdir())
        except OSError:
            continue
        for entry in entries:
            if (entry.is_dir() or entry.suffix.lower() == ".zip") and _export_members(entry):
                found.append((entry.stat().st_mtime, entry))
    return max(found)[1] if found else None


def _read_export_json(path: Path, member: str) -> Any:
    if path.is_dir():
        return json.loads((path / member).read_text(encoding="utf-8"))
    with zipfile.ZipFile(path) as archive:
        return json.loads(archive.read(member).decode("utf-8"))


def _export_project_names(path: Path) -> dict[str, str]:
    """Project names if the export lists them (a JSON of objects with a g-p-… id and a name)."""
    names: dict[str, str] = {}
    try:
        members = ([str(p.relative_to(path)) for p in path.rglob("*.json")] if path.is_dir()
                   else zipfile.ZipFile(path).namelist())
    except (OSError, zipfile.BadZipFile):
        return names
    for member in members:
        if "project" not in member.lower() or not member.endswith(".json"):
            continue
        try:
            data = _read_export_json(path, member)
        except (OSError, ValueError, KeyError):
            continue
        for item in data if isinstance(data, list) else (data.get("projects") or [] if isinstance(data, dict) else []):
            if isinstance(item, dict) and str(item.get("id") or "").startswith("g-p-"):
                name = item.get("name") or item.get("title") or item.get("display_name")
                if isinstance(name, str) and name.strip():
                    names[item["id"]] = name.strip()
    return names


def _chatgpt_text(content: object) -> str:
    if not isinstance(content, dict):
        return ""
    parts = content.get("parts")
    if isinstance(parts, list):
        return " ".join(part for part in parts if isinstance(part, str))
    text = content.get("text")
    return text if isinstance(text, str) else ""


def _active_messages(conversation: dict[str, Any], mapping: dict[str, Any]) -> list[Any]:
    """The messages of the visible conversation: edited prompts and regenerated answers stay in
    ``mapping`` on abandoned branches, so the parent chain from ``current_node`` is followed."""
    node_id = conversation.get("current_node")
    if not isinstance(node_id, str) or node_id not in mapping:
        return [node.get("message") for node in mapping.values() if isinstance(node, dict)]
    chain: list[Any] = []
    seen: set[str] = set()
    while isinstance(node_id, str) and node_id in mapping and node_id not in seen:
        seen.add(node_id)
        node = mapping[node_id]
        if not isinstance(node, dict):
            break
        chain.append(node.get("message"))
        node_id = node.get("parent")
    return chain[::-1]


def parse_chatgpt_conversation(conversation: dict[str, Any], names: dict[str, str]) -> Session | None:
    """One chat as one session: its messages are the events, its title the topic."""
    session_id = conversation.get("conversation_id") or conversation.get("id")
    mapping = conversation.get("mapping")
    if not isinstance(session_id, str) or not isinstance(mapping, dict):
        return None
    session = Session("codex", f"chatgpt-{session_id}")
    session.app = "chatgpt"
    gizmo = conversation.get("conversation_template_id") or conversation.get("gizmo_id")
    if isinstance(gizmo, str) and gizmo.startswith("g-p-"):
        session.project = CHATGPT_PROJECT.format(names.get(gizmo) or f"проект {gizmo[-6:]}")
    else:
        session.project = CHATGPT_NO_PROJECT
    session.topic = redact_topic(conversation.get("title"))
    for message in _active_messages(conversation, mapping):
        if not isinstance(message, dict):
            continue
        created = message.get("create_time")
        role = (message.get("author") or {}).get("role")
        if not isinstance(created, (int, float)) or role not in ("user", "assistant"):
            continue
        if (message.get("metadata") or {}).get("is_visually_hidden_from_conversation"):
            continue
        moment = datetime.fromtimestamp(created, timezone.utc)
        session.events.append(moment)
        text = _chatgpt_text(message.get("content"))
        if role == "user":
            session.prompts.append(moment)
            session.note_ask(moment, text)
        elif text:
            session.note_reply(moment, text)
    if not session.events:
        return None
    session.asks.sort()
    return session


def import_chatgpt_export(out_dir: Path, since: datetime, dirs: list[Path] | None = None) -> dict[str, Any]:
    """Write the newest export's chats since ``since`` into <out>/sessions/chatgpt, once per export."""
    export = find_chatgpt_export(dirs)
    if export is None:
        return {"ok": False, "reason": "export_not_found"}
    stat = export.stat()
    given_names = {key: value.strip() for key, value in sorted(_read_day_file(out_dir / CHATGPT_PROJECT_NAMES).items())
                   if isinstance(value, str) and value.strip()}
    # A new export or a renamed project rewrites the days.
    marker = {"source": export.name, "size": stat.st_size, "mtime": int(stat.st_mtime), "names": given_names}
    state_path = out_dir / "chatgpt-export.json"
    state = _read_day_file(state_path)
    if {key: state.get(key) for key in marker} == marker:
        # Already read; its days are pushed again only if the last push did not get through.
        return {"ok": True, "export": export.name, "fresh": False, "days": state.get("push_days", []),
                "needs_push": not state.get("pushed")}
    names = {**_export_project_names(export), **given_names}
    sessions: list[Session] = []
    try:
        for member in _export_members(export):
            data = _read_export_json(export, member)
            for conversation in data if isinstance(data, list) else []:
                if isinstance(conversation, dict) and (conversation.get("update_time") or 0) >= since.timestamp():
                    session = parse_chatgpt_conversation(conversation, names)
                    if session:
                        sessions.append(session)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return {"ok": False, "reason": "export_unreadable", "export": export.name}
    days = {day.isoformat() for day in _days_between(since.astimezone().date(), datetime.now().astimezone().date())}
    by_day = day_records(sessions, days)
    exported_at = iso_z(datetime.fromtimestamp(stat.st_mtime, timezone.utc))
    machine_dir = out_dir / "sessions" / CHATGPT_MACHINE
    # A day the newer export no longer has (its chats were deleted) is emptied here and on the Mac mini.
    emptied = {day for day in state.get("days") or [] if day in days} - set(by_day)
    push_days = sorted(set(by_day) | emptied)
    for day in push_days:
        write_json(machine_dir / f"{day}.json", {
            "schema": SCHEMA, "date": day, "machine": CHATGPT_MACHINE, "collected_at": exported_at,
            "sources": {"chatgpt": {"ok": True, "export": export.name}}, "sessions": by_day.get(day, []),
        })
    write_json(state_path, {**marker, "imported_at": iso_z(datetime.now(timezone.utc)), "days": sorted(by_day),
                            "push_days": push_days, "conversations": len(sessions), "pushed": False})
    return {"ok": True, "export": export.name, "fresh": True, "days": push_days, "conversations": len(sessions),
            "needs_push": True}


def _days_between(first: date, last: date) -> list[date]:
    return [first + timedelta(days=offset) for offset in range((last - first).days + 1)]


# ── GitHub ───────────────────────────────────────────────────────────────────

def github_token() -> str:
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "JARVIS_GITHUB_TOKEN"):
        token = os.environ.get(name, "").strip()
        if token:
            return token
    try:
        token = GITHUB_TOKEN_FILE.read_text(encoding="utf-8").strip()
        if token:
            return token
    except OSError:
        pass
    try:
        result = subprocess.run(
            ["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
            capture_output=True, text=True, timeout=5, check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in result.stdout.splitlines():
        key, _, value = line.partition("=")
        if key == "password":
            return value.strip()
    return ""


def github_get(path: str, token: str, params: dict[str, str] | None = None) -> Any:
    url = f"{GITHUB_API}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "command-center-daily-work"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    for attempt in range(1, GITHUB_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError:
            raise
        except (OSError, http.client.HTTPException) as error:
            if attempt == GITHUB_ATTEMPTS:
                # A reply cut off midway (IncompleteRead) is not an OSError; callers catch URLError.
                raise urllib.error.URLError(error) from error
            time.sleep(GITHUB_RETRY_SECONDS * attempt)


def github_search(query: str, token: str, *, kind: str = "issues", pages: int = 3,
                  deadline: float = math.inf) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for page in range(1, pages + 1):
        if time.monotonic() >= deadline:
            raise urllib.error.URLError("GitHub time budget spent")
        data = github_get(f"/search/{kind}", token, {"q": query, "per_page": "100", "page": str(page)})
        batch = data.get("items") if isinstance(data, dict) else None
        if not isinstance(batch, list):
            break
        items.extend(batch)
        if len(batch) < 100:
            break
    return items


def repo_pull_heads(repo: str, token: str, deadline: float = math.inf) -> list[dict[str, Any]] | None:
    """Every PR head branch of a repository, or None when the list could not be read in full before the deadline."""
    heads: list[dict[str, Any]] = []
    for page in range(1, PULL_HEAD_PAGES + 1):
        if time.monotonic() >= deadline:
            return None
        try:
            pulls = github_get(f"/repos/{repo}/pulls", token, {
                "state": "all", "sort": "created", "direction": "desc", "per_page": "100", "page": str(page)})
        except (urllib.error.URLError, OSError, ValueError):
            return None
        if not isinstance(pulls, list):
            return None
        heads.extend(
            {"number": pull.get("number"), "head": (pull.get("head") or {}).get("ref"), "state": pull.get("state")}
            for pull in pulls if isinstance(pull, dict)
        )
        if len(pulls) < 100:
            return heads
    # An incomplete list would mark branches whose PR is on a later page as "without PR".
    return None


def _issue_repo(item: dict[str, Any]) -> str | None:
    url = item.get("repository_url")
    if isinstance(url, str) and "/repos/" in url:
        return url.split("/repos/", 1)[1]
    return None


def _pr_item(item: dict[str, Any]) -> dict[str, Any]:
    pull = item.get("pull_request") if isinstance(item.get("pull_request"), dict) else {}
    return {
        "repo": _issue_repo(item),
        "number": item.get("number"),
        "title": item.get("title"),
        "url": item.get("html_url"),
        "state": item.get("state"),
        "draft": bool(item.get("draft")),
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "closed_at": item.get("closed_at"),
        "merged_at": pull.get("merged_at"),
        "body": redact_topic(item.get("body"), PR_BODY_LIMIT),
    }


def collect_github(login: str, since: datetime, repos: set[str], previous: dict[str, Any]) -> dict[str, Any]:
    previous_heads, previous_read_at = (
        value if isinstance(value, dict) else {} for value in (previous.get("pr_heads"), previous.get("pr_heads_read_at")))
    deadline = time.monotonic() + GITHUB_BUDGET_SECONDS
    token = github_token()
    start = since.date().isoformat()
    snapshot: dict[str, Any] = {"schema": SCHEMA, "login": login, "since": start, "collected_at": iso_z(datetime.now(timezone.utc))}
    try:
        prs: dict[str, dict[str, Any]] = {}
        for query in (
            f"author:{login} is:pr created:>={start}",
            f"author:{login} is:pr closed:>={start}",
            f"author:{login} is:pr is:open",
        ):
            for item in github_search(query, token, deadline=deadline):
                record = _pr_item(item)
                prs[f"{record['repo']}#{record['number']}"] = record
        issues = [
            {
                "repo": _issue_repo(item), "number": item.get("number"), "title": item.get("title"),
                "url": item.get("html_url"), "updated_at": item.get("updated_at"), "created_at": item.get("created_at"),
            }
            for item in github_search(f"author:{login} is:issue is:open", token, pages=1, deadline=deadline)
        ]
        commits = []
        for item in github_search(f"author:{login} committer-date:>={start}", token, kind="commits", deadline=deadline):
            commit = item.get("commit") if isinstance(item.get("commit"), dict) else {}
            committer = commit.get("committer") if isinstance(commit.get("committer"), dict) else {}
            repository = item.get("repository") if isinstance(item.get("repository"), dict) else {}
            commits.append({"repo": repository.get("full_name"), "date": committer.get("date")})
        # Head branches let the server tell "branch with a PR" from "branch without one".
        # A list that could not be read keeps its last known value and read time, and the repository is named as unread.
        heads: dict[str, list[dict[str, Any]]] = {}
        read_at: dict[str, str] = {}
        unread: list[str] = []
        for repo in sorted(repos):
            pulls, moment = repo_pull_heads(repo, token, deadline), snapshot["collected_at"]
            if pulls is None:
                unread.append(repo)
                pulls, moment = previous_heads.get(repo), previous_read_at.get(repo)
            if pulls is not None:
                heads[repo] = pulls
                if moment:
                    read_at[repo] = moment
    except (urllib.error.URLError, OSError, ValueError) as error:
        reason = "github_auth_failed" if isinstance(error, urllib.error.HTTPError) and error.code in {401, 403} else "github_unavailable"
        return {**snapshot, "ok": False, "reason": reason}
    snapshot.update({
        "ok": True,
        "prs": sorted(prs.values(), key=lambda pr: pr.get("created_at") or ""),
        "open_issues": issues,
        "commits": commits,
        "pr_heads": heads,
        "pr_heads_read_at": read_at,
        "pr_heads_unread": unread,
    })
    return snapshot


# ── output ───────────────────────────────────────────────────────────────────

def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _read_day_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _file_schema(path: Path) -> int:
    schema = _read_day_file(path).get("schema")
    return schema if isinstance(schema, int) else 0


def _file_session_count(path: Path) -> int:
    sessions = _read_day_file(path).get("sessions")
    return len(sessions) if isinstance(sessions, list) else 0


def machine_name(value: str | None) -> str:
    raw = value or socket.gethostname().split(".", 1)[0]
    return re.sub(r"[^a-z0-9-]+", "-", raw.lower()).strip("-") or "mac"


def known_repos(out_dir: Path, since_day: str) -> set[str]:
    repos: set[str] = set()
    for path in (out_dir / "sessions").glob("*/*.json"):
        if path.stem < since_day:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for record in data.get("sessions", []):
            if isinstance(record, dict) and isinstance(record.get("repo"), str):
                repos.add(record["repo"])
    return repos


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--machine", default=None, help="machine label, default: hostname")
    parser.add_argument("--recent-days", type=int, default=2, help="days always rewritten (today included)")
    parser.add_argument("--backfill-days", type=int, default=45, help="missing days filled once")
    parser.add_argument("--github", action="store_true", help="also collect GitHub outcomes")
    parser.add_argument("--github-login", default="pirajoke")
    parser.add_argument("--no-chatgpt-export", dest="chatgpt_export", action="store_false",
                        help="do not look for a ChatGPT data export")
    parser.add_argument("--push-to", default=None, help="ssh host that receives this machine's files")
    parser.add_argument("--remote-out", default=".agent-bridge/daily-work")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    now = datetime.now(timezone.utc)
    machine = machine_name(args.machine)
    machine_dir = args.out / "sessions" / machine
    today = now.astimezone().date()
    window = [today - timedelta(days=offset) for offset in range(args.backfill_days)]
    recent = {day.isoformat() for day in window[: max(1, args.recent_days)]}
    wanted = {day.isoformat() for day in window if day.isoformat() in recent or not (machine_dir / f"{day.isoformat()}.json").exists()}
    upgrades = {day.isoformat() for day in window[:UPGRADE_DAYS]
                if day.isoformat() not in wanted and _file_schema(machine_dir / f"{day.isoformat()}.json") < SCHEMA}
    wanted |= upgrades
    oldest = min(date.fromisoformat(day) for day in wanted)
    since = datetime.combine(oldest, datetime.min.time()).astimezone() - timedelta(days=1)

    sessions, sources = collect_sessions(since, args.out)
    by_day = day_records(sessions, wanted)
    for day in sorted(wanted):
        if day in upgrades and len(by_day.get(day, [])) < _file_session_count(machine_dir / f"{day}.json"):
            # The logs behind that day are partly gone: keep what was collected
            # and mark it upgraded so it is not retried every run.
            write_json(machine_dir / f"{day}.json", {**_read_day_file(machine_dir / f"{day}.json"), "schema": SCHEMA})
            continue
        write_json(machine_dir / f"{day}.json", {
            "schema": SCHEMA,
            "date": day,
            "machine": machine,
            "utc_offset_minutes": round((datetime.fromisoformat(day).astimezone().utcoffset() or timedelta()).total_seconds() / 60),
            "collected_at": iso_z(now),
            "sources": sources,
            "sessions": by_day.get(day, []),
        })
    result: dict[str, Any] = {"ok": True, "machine": machine, "days_written": len(wanted),
                              "sessions": sum(len(v) for v in by_day.values()), "sources": sources}
    chatgpt_days: list[str] = []
    if args.chatgpt_export:
        start = datetime.combine(today - timedelta(days=args.backfill_days), datetime.min.time()).astimezone()
        chatgpt = import_chatgpt_export(args.out, start)
        result["chatgpt"] = {key: chatgpt.get(key) for key in ("ok", "reason", "export", "fresh", "conversations") if key in chatgpt}
        chatgpt_days = chatgpt.get("days", []) if chatgpt.get("needs_push") else []

    if args.github:
        since_day = (today - timedelta(days=args.backfill_days)).isoformat()
        snapshot = collect_github(args.github_login, datetime.combine(today - timedelta(days=args.backfill_days), datetime.min.time()),
                                  known_repos(args.out, since_day), _read_day_file(args.out / "github.json"))
        if snapshot.get("ok") or not (args.out / "github.json").exists():
            write_json(args.out / "github.json", snapshot)
        else:
            # Keep the last good snapshot; record the failure next to it.
            write_json(args.out / "github-error.json", snapshot)
        result["github"] = {"ok": snapshot.get("ok"), "reason": snapshot.get("reason"),
                            "pr_heads_unread": snapshot.get("pr_heads_unread", [])}

    if args.push_to:
        remote_dir = f"{args.remote_out.rstrip('/')}/sessions/{machine}"
        try:
            subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", args.push_to,
                            f"mkdir -p {remote_dir} && chmod 700 {args.remote_out}"], check=True, timeout=30)
            files = [str(machine_dir / f"{day}.json") for day in sorted(wanted)]
            subprocess.run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", *files,
                            f"{args.push_to}:{remote_dir}/"], check=True, timeout=120)
            if chatgpt_days:
                chatgpt_remote = f"{args.remote_out.rstrip('/')}/sessions/{CHATGPT_MACHINE}"
                subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", args.push_to,
                                f"mkdir -p {chatgpt_remote}"], check=True, timeout=30)
                chatgpt_files = [str(args.out / "sessions" / CHATGPT_MACHINE / f"{day}.json") for day in chatgpt_days]
                subprocess.run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", *chatgpt_files,
                                f"{args.push_to}:{chatgpt_remote}/"], check=True, timeout=300)
                write_json(args.out / "chatgpt-export.json", {**_read_day_file(args.out / "chatgpt-export.json"), "pushed": True})
            result["pushed"] = True
        except (OSError, subprocess.SubprocessError):
            result["pushed"] = False
            result["ok"] = False
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
