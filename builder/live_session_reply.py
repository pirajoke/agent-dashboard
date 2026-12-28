#!/usr/bin/env python3
"""Hands Max's answer from Command Center to a waiting Claude Code or Codex session (Max 2026-12-28).

Started by the dashboard server for one request in ``~/.agent-bridge/live-replies/<id>.json``:

* Claude Code: ``claude --bg --resume <session> <answer>`` in the session's folder. The session goes on
  in the background under the same id; when its window is still open, Claude Code starts a copy that
  carries the answer and says so.
* Codex: ``codex exec resume <session> -`` with the answer on stdin. It works in this process until the
  turn ends.

The request ends as ``sent`` (Claude took it), ``done`` / ``failed`` (Codex turn ended) or ``failed`` with a
short reason. The answer is Max's text: ``@`` is defused so that no file is pulled into the prompt.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from daily_work_summarizer import CLI_DIRS, find_cli, redact, token_env  # noqa: E402
from dashboard_builder import live_replies  # noqa: E402

HOME = Path.home()
REPLIES_DIR = HOME / ".agent-bridge" / "live-replies"
CLAUDE_TIMEOUT = 120
CODEX_TIMEOUT = 60 * 60
COPY_RE = re.compile(r"\b(?:copy|копи)", re.IGNORECASE)
LOG_LIMIT = 8000


def defuse(text: str) -> str:
    """Claude Code reads ``@path`` in a prompt as that file; the full-width ``＠`` reads the same."""
    text = text.replace("@", "\uff20")
    # A leading «-» would be read as a flag.
    return "\u00a0" + text if text.startswith("-") else text


def find_codex(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    return shutil.which("codex", path=os.pathsep.join([os.environ.get("PATH", "")] + [str(d) for d in CLI_DIRS]))


def cli_env(cli: str) -> dict[str, str]:
    return {**os.environ, **token_env(),
            "PATH": os.pathsep.join([str(Path(cli).parent), os.environ.get("PATH", "")] + [str(d) for d in CLI_DIRS])}


def last_line(*texts: str) -> str | None:
    for text in texts:
        lines = [line.strip() for line in redact(text or "").splitlines() if line.strip()]
        if lines:
            return lines[-1][:240]
    return None


def send_claude(record: dict, cli: str, log: Path) -> dict:
    args = [cli, "--bg", "--resume", record["session_id"], defuse(record["text"])]
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=CLAUDE_TIMEOUT, cwd=record["cwd"],
                                env=cli_env(cli), stdin=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired:
        return {"state": "failed", "detail": "timeout"}
    except OSError as error:
        return {"state": "failed", "detail": f"start_failed: {error.strerror}"}
    log.write_text(redact((result.stdout or "")[-LOG_LIMIT:] + "\n--- stderr ---\n" + (result.stderr or "")[-LOG_LIMIT:]),
                   encoding="utf-8")
    if result.returncode != 0:
        return {"state": "failed", "detail": last_line(result.stderr, result.stdout) or f"exit {result.returncode}"}
    copy = COPY_RE.search(result.stdout or "")
    short = re.findall(r"\b[0-9a-f]{8}\b", result.stdout or "")
    return {"state": "sent", "detail": "copy" if copy else None, "copy_id": short[-1] if copy and short else None}


def send_codex(record: dict, cli: str, log: Path, replies_dir: Path) -> dict:
    out = log.with_suffix(".last.txt")
    args = [cli, "exec", "resume", "--skip-git-repo-check", "-o", str(out), record["session_id"], "-"]
    try:
        process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, cwd=record["cwd"], env=cli_env(cli))
    except OSError as error:
        return {"state": "failed", "detail": f"start_failed: {error.strerror}"}
    # The turn may take long; the page shows it as taken as soon as Codex runs.
    live_replies.update(replies_dir, record["id"], state="sent")
    try:
        stdout, stderr = process.communicate(record["text"], timeout=CODEX_TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate()
        log.write_text(redact((stdout or "")[-LOG_LIMIT:] + "\n--- stderr ---\n" + (stderr or "")[-LOG_LIMIT:]), encoding="utf-8")
        return {"state": "failed", "detail": "timeout"}
    log.write_text(redact((stdout or "")[-LOG_LIMIT:] + "\n--- stderr ---\n" + (stderr or "")[-LOG_LIMIT:]), encoding="utf-8")
    if process.returncode != 0:
        return {"state": "failed", "detail": last_line(stderr, stdout) or f"exit {process.returncode}"}
    return {"state": "done", "detail": None}


def run(request_id: str, replies_dir: Path, claude: str | None = None, codex: str | None = None) -> dict:
    record = live_replies.load(replies_dir, request_id)
    if record is None:
        return {"state": "failed", "detail": "request_missing"}
    if record.get("state") != "sending":
        return {"state": record.get("state"), "detail": "already_handled"}
    log = replies_dir / "logs" / f"{request_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    if not Path(str(record.get("cwd") or "")).is_dir():
        outcome = {"state": "failed", "detail": "session_folder_missing"}
    elif record.get("tool") == "claude":
        cli = find_cli(claude)
        outcome = send_claude(record, cli, log) if cli else {"state": "failed", "detail": "claude_not_found"}
    elif record.get("tool") == "codex":
        cli = find_codex(codex)
        outcome = send_codex(record, cli, log, replies_dir) if cli else {"state": "failed", "detail": "codex_not_found"}
    else:
        outcome = {"state": "failed", "detail": "bad_tool"}
    live_replies.update(replies_dir, request_id, **outcome)
    return outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("request_id")
    parser.add_argument("--dir", type=Path, default=REPLIES_DIR)
    parser.add_argument("--claude", default=os.environ.get("LIVE_REPLY_CLAUDE"))
    parser.add_argument("--codex", default=os.environ.get("LIVE_REPLY_CODEX"))
    args = parser.parse_args(argv)
    outcome = run(args.request_id, args.dir, args.claude, args.codex)
    print(outcome)
    return 0 if outcome.get("state") in {"sent", "done"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
