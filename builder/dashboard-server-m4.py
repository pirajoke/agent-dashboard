#!/usr/bin/env python3
"""Dashboard HTTP server with API for mode switching and live data."""
from __future__ import annotations

import base64
import http.client
import http.server
import json
import os
import re
import secrets
import shutil
import ssl
import stat
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from dashboard_builder.cloudflare_access import AccessGate, configured_access_app, discover_access_app
from dashboard_builder import media_channel_directory
from dashboard_builder import media_factory
from dashboard_builder import media_linkedin
from dashboard_builder import media_personal
from dashboard_builder import media_day_report, media_growth, media_manual, media_schedule, media_schedule_runtime, media_video
from dashboard_builder import money as money_view
from dashboard_builder import org_logos
from dashboard_builder import today as today_view
from dashboard_builder import iterations as iterations_view
from dashboard_builder import assistant as cc_assistant
from dashboard_builder import assistant_digest as cc_digest
from dashboard_builder import telephony as telephony_view
from dashboard_builder import rent_listings as rent_view
from dashboard_builder.manager_events import project_manager_event
from dashboard_builder.owner_decisions import (
    DecisionConflict, DecisionJournal, decision_projection, reviewed_response,
)
from dashboard_builder.context_library import context_library_projection
from dashboard_builder.orange_audio import default_path as orange_audio_path, orange_audio_projection, load_meetings as orange_meetings
from dashboard_builder import call_chat
from dashboard_builder.call_page import PAGE as CALL_PAGE, CSP as CALL_CSP
from dashboard_builder.call_tasks import default_dir as call_tasks_dir, call_tasks_projection, record_mark as call_task_mark
from dashboard_builder.docxx import docxx_projection, state_path as docxx_state_path
from dashboard_builder.docxx_search import docxx_search
from dashboard_builder.docxx_actions import apply as docxx_apply, decisions_path as docxx_decisions_path, folders_view as docxx_folders, load_decisions as docxx_load_decisions, load_suggestions as docxx_load_suggestions, suggestions_path as docxx_suggestions_path
from dashboard_builder.docxx_public_pages import PAGES as DOCXX_INFO_PAGES, CONTENT_SECURITY_POLICY as DOCXX_INFO_CSP
from dashboard_builder.daily_work import work_projection
from dashboard_builder.mac_care import care_projection
from dashboard_builder.frame_health import frame_health_projection
from dashboard_builder.env_routing import env_routing_projection
from dashboard_builder.platform_resources import owner_projects_projection, platform_resources_projection
from dashboard_builder.work_tools import work_tools_projection
from dashboard_builder.platform_edits import MAX_BODY_BYTES as PLATFORM_EDITS_MAX_BYTES, load_edits, save_card_edit
from dashboard_builder.machine_layout import MAX_BODY_BYTES as MACHINE_LAYOUT_MAX_BYTES, load_layout, save_layout
from dashboard_builder.ui_prefs import MAX_BODY_BYTES as UI_PREFS_MAX_BYTES, load_prefs as load_ui_prefs, save_prefs as save_ui_prefs
from dashboard_builder.platform_cards import MAX_BODY_BYTES as PLATFORM_CARDS_MAX_BYTES, change_cards, load_cards
from dashboard_builder.live_sessions import projection as live_sessions_projection
from dashboard_builder import live_replies
from dashboard_builder import work_board
from dashboard_builder.workspace_counts import workspace_counts, mini_queue, crm_view
from dashboard_builder.owner_todo import MAX_BODY_BYTES as OWNER_TODO_MAX_BYTES, change_items as change_owner_todo, load_items as load_owner_todo
import sqlite3
from dashboard_builder.personal_kanban import Board as PersonalBoard, Conflict as BoardConflict, warm as personal_kanban_warm
from dashboard_builder.fast_serve import ShortCache, StaticFile, etag_matches, gzip_body
from dashboard_builder.shared_task_board import projection as shared_task_board_projection
from dashboard_builder.genealogy import GenealogyUnavailable, load_genealogy
from dashboard_builder import rules_library
from dashboard_builder import weekly_reports
from dashboard_builder import local_owner
from dashboard_builder import jarvis_voice, jarvis_voice_history, jarvis_voice_summary, jarvis_voice_usage
from dashboard_builder.jarvis_dock import SCRIPT as JARVIS_DOCK_JS
from dashboard_builder.jarvis_voice_page import PAGE as JARVIS_VOICE_PAGE, CSP as JARVIS_VOICE_CSP
from dashboard_builder.repair_log import MAX_BODY_BYTES as REPAIR_LOG_MAX_BYTES, change_entries as change_repair_log, load_entries as load_repair_log
from dashboard_builder.infra_changes import infra_projection
from dashboard_builder.architecture import collect_architecture
from dashboard_builder.growth import EDIT_MAX_BODY_BYTES as GROWTH_EDIT_MAX_BYTES, NOTE_FILE as GROWTH_NOTE_FILE, NoteConflict, change_note, growth_projection
from dashboard_builder.service_status import normalize_payload, parse_launchctl_disabled, parse_launchctl_list, parse_launchctl_running
from dashboard_builder.department_campus import (
    CAMPUS_PROJECTS,
    DEPARTMENT_ZONES,
    build_department_campus_html,
    department_campus_projection,
)
from dashboard_builder.native_activity import ROUTE_CONTRACT as NATIVE_ROUTE_CONTRACT, validate_native_activity_checkpoint
from dashboard_builder.campus_archive import (
    MAX_BODY_BYTES as CAMPUS_ARCHIVE_MAX_BYTES,
    activity_counts as _activity_counts,
    apply_campus_archive,
    change_archive as change_campus_archive,
)

PORT = 7777
HOME = Path.home()
INDEX_PAGE = StaticFile(HOME / 'mac-mini-dashboard' / 'index.html')
ORCH_FILE = HOME / ".agent-bridge" / "orchestrator.json"
USAGE_FILE = HOME / ".agent-bridge" / "usage_snapshots.json"
BUILD_SCRIPT = HOME / "scripts" / "build-agent-dashboard.py"
SCRIPTS_DIR = HOME / "scripts"
LAUNCH_AGENTS_DIR = HOME / "Library" / "LaunchAgents"
GITHUB_TOKEN_FILE = HOME / ".agent-bridge" / "dashboard_github_token"
JARVIS_DASHBOARD_RUN_TOKEN_FILE = HOME / ".agent-bridge" / "dashboard_run_token"
MANAGER_DECISIONS_FILE = HOME / ".agent-bridge" / "command-center-decisions.jsonl"
PLATFORM_EDITS_FILE = HOME / ".agent-bridge" / "platform-edits.json"
PLATFORM_CARDS_FILE = HOME / ".agent-bridge" / "platform-cards.json"
MACHINE_LAYOUT_FILE = HOME / ".agent-bridge" / "machine-layout.json"
UI_PREFS_FILE = HOME / ".agent-bridge" / "ui-prefs.json"
GROWTH_EDITS_JOURNAL = HOME / ".agent-bridge" / "growth-edits.jsonl"
OWNER_TODO_FILE = HOME / ".agent-bridge" / "owner-todo.json"
# Claude Code permission mode on this Mac mini (Mark 2026-11-17): the site only drops a request into the
# inbox; claude_mode_switch.py under launchd checks the Access sign-in again and changes settings.json.
CLAUDE_MODE_DIR = HOME / ".claude-mode"
CLAUDE_MODE_STALE_SECONDS = 15 * 60
# Moscow route for .ru sites (Mark 2026-12-04): same inbox pattern, ru_vpn_switch.py runs ru-proxy on/off.
RU_VPN_DIR = HOME / ".ru-vpn"
# «Журнал починок» for the Медик on Техника (Mark 2026-11-02). Owner only.
REPAIR_LOG_FILE = HOME / ".agent-bridge" / "machine-repairs.json"
# Every Qwen switch from the page: request id, what was asked and how it ended (AGENTS.md §10 audit).
MACHINE_COMMAND_LOG = HOME / ".agent-bridge" / "machine-commands.jsonl"
# «Генеалогия»: Mark's family research, owner-only (dashboard_builder/genealogy.py).
GENEALOGY_FILE = HOME / ".agent-bridge" / "genealogy.json"
MEDIA_SCHEDULE_ROUTES = {"/api/media/factory/schedule" + ("" if lane == "instagram" else f"/{lane}"): lane
                         for lane in media_schedule_runtime.LANES}
MEDIA_LINKEDIN_ACTIONS = {
    "/api/media/linkedin/schedule": lambda body: media_linkedin.save_schedule(body),
    "/api/media/linkedin/settings": lambda body: media_linkedin.save_settings(body),
    "/api/media/linkedin/preview": lambda body: media_linkedin.preview(body),
    "/api/media/linkedin/rewrite": lambda body: media_linkedin.rewrite(body),
    "/api/media/linkedin/edit": lambda body: media_linkedin.edit(body),
    "/api/media/linkedin/send-batch": lambda body: media_linkedin.send_batch(body),
    "/api/media/linkedin/cancel": lambda body: media_linkedin.cancel(body),
    "/api/media/linkedin/restore": lambda body: media_linkedin.restore(body),
    "/api/media/linkedin/comment": lambda body: media_linkedin.comment_create(body),
    "/api/media/linkedin/comment-text": lambda body: media_linkedin.comment_text(body),
    "/api/media/linkedin/comment-rewrite": lambda body: media_linkedin.comment_rewrite(body),
    "/api/media/linkedin/comment-send": lambda body: media_linkedin.comment_send(body),
    "/api/media/linkedin/comment-close": lambda body: media_linkedin.comment_close(body),
    # Mark 2026-11-10: the daily digest per channel (Telegram / LinkedIn / X) in «Медиа».
    "/api/media/linkedin/digest-text": lambda body: media_linkedin.digest_text(body),
    "/api/media/linkedin/digest-decide": lambda body: media_linkedin.digest_decide(body),
}
CAMPUS_ARCHIVE_FILE = HOME / ".agent-bridge" / "campus-archive.json"
LIVE_SESSIONS_DIR = HOME / ".agent-bridge" / "live-sessions"
# Max's answers to waiting sessions (2026-12-28). Only this machine's sessions can be answered here.
LIVE_REPLIES_DIR = HOME / ".agent-bridge" / "live-replies"
LIVE_REPLY_MACHINE = os.environ.get("LIVE_REPLY_MACHINE", "mac-mini")
LIVE_REPLY_RUNNER = Path(__file__).resolve().parent / "live_session_reply.py"
AGENT_TASK_STATUS_FILE = HOME / ".agent-bridge" / "agent-tasks" / "status.json"
DAILY_WORK_DIR = HOME / ".agent-bridge" / "daily-work"
# «Итоги недели» (Mark 2026-11-07): the weekly digest history and «Собрать сводку сейчас».
WEEKLY_DIGEST_DIR = HOME / ".agent-bridge" / "weekly-digest"
WEEKLY_DIGEST_SCRIPT = Path(__file__).resolve().parent / "weekly_digest.py"
_WEEKLY_BUILD_LOCK = threading.Lock()


def _weekly_digest_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("weekly_digest_runtime", WEEKLY_DIGEST_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _weekly_payload(owner: bool) -> dict:
    weeks = weekly_reports.history(WEEKLY_DIGEST_DIR)
    if not owner:
        return {"ok": True, "owner_view": False, "count": len(weeks)}
    # Weeks saved before the plain-words story (Max 2026-12-08: no hours, no PR counts) get it from the same
    # digest code, with Claude's day lines for that week, so every week reads alike.
    def stale(week):
        return week.get("numbers") and (week.get("story") or {}).get("version", 1) < 2
    if any(stale(week) for week in weeks):
        try:
            module = _weekly_digest_module()
            for week in weeks:
                if stale(week):
                    week["story"] = module.saved_story(week)
        except Exception:
            traceback.print_exc(file=sys.stderr)
    return {"ok": True, "owner_view": True, "weeks": weeks,
            "inboxes": [str(path).replace(str(HOME), "~", 1) for path in weekly_reports.inbox_dirs()]}
AUTO_DEPLOY_STATE_FILE = HOME / ".agent-bridge" / "auto-deploy" / "state.json"
INFRA_CHANGES_DIR = HOME / ".agent-bridge" / "infra-changes"
MAC_CARE_DIR = HOME / ".agent-bridge" / "mac-care"
FRAME_HEALTH_FILE = HOME / ".agent-bridge" / "frame-health.json"
ENV_ROUTING_FILE = HOME / ".agent-bridge" / "env-routing.json"  # hq env_router.py, «Где сейчас работа»
OFFRYS_CI_ADMISSION_FILE = HOME / "mac-jobs" / "offrys-ci-admission.json"
JARVIS_PIPELINE_SCRIPT = SCRIPTS_DIR / "jarvis-agent-pipeline"
JARVIS_PIPELINE_REPORT_DIR = HOME / "Library" / "Logs" / "jarvis-agent-pipeline"
JARVIS_PIPELINE_LOG_FILE = HOME / "Library" / "Logs" / "dashboard-jarvis-pipeline-run.log"
JARVIS_REPO = HOME / "jarvis"
JARVIS_PYTHON = JARVIS_REPO / ".venv" / "bin" / "python"
JARVIS_VAULT_ROOT = Path(
    os.environ.get("JARVIS_VAULT_PATH", str(HOME / "jarvis-context-vault"))
).expanduser()
GITHUB_REPO = "pirajoke/agent-dashboard"
JARVIS_GITHUB_REPO = os.environ.get("JARVIS_GITHUB_REPO", "pirajoke/jarvis").strip()
GITHUB_ISSUES_CACHE_TTL_SECONDS = 120
HOMEBREW_CA_BUNDLE = Path("/opt/homebrew/etc/openssl@3/cert.pem")
BRIDGE_API_URL = os.environ.get("BRIDGE_API_URL", "http://127.0.0.1:8899").rstrip("/")
BRIDGE_API_TOKEN_FILE = Path(
    os.environ.get(
        "BRIDGE_API_TOKEN_FILE",
        str(HOME / "jarvis" / ".secrets" / "bridge_api_token"),
    )
).expanduser()
HEALTH_API_URL = os.environ.get("HEALTH_API_URL", "http://127.0.0.1:8880").rstrip("/")
AIR_HEALTH_API_URL = os.environ.get("AIR_HEALTH_API_URL", "http://100.118.34.14:8880").rstrip("/")
PRO_HEALTH_API_URL = os.environ.get("PRO_HEALTH_API_URL", "http://100.74.94.2:8880").rstrip("/")
PUBLIC_HOSTS = {"command.meshly.fr"}
# Behind Cloudflare Access the owner signs in once (a code to their Gmail or Google sign-in)
# instead of carrying the owner key in every browser. See dashboard_builder/cloudflare_access.py.
CLOUDFLARE_ACCESS_FILE = HOME / ".agent-bridge" / "cloudflare_access.json"


def _claude_mode_enqueue(mode: str, token: str) -> str:
    """Drop one request for claude_mode_switch.py; written aside and renamed so launchd never sees half a file."""
    inbox = CLAUDE_MODE_DIR / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    os.chmod(CLAUDE_MODE_DIR, 0o700)
    request_id = f"{int(time.time())}-{secrets.token_hex(6)}"
    payload = json.dumps({"id": request_id, "mode": mode, "requested_at": time.time(), "token": token})
    tmp = CLAUDE_MODE_DIR / f".request-{request_id}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(payload)
    os.replace(tmp, inbox / f"{request_id}.json")
    return request_id


def _claude_mode_view() -> dict:
    """What the switcher last saw, plus requests still waiting for it. Never the sign-in tokens."""
    try:
        state = json.loads((CLAUDE_MODE_DIR / "state.json").read_text())
    except (OSError, ValueError):
        state = None
    pending = []
    try:
        pending = sorted(path.stem for path in (CLAUDE_MODE_DIR / "inbox").glob("*.json"))
    except OSError:
        pass
    if not isinstance(state, dict):
        return {"schema": "claude_mode_v1", "mode": "unknown", "agent": "missing", "pending": pending, "recent": []}
    observed = state.get("observed_at")
    try:
        age = time.time() - datetime.fromisoformat(observed).timestamp()
    except (TypeError, ValueError):
        age = None
    agent = "ok" if age is not None and age <= CLAUDE_MODE_STALE_SECONDS else "stale"
    keep = ("schema", "mode", "default_mode", "skip_prompt", "observed_at", "changed_at", "changed_by", "last_request", "recent")
    return {**{key: state.get(key) for key in keep}, "agent": agent, "pending": pending}


def _ru_vpn_enqueue(action: str, token: str) -> str:
    """Drop one request for ru_vpn_switch.py, written aside and renamed like the Claude mode requests."""
    inbox = RU_VPN_DIR / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    os.chmod(RU_VPN_DIR, 0o700)
    request_id = f"{int(time.time())}-{secrets.token_hex(6)}"
    payload = json.dumps({"id": request_id, "action": action, "requested_at": time.time(), "token": token})
    tmp = RU_VPN_DIR / f".request-{request_id}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(payload)
    os.replace(tmp, inbox / f"{request_id}.json")
    return request_id


def _ru_vpn_view() -> dict:
    """The switcher's last observation plus waiting requests. Never the sign-in tokens."""
    try:
        state = json.loads((RU_VPN_DIR / "state.json").read_text())
    except (OSError, ValueError):
        state = None
    try:
        pending = sorted(path.stem for path in (RU_VPN_DIR / "inbox").glob("*.json"))
    except OSError:
        pending = []
    if not isinstance(state, dict):
        return {"schema": "ru_vpn_v1", "state": "unknown", "agent": "missing", "pending": pending, "recent": []}
    try:
        age = time.time() - datetime.fromisoformat(state.get("observed_at")).timestamp()
    except (TypeError, ValueError):
        age = None
    agent = "ok" if age is not None and age <= CLAUDE_MODE_STALE_SECONDS else "stale"
    keep = ("schema", "state", "services", "pac", "exit", "routes", "own_info", "observed_at", "last_ok_at", "last_request", "recent")
    return {**{key: state.get(key) for key in keep}, "agent": agent, "pending": pending}


def _owner_access_app(host: str):
    return configured_access_app(CLOUDFLARE_ACCESS_FILE) or discover_access_app(host)


OWNER_ACCESS = AccessGate(sorted(PUBLIC_HOSTS)[0], discover=_owner_access_app)
PUBLIC_API_PATHS = {
    "/api/health",
    "/api/system",
    "/api/projects",
    "/api/costs",
    "/api/services/detailed",
    "/api/all",
}
PUBLIC_LOCAL_PATHS = {
    "/api/local-services",
}
PUBLIC_BRIDGE_PATHS = {
    "/api/bridge/tasks",
    "/api/bridge/status",
    "/api/manager/events",
    "/api/manager/departments",
    "/api/work/daily",
    "/api/infra/changes",
    "/api/machines/care",
    "/api/frame/health",
    "/api/growth",
}
PUBLIC_FILE_PATHS = {
    "/",
    "/index.html",
    "/department-campus.html",
    "/agent-dashboard.html",
    "/legacy-dashboard.html",
    "/dashboard-assets/ai-town-32x32folk.png",
    "/dashboard-assets/pixel-verse-campus-bg.webp",
    "/dashboard-assets/three.module.min.js",
    # Phone home-screen app (Mark 2026-10-22): manifest and icons.
    "/dashboard-assets/manifest.json",
    "/dashboard-assets/icon-192.png",
    "/dashboard-assets/icon-512.png",
    "/dashboard-assets/apple-touch-icon.png",
    "/dashboard-assets/favicon-32.png",
    # Dot-matrix font for the «Трекшн» story (Mark 2026-11-05, «как Nothing OS»).
    "/dashboard-assets/doto-latin.woff2",
    # The paintings behind «Пульт» and «Агенты» (Hokusai, public domain).
    "/dashboard-assets/hokusai-great-wave.webp",
    "/dashboard-assets/hokusai-red-fuji.webp",
    "/favicon.ico",
    "/live-feed.json",
    "/scripts/live-feed.json",
}
JARVIS_PROJECTS = {
    "jarvis": HOME / "jarvis",
}
JARVIS_PING_ROLES = frozenset(
    {
        "coordinator",
        "researcher",
        "builder",
        "designer",
        "infrastructure",
        "vault",
        "analyst",
    }
)
JARVIS_PING_SAFE_STATES = frozenset({"checking", "working", "idle", "blocked", "failed"})
JARVIS_PING_TASK = (
    "Read-only ping: do not change files or run tools. Reply only with PONG and a short "
    "confirmation that the selected agent is available. After that, let the installed JARVIS "
    "runner inspect and start at most one already-approved task for this exact agent."
)
_JARVIS_PING_LOCK = threading.Lock()
_JARVIS_PING_PROCESS = None
_JARVIS_PING_RUNS: dict[str, str] = {}
SENSITIVE_SERVICE_FIELDS = {"config", "env_file", "env_vars", "log", "plist"}
JARVIS_STAGE_TO_BRIDGE_STATUS = {
    "jarvis:draft": "pending",
    "jarvis:approved": "pending",
    "jarvis:running": "running",
    "jarvis:done": "done",
    "jarvis:failed": "failed",
    "jarvis:cancelled": "cancelled",
}
_GITHUB_ISSUES_CACHE: dict[str, object] = {"loaded_at": 0.0, "items": []}
SECRET_TEXT_PATTERNS = [
    re.compile(r"sk-proj-[A-Za-z0-9_-]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{20,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\b(api[_ -]?key|token|secret|password|passwd|пароль|секрет)\s*[:=]\s*['\"]?[^'\"\s]{8,}",
        re.IGNORECASE,
    ),
]

# Services that the orchestrator toggle controls
MANAGED_SERVICES = [
    "com.pirajoke.light-linear-worker",
    "com.pirajoke.claude-linear-responder",
    "com.pirajoke.claude-autonomous-executor",
    "com.pirajoke.codex-linear-executor",
]

LOCAL_SERVICE_WATCH = [
    {"name": "tag-website", "kind": "launchd", "label": "com.pirajoke.tag-website"},
    {"name": "meshly-api", "kind": "launchd", "label": "com.pirajoke.meshly-api"},
    {"name": "cloudflared-m4", "kind": "launchd", "label": "com.pirajoke.cloudflared-m4"},
    {"name": "dashboard-rebuild", "kind": "launchd", "label": "com.pirajoke.dashboard-rebuild"},
    {"name": "generate-live-feed", "kind": "launchd", "label": "com.pirajoke.generate-live-feed"},
    {"name": "linear-bot", "kind": "launchd", "label": "com.pirajoke.linear-bot"},
    {"name": "max-context-bot", "kind": "launchd", "label": "com.pirajoke.max-context-bot"},
    {"name": "stock-content-bot", "kind": "launchd", "label": "com.pirajoke.stock-content-bot"},
    {"name": "handy-voice-router", "kind": "launchd", "label": "com.pirajoke.handy-voice-router"},
    {"name": "postgresql@16", "kind": "launchd", "label": "homebrew.mxcl.postgresql@16"},
    {"name": "next dev", "kind": "process", "match": "next dev"},
]


def _jarvis_ping_role(run_id: str) -> str | None:
    if not run_id:
        return None
    with _JARVIS_PING_LOCK:
        return _JARVIS_PING_RUNS.get(run_id)


def _jarvis_ping_process_running() -> bool:
    with _JARVIS_PING_LOCK:
        return _JARVIS_PING_PROCESS is not None and _JARVIS_PING_PROCESS.poll() is None


def _jarvis_ping_public_text(value: object, *, limit: int = 240) -> str | None:
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", value).strip()
    if (
        not text
        or len(text) > limit
        or any(ord(char) < 32 for char in text)
        or "/" in text
        or "\\" in text
    ):
        return None
    lowered = text.lower()
    private_markers = (
        "/users/",
        "/private/",
        "file://",
        "http://",
        "https://",
        "ghp_",
        "github_pat_",
        "prompt",
        "issue_body",
        "tool_output",
        "model_output",
        "credentials",
        "environment",
        "report_path",
        "project_dir",
        "bridge_task_id",
        "private_url",
        "traceback",
    )
    if any(marker in lowered for marker in private_markers):
        return None
    if re.search(r"\b(?:data|javascript|mailto|ssh|ftp|smb):", text, re.IGNORECASE):
        return None
    if re.search(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", text, re.IGNORECASE):
        return None
    if any(pattern.search(text) for pattern in SECRET_TEXT_PATTERNS):
        return None
    return text


def _jarvis_ping_issue_url(value: object, issue_number: object) -> str | None:
    if not isinstance(value, str) or isinstance(issue_number, bool) or not isinstance(issue_number, int):
        return None
    if issue_number < 1:
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or parsed.username
        or parsed.password
        or port is not None
    ):
        return None
    if parsed.query or parsed.fragment:
        return None
    match = re.fullmatch(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/([1-9][0-9]*)", parsed.path)
    if not match or int(match.group(1)) != issue_number:
        return None
    return value


def _jarvis_ping_failed_status(run_id: str, role: str, updated_at: str | None) -> dict:
    return {
        "run_id": run_id,
        "role": role,
        "state": "failed",
        "summary": "Не удалось получить безопасный статус агента.",
        "next_step": "Повторите проверку позже.",
        "auto_started": False,
        "updated_at": updated_at,
    }


def _jarvis_ping_report_status(
    report_path: Path,
    *,
    run_id: str,
    role: str,
    updated_at: str | None,
) -> dict:
    try:
        report_text = report_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return _jarvis_ping_failed_status(run_id, role, updated_at)

    section_marker = "\n## Agent status\n"
    if section_marker in report_text:
        agent_status_text = report_text.rsplit(section_marker, 1)[1]
        agent_status_text = agent_status_text.split("\n## ", 1)[0]
    elif not re.search(r"(?m)^##\s+", report_text):
        # Accept a standalone status document for backwards compatibility. Full
        # pipeline reports must use the dedicated final section so provider text
        # can never impersonate runner fields.
        agent_status_text = report_text
    else:
        agent_status_text = ""

    state = _pipeline_report_field(agent_status_text, "Agent state").lower()
    summary = _jarvis_ping_public_text(_pipeline_report_field(agent_status_text, "Agent summary"))
    next_step = _jarvis_ping_public_text(_pipeline_report_field(agent_status_text, "Agent next step"))
    auto_started_text = _pipeline_report_field(agent_status_text, "Agent auto-started").lower()
    if (
        state not in JARVIS_PING_SAFE_STATES
        or summary is None
        or next_step is None
        or auto_started_text not in {"true", "false"}
    ):
        if _jarvis_ping_process_running():
            return {
                "run_id": run_id,
                "role": role,
                "state": "checking",
                "summary": "Проверяем связь и одобренные задачи.",
                "next_step": "Дождитесь ответа агента.",
                "auto_started": False,
                "updated_at": updated_at,
            }
        return _jarvis_ping_failed_status(run_id, role, updated_at)

    auto_started = auto_started_text == "true"
    if auto_started and state != "working":
        return _jarvis_ping_failed_status(run_id, role, updated_at)

    payload = {
        "run_id": run_id,
        "role": role,
        "state": state,
        "summary": summary,
        "next_step": next_step,
        "auto_started": auto_started,
        "updated_at": updated_at,
    }
    issue_number_text = _pipeline_report_field(agent_status_text, "Agent issue number")
    issue_number = int(issue_number_text) if issue_number_text.isdigit() else None
    issue_url = _jarvis_ping_issue_url(
        _pipeline_report_field(agent_status_text, "Agent issue URL"), issue_number
    )
    if issue_url is not None and issue_number is not None:
        payload["issue_url"] = issue_url
        payload["issue_number"] = issue_number
    return payload


def _run_text(cmd: list[str], timeout: int = 5) -> str:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return ((result.stdout or "") + (result.stderr or "")).strip()
    except Exception:
        return ""


def _agent_auth_snapshot() -> dict:
    candidates = [
        "/opt/homebrew/bin/claude",
        "/usr/local/bin/claude",
        shutil.which("claude"),
    ]
    claude_cmd = next((cmd for cmd in candidates if cmd and Path(cmd).exists()), None)
    if not claude_cmd:
        return {
            "provider": "Claude",
            "available": False,
            "logged_in": False,
            "status": "missing",
            "message": "claude CLI not found on Mac Mini",
        }
    try:
        result = subprocess.run(
            [claude_cmd, "auth", "status"],
            capture_output=True,
            text=True,
            timeout=8,
        )
    except Exception as exc:
        return {
            "provider": "Claude",
            "available": True,
            "logged_in": False,
            "status": "error",
            "message": str(exc),
        }

    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()
    data = {}
    if stdout.startswith("{"):
        try:
            data = json.loads(stdout)
        except Exception:
            data = {}
    logged_in = data.get("loggedIn")
    status = "ok" if result.returncode == 0 and logged_in is True else "blocked"
    message = "Claude CLI is ready" if status == "ok" else "Run claude auth login on Mac Mini"
    return {
        "provider": "Claude",
        "available": True,
        "logged_in": bool(logged_in),
        "status": status,
        "auth_method": data.get("authMethod"),
        "api_provider": data.get("apiProvider"),
        "exit_code": result.returncode,
        "message": message,
        "stderr": stderr[:240],
    }


def _launchctl_disabled(uid: int) -> dict[str, bool]:
    raw = _run_text(["launchctl", "print-disabled", f"gui/{uid}"])
    flags = {}
    for line in raw.splitlines():
        match = re.search(r'"([^"]+)" => (enabled|disabled)', line)
        if match:
            flags[match.group(1)] = match.group(2) == "disabled"
    return flags


# launchd state for the Mac mini service list, read at most every few seconds.
LAUNCHD_STATE_TTL_SECONDS = 10
_LAUNCHD_STATE_LOCK = threading.Lock()
_LAUNCHD_STATE: dict[str, object] = {"read_at": 0.0, "loaded": {}, "disabled": None}


def _launchd_state() -> tuple[dict, set | None]:
    """Loaded jobs and switched-off labels; a failed read keeps the last answer launchctl gave."""
    with _LAUNCHD_STATE_LOCK:
        if time.monotonic() - float(_LAUNCHD_STATE["read_at"]) > LAUNCHD_STATE_TTL_SECONDS:
            uid = os.getuid()
            listing = _run_text(["launchctl", "list"], timeout=10)
            loaded = parse_launchctl_list(listing)
            disabled = parse_launchctl_disabled(_run_text(["launchctl", "print-disabled", f"gui/{uid}"]))
            if loaded:
                _LAUNCHD_STATE["loaded"] = loaded
                _LAUNCHD_STATE["running"] = parse_launchctl_running(listing)
            if disabled is not None:
                _LAUNCHD_STATE["disabled"] = disabled
            _LAUNCHD_STATE["read_at"] = time.monotonic()
        disabled = _LAUNCHD_STATE["disabled"]
        return dict(_LAUNCHD_STATE["loaded"]), (set(disabled) if disabled is not None else None)


def _mini_services_payload(data, *, include_unlisted: bool = False):
    """Keep only real problems in the Mac mini service list (see dashboard_builder.service_status).

    Running jobs missing from the registry are added for the owner only: their names come straight
    from launchd labels, which may name a private project or client.
    """
    loaded, disabled = _launchd_state()
    if not loaded or disabled is None:
        return data  # launchctl has not answered yet: show the health API as it is
    running = set()
    if include_unlisted:
        with _LAUNCHD_STATE_LOCK:
            running = set(_LAUNCHD_STATE.get("running") or ())
    return normalize_payload(data, loaded=loaded, disabled=disabled, running=running)


def _local_service_snapshot() -> dict:
    uid = os.getuid()
    disabled_flags = _launchctl_disabled(uid)
    process_table = _run_text(["ps", "-axo", "pid=,command="], timeout=10)

    items = []
    enabled_count = 0
    running_count = 0
    launchd_total = 0

    for spec in LOCAL_SERVICE_WATCH:
        if spec["kind"] == "launchd":
            launchd_total += 1
            label = spec["label"]
            disabled = disabled_flags.get(label, False)
            raw = _run_text(["launchctl", "print", f"gui/{uid}/{label}"])
            loaded = bool(raw) and "could not find service" not in raw.lower() and "not found in domain" not in raw.lower()

            state_match = re.search(r"state = ([^\n]+)", raw)
            active_match = re.search(r"active count = (\d+)", raw)
            state = state_match.group(1).strip() if state_match else ("not loaded" if not loaded else "loaded")
            active_count = int(active_match.group(1)) if active_match else 0
            running = loaded and ("running" in state.lower() or active_count > 0)

            if disabled:
                status = "disabled"
                detail = "launchd disabled"
            elif running:
                status = "running"
                detail = f"launchd {state.lower()}"
            else:
                status = "enabled"
                detail = "launchd loaded" if loaded else "launchd waiting"

            if not disabled:
                enabled_count += 1
        else:
            matches = []
            for line in process_table.splitlines():
                if spec["match"] in line and "grep" not in line and "egrep" not in line:
                    pid = line.strip().split(None, 1)[0]
                    matches.append(pid)
            running = bool(matches)
            status = "running" if running else "stopped"
            detail = f"{len(matches)} proc" if running else "manual process"
            disabled = None

        if running:
            running_count += 1

        items.append(
            {
                "name": spec["name"],
                "kind": spec["kind"],
                "status": status,
                "detail": detail,
                "enabled": None if spec["kind"] == "process" else (not disabled),
                "running": running,
            }
        )

    return {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "enabled_count": enabled_count,
        "launchd_total": launchd_total,
        "running_count": running_count,
        "total": len(items),
        "items": items,
    }


def _bridge_request(method: str, path: str, payload: dict | None = None) -> dict:
    if method == "GET" and payload is None:
        return json.loads(json.dumps(BRIDGE_READ_CACHE.get(path, lambda: _bridge_request_live(method, path))))
    BRIDGE_READ_CACHE.clear()
    return _bridge_request_live(method, path, payload)


def _bridge_request_live(method: str, path: str, payload: dict | None = None) -> dict:
    data = None
    headers = {"Content-Type": "application/json"}
    token = _bridge_api_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(f"{BRIDGE_API_URL}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
    except http.client.HTTPException as error:
        # A reply cut off midway is a lost connection for every caller.
        raise ConnectionError(f"reply cut off: {type(error).__name__}") from error
    return json.loads(raw) if raw else {}


def _bridge_api_token() -> str:
    try:
        info = BRIDGE_API_TOKEN_FILE.lstat()
    except FileNotFoundError:
        return ""
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise RuntimeError("Bridge API token file must be an owner-only regular file")
    token = BRIDGE_API_TOKEN_FILE.read_text(encoding="utf-8").strip()
    if len(token) < 32:
        raise RuntimeError("Bridge API token file is empty or too short")
    return token


def _github_read_token() -> str:
    for name in ("JARVIS_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
        token = os.environ.get(name, "").strip()
        if token:
            return token
    if GITHUB_TOKEN_FILE.exists():
        token = GITHUB_TOKEN_FILE.read_text().strip()
        if token:
            return token
    try:
        result = subprocess.run(
            ("/usr/bin/git", "credential", "fill"),
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0:
        return ""
    credentials = {}
    for line in result.stdout.splitlines():
        key, separator, value = line.partition("=")
        if separator:
            credentials[key.strip()] = value.strip()
    return credentials.get("password", "")


def _github_task_issues(*, force: bool = False) -> list[dict]:
    """Return recent JARVIS task issues without relying on launchd shell credentials."""
    now = time.monotonic()
    loaded_at = float(_GITHUB_ISSUES_CACHE.get("loaded_at") or 0.0)
    cached = _GITHUB_ISSUES_CACHE.get("items")
    if not force and isinstance(cached, list) and cached and now - loaded_at < GITHUB_ISSUES_CACHE_TTL_SECONDS:
        return list(cached)

    query = urlencode(
        {
            "state": "all",
            "labels": "ai-task",
            "sort": "updated",
            "direction": "desc",
            "per_page": "100",
        }
    )
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "jarvis-command-center",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = _github_read_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        f"https://api.github.com/repos/{JARVIS_GITHUB_REPO}/issues?{query}",
        method="GET",
        headers=headers,
    )
    ca_file = os.environ.get("SSL_CERT_FILE", "").strip()
    if not ca_file and HOMEBREW_CA_BUNDLE.exists():
        ca_file = str(HOMEBREW_CA_BUNDLE)
    ssl_context = ssl.create_default_context(cafile=ca_file or None)
    try:
        with urllib.request.urlopen(req, timeout=10, context=ssl_context) as resp:
            raw = resp.read().decode("utf-8")
        payload = json.loads(raw) if raw else []
    except Exception:
        if isinstance(cached, list) and cached:
            return list(cached)
        raise
    issues = [item for item in payload if isinstance(item, dict) and "pull_request" not in item]
    _GITHUB_ISSUES_CACHE["loaded_at"] = now
    _GITHUB_ISSUES_CACHE["items"] = issues
    return list(issues)


def _github_issue_labels(issue: dict) -> set[str]:
    labels: set[str] = set()
    for label in issue.get("labels") or []:
        if isinstance(label, dict):
            value = label.get("name")
        else:
            value = label
        if value:
            labels.add(str(value))
    return labels


def _github_issue_stage(issue: dict) -> str:
    labels = _github_issue_labels(issue)
    for stage in JARVIS_STAGE_TO_BRIDGE_STATUS:
        if stage in labels:
            return stage
    return ""


def _normalized_bridge_status(value) -> str:
    status = str(value or "").strip().lower()
    if status in {"claimed", "in_progress", "working"}:
        return "running"
    return status


def _timestamp_age_seconds(value: str | None) -> int | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - parsed).total_seconds()))
    except (TypeError, ValueError):
        return None


def _bridge_task_issue_ref(task: dict) -> tuple[str, int] | None:
    metadata = task.get("metadata")
    if not isinstance(metadata, dict):
        return None
    repo = str(metadata.get("github_repo") or "").strip()
    try:
        issue_number = int(metadata.get("github_issue_number") or 0)
    except (TypeError, ValueError):
        return None
    if not repo or issue_number <= 0:
        return None
    return repo, issue_number


def _github_bridge_reconciliation(issues: list[dict], bridge_tasks: list[dict]) -> dict:
    issue_map = {
        (JARVIS_GITHUB_REPO, int(issue.get("number") or 0)): issue
        for issue in issues
        if int(issue.get("number") or 0) > 0
    }
    latest_tasks: dict[tuple[str, int], dict] = {}
    for task in bridge_tasks:
        if not isinstance(task, dict):
            continue
        ref = _bridge_task_issue_ref(task)
        if not ref or ref[0] != JARVIS_GITHUB_REPO:
            continue
        previous = latest_tasks.get(ref)
        current_time = str(task.get("updated_at") or task.get("completed_at") or task.get("created_at") or "")
        previous_time = str(
            (previous or {}).get("updated_at")
            or (previous or {}).get("completed_at")
            or (previous or {}).get("created_at")
            or ""
        )
        if previous is None or current_time >= previous_time:
            latest_tasks[ref] = task

    mismatches = []
    checked = 0
    for ref, task in sorted(latest_tasks.items(), key=lambda item: item[0][1], reverse=True):
        issue = issue_map.get(ref)
        bridge_status = _normalized_bridge_status(task.get("status"))
        if issue is None:
            mismatches.append(
                {
                    "issue_number": ref[1],
                    "github_url": f"https://github.com/{ref[0]}/issues/{ref[1]}",
                    "github_status": "missing",
                    "bridge_status": bridge_status or "unknown",
                    "reason": "github_issue_missing",
                }
            )
            continue
        stage = _github_issue_stage(issue)
        expected = JARVIS_STAGE_TO_BRIDGE_STATUS.get(stage)
        if expected is None:
            continue
        checked += 1
        if bridge_status != expected:
            mismatches.append(
                {
                    "issue_number": ref[1],
                    "github_url": issue.get("html_url") or f"https://github.com/{ref[0]}/issues/{ref[1]}",
                    "github_status": expected,
                    "bridge_status": bridge_status or "unknown",
                    "reason": "status_mismatch",
                }
            )
    return {
        "checked_count": checked,
        "mismatch_count": len(mismatches),
        "status": "ok" if not mismatches else "degraded",
        "mismatches": mismatches[:20],
    }


def _dashboard_run_token(*, create_if_missing: bool = True) -> str:
    token = os.environ.get("DASHBOARD_RUN_TOKEN", "").strip()
    if token:
        return token
    if not create_if_missing:
        try:
            return JARVIS_DASHBOARD_RUN_TOKEN_FILE.read_text().strip()
        except FileNotFoundError:
            return ""
    JARVIS_DASHBOARD_RUN_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not JARVIS_DASHBOARD_RUN_TOKEN_FILE.exists() or not JARVIS_DASHBOARD_RUN_TOKEN_FILE.read_text().strip():
        JARVIS_DASHBOARD_RUN_TOKEN_FILE.write_text(secrets.token_urlsafe(24) + "\n")
        JARVIS_DASHBOARD_RUN_TOKEN_FILE.chmod(0o600)
    return JARVIS_DASHBOARD_RUN_TOKEN_FILE.read_text().strip()


def _parse_pipeline_status(report_text: str) -> str:
    match = re.search(r"(?im)^-\s*Status:\s*([a-z_ -]+)\s*$", report_text)
    if match:
        status = match.group(1).strip().lower().replace(" ", "_")
        return status
    if "\n## Self-Healing\n" in report_text:
        return "self_healing"
    if re.search(r"(?m)^ROLE_FAILED=", report_text):
        return "failed"
    if "\n## Tester\n" in report_text:
        return "tester_running"
    if "\n## Builder\n" in report_text:
        return "builder_running"
    if "\n## Supervisor\n" in report_text:
        return "supervisor_running"
    return "starting"


def _pipeline_report_field(report_text: str, field: str) -> str:
    match = re.search(rf"(?im)^-\s*{re.escape(field)}:\s*(.+?)\s*$", report_text)
    return match.group(1).strip() if match else ""


def _compact_report_text(value: str, limit: int = 720) -> str:
    value = (value or "").strip()
    value = re.sub(r"(?m)^\s*---\s*$\n?", "", value).strip()
    value = re.sub(r"\n{3,}", "\n\n", value)
    if len(value) <= limit:
        return value
    return value[: limit - 3].rstrip() + "..."


def _pipeline_sections(report_text: str) -> dict:
    sections = {}
    pipeline_titles = {"Supervisor", "Builder", "Tester", "Provider Fallback", "Self-Healing", "Result"}
    matches = [
        match
        for match in re.finditer(r"(?m)^##\s+(.+?)\s*$", report_text)
        if match.group(1).strip() in pipeline_titles
    ]
    for idx, match in enumerate(matches):
        title = match.group(1).strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(report_text)
        sections[title] = _compact_report_text(report_text[start:end])
    return sections


def _pipeline_steps(status: str, sections: dict) -> list[dict]:
    status = (status or "waiting").lower()
    roles = [
        ("supervisor", "Supervisor", "turns request into acceptance criteria"),
        ("builder", "Builder", "implements scoped work or returns exact handoff"),
        ("tester", "Tester", "checks request vs result and evidence"),
    ]
    steps = []
    for key, title, default_detail in roles:
        if title in sections:
            state = "done"
            detail = _compact_report_text(sections[title], 220)
        else:
            state = "pending"
            detail = default_detail
        steps.append({"role": key, "label": title, "state": state, "detail": detail})

    if status == "starting":
        steps[0]["state"] = "working"
    elif status == "supervisor_running":
        steps[0]["state"] = "working"
    elif status == "builder_running":
        steps[0]["state"] = "done"
        steps[1]["state"] = "working"
    elif status == "tester_running":
        steps[0]["state"] = "done"
        steps[1]["state"] = "done"
        steps[2]["state"] = "working"
    elif status == "self_healing":
        for step in steps:
            if "ROLE_FAILED=" in sections.get(step["label"], ""):
                step["state"] = "working"
            elif step["label"] in sections:
                step["state"] = "done"
    elif status == "done":
        for step in steps:
            step["state"] = "done"
    elif status == "needs_input":
        steps[0]["state"] = "done"
        steps[1]["state"] = "pending"
        steps[2]["state"] = "pending"
    elif status in {"blocked_usage_limit", "blocked_auth"}:
        failed_role = ""
        for title, text in sections.items():
            role_match = re.search(r"(?m)^ROLE_FAILED=([a-z_-]+)", text)
            if role_match:
                failed_role = role_match.group(1).lower()
                break
        for step in steps:
            if step["role"] == failed_role:
                step["state"] = "failed"
            elif step["label"] in sections:
                step["state"] = "done"
    elif status == "needs_approval":
        for step in steps:
            if "NEEDS_APPROVAL" in sections.get(step["label"], ""):
                step["state"] = "failed"
            elif step["label"] in sections:
                step["state"] = "done"
            else:
                step["state"] = "pending"
    elif status == "failed":
        failed_role = ""
        for title, text in sections.items():
            role_match = re.search(r"(?m)^ROLE_FAILED=([a-z_-]+)", text)
            if role_match:
                failed_role = role_match.group(1).lower()
                break
        if failed_role:
            for step in steps:
                if step["role"] == failed_role:
                    step["state"] = "failed"
                elif step["state"] == "pending":
                    step["state"] = "pending"
            return steps
        failed = False
        for step in steps:
            if step["state"] != "done" and not failed:
                step["state"] = "failed"
                failed = True

    if status == "done":
        for step in steps:
            if "NEEDS_APPROVAL" in step.get("detail", ""):
                step["detail"] = (
                    "Final result is done. Earlier approval text in this report was superseded by "
                    "the completed route; open Details and evidence for the raw report."
                )

    return steps


def _estimate_tokens_from_text(value: str) -> int:
    """Rough visible-token estimate from report text; provider billing can be higher."""
    text = value or ""
    if not text.strip():
        return 0
    return max(1, (len(text) + 3) // 4)


def _pipeline_usage_estimate(report_text: str, sections: dict, fallback_budget: str = "normal") -> dict:
    budget = (_pipeline_report_field(report_text, "Budget") or fallback_budget or "normal").strip().lower()
    envelopes = {
        "cheap": {"label": "Cheap", "range": "5k-30k", "upper": 30000, "note": "short status/planning, no broad search"},
        "normal": {"label": "Normal", "range": "20k-80k", "upper": 80000, "note": "scoped work with checks"},
        "deep": {"label": "Deep", "range": "80k-300k+", "upper": 300000, "note": "broader context and verification"},
    }
    envelope = envelopes.get(budget, envelopes["normal"])
    role_tokens = {
        role.lower(): _estimate_tokens_from_text(sections.get(role, ""))
        for role in ("Supervisor", "Builder", "Tester")
    }
    visible_tokens = _estimate_tokens_from_text(report_text)
    role_calls = sum(1 for role in ("Supervisor", "Builder", "Tester") if role in sections)
    extra_calls = sum(1 for title in ("Provider Fallback", "Self-Healing") if title in sections)
    pressure = 0
    if envelope["upper"]:
        pressure = min(100, round((visible_tokens / envelope["upper"]) * 100))
    return {
        "budget": budget,
        "budget_label": envelope["label"],
        "budget_range": envelope["range"],
        "budget_note": envelope["note"],
        "visible_tokens": visible_tokens,
        "role_tokens": role_tokens,
        "role_calls": role_calls,
        "extra_calls": extra_calls,
        "pressure_percent": pressure,
        "confidence": "rough",
        "basis": "visible_report_chars",
        "disclaimer": "Estimate is based on visible report/output text only; actual provider billing may be higher because prompts and hidden context are not exposed.",
    }


def _pipeline_result_summary(status: str, sections: dict, report_text: str) -> str:
    result = sections.get("Result", "")
    for field in ("Detail", "Summary", "Result", "Next"):
        value = _pipeline_report_field(result, field) or _pipeline_report_field(report_text, field)
        if value:
            return _compact_report_text(value, 360)

    if result:
        cleaned = re.sub(r"(?im)^-\s*Status:\s*.+$", "", result).strip()
        cleaned = re.sub(r"(?im)^-\s*Completed:\s*.+$", "", cleaned).strip()
        if cleaned:
            return _compact_report_text(cleaned, 360)

    status = (status or "waiting").lower()
    fallback_by_status = {
        "done": "Задача завершена. Детали проверки сохранены в report.",
        "failed": "Pipeline упал. Открой details: там указан агент, ошибка и следующий шаг.",
        "needs_input": "Supervisor ждёт более конкретную задачу для Builder.",
        "needs_approval": "Нужно подтверждение или перезапуск с разрешённой approval policy.",
        "blocked_usage_limit": "Запуск остановлен лимитом provider.",
        "blocked_auth": "Запуск остановлен из-за авторизации provider.",
        "blocked_secret": "Запуск остановлен защитой от передачи секретов.",
        "self_healing": "Pipeline пытается сам исправить предыдущий сбой.",
    }
    if status in fallback_by_status:
        return fallback_by_status[status]

    for title in ("Tester", "Builder", "Supervisor", "Self-Healing"):
        if sections.get(title):
            return _compact_report_text(sections[title], 360)
    return "Отчёт ещё собирается."


def _pipeline_report_payload(report_path: Path, include_tail: bool = False) -> dict:
    report_text = report_path.read_text(encoding="utf-8", errors="replace")
    safe_report_text = _redact_sensitive_text(report_text)
    lines = safe_report_text.splitlines()
    status = _parse_pipeline_status(safe_report_text)
    sections = _pipeline_sections(safe_report_text)
    stat = report_path.stat()
    project_dir = _pipeline_report_field(safe_report_text, "Project")
    payload = {
        "exists": True,
        "run_id": report_path.stem,
        "status": status,
        "report_path": str(report_path),
        "project_dir": project_dir,
        "project": Path(project_dir).name if project_dir else None,
        "provider": _pipeline_report_field(safe_report_text, "Provider mode"),
        "budget": _pipeline_report_field(safe_report_text, "Budget") or "normal",
        "task": _pipeline_report_field(safe_report_text, "Task"),
        "route": _pipeline_report_field(safe_report_text, "Route"),
        "model": _pipeline_report_field(safe_report_text, "Model"),
        "sections": sections,
        "result_summary": _pipeline_result_summary(status, sections, safe_report_text),
        "usage_estimate": _pipeline_usage_estimate(safe_report_text, sections),
        "steps": _pipeline_steps(status, sections),
        "updated_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bytes": stat.st_size,
    }
    if include_tail:
        payload["report_tail"] = "\n".join(lines[-80:])
    return payload


# Max 2026-12-09 «очень долго грузится»: the page asks the Mac mini health list several times while it opens,
# and each answer walks every launchd job. Reads share one answer for a few seconds; any action clears it.
HEALTH_READ_CACHE = ShortCache(8)
BRIDGE_READ_CACHE = ShortCache(4)


def _health_request(method: str, path: str, payload: dict | None = None) -> dict:
    if method == "GET" and payload is None:
        return json.loads(json.dumps(HEALTH_READ_CACHE.get(path, lambda: _health_request_live(method, path))))
    HEALTH_READ_CACHE.clear()
    return _health_request_live(method, path, payload)


def _health_request_live(method: str, path: str, payload: dict | None = None) -> dict:
    data = None
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(f"{HEALTH_API_URL}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
    except http.client.HTTPException as error:
        # A reply cut off midway is a lost connection for every caller.
        raise ConnectionError(f"reply cut off: {type(error).__name__}") from error
    return json.loads(raw) if raw else {}


# After a laptop fails to answer, GET reads fail fast for a while instead of
# holding a server thread for the full timeout on every dashboard refresh.
REMOTE_HEALTH_COOLDOWN_SECONDS = 20
# A laptop's /api/all lists every launchd job and can take several seconds,
# so one slow answer must not count as "offline" (Mark 2026-10-26, «Нет связи» on the MacBook Pro).
REMOTE_HEALTH_TIMEOUT_SECONDS = 12
_remote_health_down_until: dict[str, float] = {}


def _remote_health_request(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    if method == "GET" and time.monotonic() < _remote_health_down_until.get(base_url, 0.0):
        raise ConnectionError("machine unreachable, retrying shortly")
    data = None
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=REMOTE_HEALTH_TIMEOUT_SECONDS) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError:
        _remote_health_down_until.pop(base_url, None)
        raise
    except (OSError, http.client.HTTPException) as error:
        if method == "GET":
            _remote_health_down_until[base_url] = time.monotonic() + REMOTE_HEALTH_COOLDOWN_SECONDS
        if isinstance(error, http.client.HTTPException):
            raise ConnectionError(f"reply cut off: {type(error).__name__}") from error
        raise
    _remote_health_down_until.pop(base_url, None)
    return json.loads(raw) if raw else {}


def _air_health_request(method: str, path: str, payload: dict | None = None) -> dict:
    return _remote_health_request(AIR_HEALTH_API_URL, method, path, payload)


def _pro_health_request(method: str, path: str, payload: dict | None = None) -> dict:
    return _remote_health_request(PRO_HEALTH_API_URL, method, path, payload)


MACHINE_FIX_TARGETS = {"mini": _health_request, "air": _air_health_request, "pro": _pro_health_request}
MACHINE_FIX_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


def _audit_machine_command(request_id: str, machine: str, command: str, outcome: str, **extra) -> None:
    """Append one line to the owner-only command log; a log that cannot be written never blocks the command."""
    entry = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "request_id": request_id,
             "machine": machine, "command": command, "outcome": outcome, **extra}
    try:
        MACHINE_COMMAND_LOG.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(MACHINE_COMMAND_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _air_proxy_path(path: str) -> str | None:
    if path.startswith("/api/air/"):
        return "/api/" + path[len("/api/air/"):]
    return None


def _pro_proxy_path(path: str) -> str | None:
    if path.startswith("/api/pro/"):
        return "/api/" + path[len("/api/pro/"):]
    return None


def _public_service(service: dict) -> dict:
    return {k: v for k, v in service.items() if k not in SENSITIVE_SERVICE_FIELDS}


def _public_dashboard_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        return data
    cleaned = dict(data)
    for key in ("services", "services_detailed"):
        if isinstance(cleaned.get(key), list):
            cleaned[key] = [
                _public_service(item) if isinstance(item, dict) else item
                for item in cleaned[key]
            ]
    return cleaned


def _clip_public_text(value, limit: int = 280) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        try:
            value = json.dumps(value, ensure_ascii=False)
        except Exception:
            value = str(value)
    value = _redact_sensitive_text(value)
    value = re.sub(r"\s+", " ", value).strip()
    if "authentication_error" in value.lower():
        return "authentication_error: credentials are invalid, expired, or unavailable."
    return value[:limit]


def _redact_sensitive_text(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        try:
            value = json.dumps(value, ensure_ascii=False)
        except Exception:
            value = str(value)
    for pattern in SECRET_TEXT_PATTERNS:
        value = pattern.sub("[REDACTED_SECRET]", value)
    return value


def _public_bridge_task(task: dict) -> dict:
    return {
        "status": task.get("status"),
        "agent_role": task.get("agent_role"),
        "created_at": task.get("created_at"),
        "claimed_at": task.get("claimed_at"),
        "completed_at": task.get("completed_at"),
        "updated_at": task.get("updated_at"),
        "detail_access": "owner_required",
    }


def _public_bridge_counts(counts: dict) -> dict:
    allowed_statuses = {"pending", "running", "done", "failed", "cancelled"}
    return {
        key: value
        for key, value in counts.items()
        if key in allowed_statuses and isinstance(value, int) and not isinstance(value, bool)
    }


def _public_bridge_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"privacy": "anonymous_summary"}
    tasks = data.get("tasks")
    if isinstance(tasks, list):
        return {
            "tasks": [
                _public_bridge_task(task)
                for task in tasks[:12]
                if isinstance(task, dict)
            ],
            "privacy": "anonymous_summary",
        }
    if isinstance(tasks, dict):
        return {
            "status": "ok" if data.get("status") == "ok" else "degraded",
            "tasks": _public_bridge_counts(tasks),
            "privacy": "anonymous_summary",
        }
    return {"privacy": "anonymous_summary"}


def _manager_metadata(item: dict) -> dict:
    raw = item.get("metadata") if isinstance(item, dict) else None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


_ALLOWED_MANAGER_SOURCE_MARKERS = {"mainmanager"}


def _manager_event_metadata(task: dict) -> tuple[str, dict]:
    # source_agent is the only producer marker; punctuation/case are normalized.
    candidates = [_manager_metadata(task)]
    messages = task.get("messages") if isinstance(task.get("messages"), list) else []
    candidates.extend(
        _manager_metadata(message)
        for message in reversed(messages)
        if isinstance(message, dict)
    )
    for metadata in candidates:
        event_type = str(metadata.get("event") or "").strip().lower()
        raw_source_agent = metadata.get("source_agent")
        if not isinstance(raw_source_agent, str):
            continue
        source_agent = re.sub(
            r"[^a-z0-9]+",
            "",
            raw_source_agent.lower(),
        )
        if (
            event_type in {"handoff", "status"}
            and source_agent in _ALLOWED_MANAGER_SOURCE_MARKERS
        ):
            return event_type, metadata
    return "", {}


def _manager_event_candidate(task: dict) -> dict:
    event_type, event_metadata = _manager_event_metadata(task)
    safe_metadata = {}
    if "next_safe_step" in event_metadata:
        safe_metadata["next_safe_step"] = event_metadata.get("next_safe_step")
    return {
        "event_type": event_type,
        "project": task.get("project") or event_metadata.get("project"),
        "status": task.get("status"),
        "updated_at": (
            task.get("updated_at")
            or task.get("completed_at")
            or task.get("claimed_at")
            or task.get("created_at")
        ),
        "metadata": safe_metadata,
    }


def _manager_event_payload(data: dict, *, now: datetime | None = None) -> dict:
    current = now or datetime.now(timezone.utc)
    idle = project_manager_event(None, now=current)
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        return idle
    tasks = [task for task in data["tasks"] if isinstance(task, dict)]
    tasks.sort(
        key=lambda task: str(
            task.get("updated_at")
            or task.get("completed_at")
            or task.get("claimed_at")
            or task.get("created_at")
            or ""
        ),
        reverse=True,
    )
    for task in tasks:
        projected = project_manager_event(_manager_event_candidate(task), now=current)
        if projected["active"]:
            return projected
    return idle


def _department_snapshot_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _department_campus_state(state: str, *, now: datetime) -> dict:
    payload = department_campus_projection([], now=now)
    payload["state"] = state
    return payload


_CAMPUS_BRIDGE_PROJECTS = {
    record["project"]: record
    for record in CAMPUS_PROJECTS
}
_ALLOWED_CAMPUS_BRIDGE_ROLES = frozenset(
    {"SUPERVISOR", "TESTER", "SUPERVISOR_BUILDER_TESTER"}
    | {record["agent_id"] for record in CAMPUS_PROJECTS}
)
_BRIDGE_CAMPUS_STATUSES = {
    "pending": "queued",
    "running": "active",
    "done": "done",
    "failed": "failed",
    "blocked": "waiting",
    "waiting": "waiting",
    "needs_input": "waiting",
    "needs_approval": "waiting",
}


def _campus_bridge_identity(value: object, *, separator: str) -> str | None:
    if not isinstance(value, str):
        return None
    identity = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,119}", identity):
        return None
    return re.sub(r"[ _-]+", separator, identity).upper()


def _campus_bridge_timestamp(task: dict, status: str) -> object:
    if status in {"blocked", "waiting", "needs_input", "needs_approval"}:
        return task.get("updated_at") or task.get("claimed_at") or task.get("created_at")
    if status in {"done", "failed"}:
        return (
            task.get("completed_at")
            or task.get("claimed_at")
            or task.get("created_at")
        )
    if status == "running":
        return task.get("claimed_at") or task.get("created_at")
    return task.get("created_at")


def _campus_bridge_event(task: dict) -> dict | None:
    """Adapt only canonical Bridge identity and lifecycle fields."""
    source_role = _campus_bridge_identity(task.get("agent_role"), separator="_")
    if source_role not in _ALLOWED_CAMPUS_BRIDGE_ROLES:
        return None
    project_id = _campus_bridge_identity(task.get("project"), separator=" ")
    project = _CAMPUS_BRIDGE_PROJECTS.get(project_id)
    if project is None:
        return None
    bridge_status = task.get("status")
    if not isinstance(bridge_status, str):
        return None
    bridge_status = _normalized_bridge_status(bridge_status)
    campus_status = _BRIDGE_CAMPUS_STATUSES.get(bridge_status)
    if campus_status is None:
        return None
    task_id = task.get("id")
    if not isinstance(task_id, str):
        return None
    zone = DEPARTMENT_ZONES[project["department_id"]]
    event = {
        "event_id": task_id,
        "task_id": task_id,
        "department_id": project["department_id"],
        "department_label": zone["label"],
        "project": project["project"],
        "agent_id": project["agent_id"],
        "role": zone["roles"][0],
        "status": campus_status,
        "updated_at": _campus_bridge_timestamp(task, bridge_status),
        "next_step": "",
        "evidence_count": 0,
        "ephemeral": True,
        "zone_id": zone["zone_id"],
    }
    metadata = _manager_metadata(task)
    event["work_summary"] = metadata.get("objective")
    event["github_repo"] = metadata.get("github_repo")
    event["github_issue_number"] = metadata.get("github_issue_number")
    event["github_issue_url"] = metadata.get("github_issue_url")
    return event


_MANAGER_SNAPSHOT_FRESH_SECONDS = 30 * 60
_HEARTBEAT_ENTRYPOINT = "bridge.status_event"


def _is_heartbeat_snapshot(metadata: dict) -> bool:
    """Tokenless publisher heartbeats arrive through Bridge /api/status-event."""
    return metadata.get("entrypoint") == _HEARTBEAT_ENTRYPOINT and metadata.get("executable") is False


def _manager_snapshot_candidates(data: object, *, now: datetime) -> tuple[list[dict], bool]:
    """Return bounded manager snapshot envelopes without exposing task bodies."""
    tasks = data.get("tasks") if isinstance(data, dict) else None
    candidates: list[dict] = []
    malformed = False
    for index, task in enumerate(tasks if isinstance(tasks, list) else []):
        if not isinstance(task, dict):
            continue
        metadata = _manager_metadata(task)
        event_marker = str(metadata.get("event") or "").strip().lower()
        source_agent = metadata.get("source_agent")
        if not isinstance(source_agent, str):
            continue
        source_marker = re.sub(r"[^a-z0-9]+", "", source_agent.lower())
        if event_marker not in {"handoff", "status"} or source_marker != "mainmanager":
            continue
        pixel_events = metadata.get("pixel_events")
        if not isinstance(pixel_events, list):
            malformed = True
            continue
        updated = _department_snapshot_time(
            task.get("updated_at")
            or task.get("completed_at")
            or task.get("claimed_at")
            or task.get("created_at")
        )
        if updated is None or updated > now:
            continue
        queue_updated = _department_snapshot_time(metadata.get("queue_updated_at"))
        if queue_updated is not None and queue_updated > now:
            queue_updated = None
        candidates.append({
            "index": index,
            "updated": updated,
            "events": pixel_events,
            "queue_updated": queue_updated,
            "heartbeat": _is_heartbeat_snapshot(metadata),
            "fresh": (now - updated).total_seconds() <= _MANAGER_SNAPSHOT_FRESH_SECONDS,
            "native_activity": metadata.get("native_activity"),
            "has_native_activity": "native_activity" in metadata,
            "work_counts": metadata.get("work_counts"),
            "has_work_counts": "work_counts" in metadata,
        })
    return candidates, malformed


def _select_manager_snapshot(data: object, *, now: datetime) -> tuple[dict | None, bool]:
    """Return (newest usable MAIN MANAGER task snapshot, saw malformed input).

    A fresh handoff/status snapshot written by MAIN MANAGER itself is richer
    (it can carry decision options), so it wins over newer publisher
    heartbeats. Execution evidence is selected independently below so a
    handoff cannot hide a newer native activity checkpoint.
    """
    candidates, malformed = _manager_snapshot_candidates(data, now=now)
    if not candidates:
        return None, malformed
    handoffs = [item for item in candidates if not item["heartbeat"] and item["fresh"]]
    chosen = max(handoffs or candidates, key=lambda item: item["updated"])
    return chosen, malformed


def _empty_activity_counts() -> dict[str, int]:
    return {
        "enabled": 0,
        "running": 0,
        "idle": 0,
        "waiting": 0,
        "blocked": 0,
        "done": 0,
        "unavailable": 0,
        "turn_completed": 0,
    }


def _campus_route_ids() -> set[str]:
    return {route[0] for route in NATIVE_ROUTE_CONTRACT}


def _native_activity_declarations(data: object) -> list[dict]:
    tasks = data.get("tasks") if isinstance(data, dict) else None
    declarations: list[dict] = []
    for index, task in enumerate(tasks if isinstance(tasks, list) else []):
        if not isinstance(task, dict):
            continue
        metadata = _manager_metadata(task)
        source_agent = metadata.get("source_agent")
        event_marker = str(metadata.get("event") or "").strip().lower()
        if (
            not isinstance(source_agent, str)
            or re.sub(r"[^a-z0-9]+", "", source_agent.lower()) != "mainmanager"
            or event_marker not in {"handoff", "status"}
            or "native_activity" not in metadata
        ):
            continue
        declarations.append({
            "index": index,
            "updated": _department_snapshot_time(
                task.get("updated_at")
                or task.get("completed_at")
                or task.get("claimed_at")
                or task.get("created_at")
            ),
            "checkpoint": metadata.get("native_activity"),
        })
    return declarations


def _native_activity_projection(data: object, *, now: datetime) -> tuple[list[dict], dict, bool]:
    declarations = _native_activity_declarations(data)
    if not declarations:
        return [], _empty_activity_counts(), False
    orderable = [declaration for declaration in declarations if declaration["updated"] is not None]
    if not orderable:
        return [], _empty_activity_counts(), True

    newest_time = max(declaration["updated"] for declaration in orderable)
    newest = [declaration for declaration in orderable if declaration["updated"] == newest_time]
    if newest_time > now or (now - newest_time).total_seconds() > _MANAGER_SNAPSHOT_FRESH_SECONDS:
        return [], _empty_activity_counts(), True
    newest_validated: list[tuple[datetime, dict]] = []
    for declaration in newest:
        checkpoint = validate_native_activity_checkpoint(declaration["checkpoint"], now=now)
        observed_at = _department_snapshot_time(checkpoint.get("observed_at")) if checkpoint else None
        if checkpoint is None or observed_at is None or observed_at > declaration["updated"]:
            return [], _empty_activity_counts(), True
        newest_validated.append((observed_at, checkpoint))
    if not newest_validated:
        return [], _empty_activity_counts(), True

    valid: list[tuple[datetime, dict]] = []
    for declaration in orderable:
        updated = declaration["updated"]
        if updated > now or (now - updated).total_seconds() > _MANAGER_SNAPSHOT_FRESH_SECONDS:
            continue
        checkpoint = validate_native_activity_checkpoint(declaration["checkpoint"], now=now)
        if checkpoint is None:
            continue
        observed_at = _department_snapshot_time(checkpoint.get("observed_at"))
        if observed_at is None or observed_at > updated:
            continue
        valid.append((observed_at, checkpoint))
    if not valid:
        return [], _empty_activity_counts(), True
    checkpoint = max(valid, key=lambda item: item[0])[1]
    agents = checkpoint["agents"]
    return agents, _activity_counts(agents), True


def _manager_work_counts(data: object, *, now: datetime) -> dict[str, int]:
    candidates, _ = _manager_snapshot_candidates(data, now=now)
    valid: list[tuple[datetime, dict[str, int]]] = []
    expected = {"executable_queued", "owner_gate", "stop_notice"}
    for candidate in candidates:
        counts = candidate.get("work_counts")
        if (
            candidate["fresh"]
            and isinstance(counts, dict)
            and set(counts) == expected
            and all(type(value) is int and value >= 0 for value in counts.values())
        ):
            valid.append((candidate["updated"], dict(counts)))
    return max(valid, key=lambda item: item[0])[1] if valid else {}


def _with_manager_activity(payload: dict, data: object, *, now: datetime) -> dict:
    agents, activity_counts, native_declared = _native_activity_projection(data, now=now)
    candidates, _ = _manager_snapshot_candidates(data, now=now)
    work_counts = _manager_work_counts(data, now=now)
    work_counts_declared = any(candidate["has_work_counts"] for candidate in candidates)
    if native_declared:
        payload["agents"] = agents
        payload["activity_counts"] = activity_counts
        payload["owner_gates"] = [
            dict(event)
            for event in payload.get("events", [])
            if isinstance(event, dict) and event.get("needs_mark") is True
        ]
    if work_counts or work_counts_declared:
        payload["work_counts"] = work_counts
    return payload


def _snapshot_event_age_limit(snapshot: dict) -> int | None:
    # Heartbeat events keep the queue item's own (stable) update time; the
    # heartbeat itself proves they are current, so only the snapshot age counts.
    return None if snapshot["heartbeat"] else _MANAGER_SNAPSHOT_FRESH_SECONDS


def _department_campus_payload(
    data: object,
    *,
    now: datetime | None = None,
    owner_view: bool = False,
) -> dict:
    """Project a verified manager snapshot or safe canonical Bridge tasks."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        return _with_manager_activity(
            department_campus_projection(None, now=current, owner_view=owner_view),
            data,
            now=current,
        )

    snapshot, malformed_verified_snapshot = _select_manager_snapshot(data, now=current)
    if snapshot is None:
        if malformed_verified_snapshot:
            return _with_manager_activity(
                department_campus_projection(None, now=current, owner_view=owner_view),
                data,
                now=current,
            )
        events = [
            event
            for task in data["tasks"]
            if isinstance(task, dict)
            for event in [_campus_bridge_event(task)]
            if event is not None
        ]
        return _with_manager_activity(
            department_campus_projection(
                events,
                now=current,
                max_tasks=3,
                owner_view=owner_view,
            ),
            data,
            now=current,
        )

    if not snapshot["fresh"]:
        payload = _department_campus_state("stale", now=current)
    else:
        payload = department_campus_projection(
            snapshot["events"],
            now=current,
            max_tasks=3,
            owner_view=owner_view,
            max_event_age_seconds=_snapshot_event_age_limit(snapshot),
        )
    if snapshot["queue_updated"] is not None:
        payload["queue_updated_at"] = snapshot["queue_updated"].isoformat().replace("+00:00", "Z")
    return _with_manager_activity(payload, data, now=current)


def _manager_decision_snapshot(data: object, *, now: datetime) -> tuple[list, int | None] | None:
    """Use the same snapshot as the campus, including all blockers."""
    snapshot, _ = _select_manager_snapshot(data, now=now)
    if snapshot is None:
        return None
    if not snapshot["fresh"]:
        return [], _MANAGER_SNAPSHOT_FRESH_SECONDS
    return snapshot["events"][:100], _snapshot_event_age_limit(snapshot)


def _manager_decision_proposals(events: list) -> dict:
    proposals = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        task_id, event_id = event.get("task_id"), event.get("event_id")
        timestamp = _department_snapshot_time(event.get("updated_at"))
        if isinstance(task_id, str) and isinstance(event_id, str) and timestamp:
            key = (task_id, event_id, timestamp.isoformat().replace("+00:00", "Z"))
            proposals.setdefault(key, event.get("decision"))
    return proposals


def _manager_decisions_payload(data: object, *, owner: bool, records: list, now: datetime | None = None) -> dict:
    current = now or datetime.now(timezone.utc)
    campus = _department_campus_payload(data, now=current, owner_view=owner)
    snapshot = _manager_decision_snapshot(data, now=current) if owner else ([], _MANAGER_SNAPSHOT_FRESH_SECONDS)
    if snapshot is None:
        tasks = data.get('tasks') if isinstance(data, dict) else None
        events = [event for task in tasks if isinstance(task, dict)
                  for event in [_campus_bridge_event(task)] if event is not None][:100] if isinstance(tasks, list) else []
        age_limit = _MANAGER_SNAPSHOT_FRESH_SECONDS
    else:
        events, age_limit = snapshot
    latest = {}
    for event in events:
        for validated in department_campus_projection([event], now=current, max_tasks=1, owner_view=owner, max_event_age_seconds=age_limit)['events']:
            previous = latest.get(validated['task_id'])
            if previous is None or _department_snapshot_time(validated['updated_at']) > _department_snapshot_time(previous['updated_at']):
                latest[validated['task_id']] = validated
    waiting = [event for event in latest.values() if event['status'] == 'waiting']
    waiting.sort(key=lambda event: _department_snapshot_time(event['updated_at']), reverse=True)
    proposals = _manager_decision_proposals(events) if owner else {}
    return decision_projection(campus, proposals, records, owner=owner, waiting_events=waiting)


def _runtime_asset_block(filename: str, start_marker: str, end_marker: str) -> str:
    asset_path = Path(__file__).resolve().parent / "dashboard-assets" / filename
    source = asset_path.read_text(encoding="utf-8")
    start = source.index(start_marker)
    end = source.index(end_marker, start + len(start_marker))
    return source[start:end].strip()


_ARCHITECTURE_CACHE: dict = {}
_ARCHITECTURE_LOCK = threading.Lock()


def _assistant_runner(system: str, prompt: str) -> str:
    """One «Спросить» answer from the Claude Code CLI on this Mac: no tools, no MCP, like the day summaries."""
    import daily_work_summarizer as summarizer  # Next to this file in ~/scripts (deploy_to_scripts.sh copies it).
    cli = summarizer.find_cli(os.environ.get("CC_ASSISTANT_CLAUDE"))
    if not cli:
        raise RuntimeError("claude_not_found")
    model = os.environ.get("CC_ASSISTANT_MODEL", "claude-sonnet-5-5")
    return summarizer.call_claude(cli, model, system, prompt, summarizer.DEFAULT_OUT / summarizer.WORKDIR_NAME)


CC_ASSISTANT = cc_assistant.Assistant(_assistant_runner)


def _digest_bridge_tasks() -> dict:
    return _bridge_request("GET", "/api/tasks?limit=24&include_messages=1")


def _digest_watchers() -> list:
    return cc_digest.watchers_from_page(INDEX_PAGE.path.read_text(encoding="utf-8"))


def _assistant_digest_sources() -> list:
    """Вкладки для «Спросить» (Max 2026-12-16): те же функции, что отдают вкладки владельцу, в порядке пользы.
    Словарь — части одного раздела: они читаются параллельно, и упавшая часть не опустошает раздел."""
    registry = JARVIS_VAULT_ROOT / "35-Systems" / "PORTFOLIO-REGISTRY.json"
    S = cc_digest.Source
    return [
        S("work", "Сегодня", dict(
            today=today_view.overview,
            work=lambda: work_projection(DAILY_WORK_DIR, days=7, selected=None, owner=True, project=None,
                                         edition=False, calendar=False)), cc_digest.render_today),
        S("money", "Деньги", money_view.overview, cc_digest.render_money),
        S("tasks", "Задачи", dict(
            cards=lambda: PersonalBoard().list(include_done=False),
            calls=lambda: call_tasks_projection(call_tasks_dir(HOME), owner=True)), cc_digest.render_tasks),
        S("agents", "Агенты", dict(
            live=lambda: live_sessions_projection(LIVE_SESSIONS_DIR),
            board=lambda: work_board.projection(LIVE_SESSIONS_DIR, DAILY_WORK_DIR, owner=True)), cc_digest.render_agents),
        S("decisions", "Выборы и история агентов", lambda: _manager_decisions_payload(
            _digest_bridge_tasks(), owner=True, records=DecisionJournal(MANAGER_DECISIONS_FILE).read()),
          cc_digest.render_decisions),
        S("machines", "Техника", dict(
            mini=lambda: _health_request("GET", "/api/all"),
            air=lambda: _air_health_request("GET", "/api/all"),
            pro=lambda: _pro_health_request("GET", "/api/all"),
            care=lambda: care_projection(MAC_CARE_DIR, "mac-mini", owner=True),
            frame=lambda: frame_health_projection(FRAME_HEALTH_FILE, owner=True)), cc_digest.render_machines),
        S("context", "Встречи и контекст", lambda: orange_audio_projection(orange_audio_path(HOME), owner=True),
          cc_digest.render_context),
        S("weekly", "Итоги недели", lambda: _weekly_payload(True), cc_digest.render_weekly),
        S("growth", "Точки роста и итерации", dict(
            growth=lambda: growth_projection(GROWTH_NOTE_FILE, DAILY_WORK_DIR, owner=True),
            iterations=iterations_view.overview), cc_digest.render_growth),
        S("telephony", "SIM-карты", telephony_view.overview, cc_digest.render_telephony),
        S("platforms", "Платформы", lambda: owner_projects_projection(registry, owner=True), cc_digest.render_platforms),
        S("documents", "Документы", lambda: docxx_projection(docxx_state_path(HOME), owner=True), cc_digest.render_documents),
        # Контент-завод сюда не входит: вкладка читает его базу через open_db, а он пишет (ревью #367, круг 2).
        S("media", "Медиа", dict(linkedin=media_linkedin.overview, personal=media_personal.overview),
          cc_digest.render_media),
        S("rules", "Настройки и правила", dict(
            rules=lambda: rules_library.projection(HOME, owner=True), claude_mode=_claude_mode_view,
            ru_vpn=_ru_vpn_view), cc_digest.render_rules),
        S("watchers", "Кто за чем следит", _digest_watchers, cc_digest.render_watchers),
    ]


# Сводку и «Архитектуру» для «Спросить» собирает один фоновый поток (старт в __main__), вопрос их не ждёт.
CC_DIGEST = cc_digest.Digest(_assistant_digest_sources, extras={"architecture": lambda: _architecture_payload()})


def _assistant_prompt(request: dict, now: str) -> str:
    """Подсказка для «Спросить» из последней готовой сводки (ревью #367, круг 2): ничего не читает и не ждёт."""
    return cc_assistant.build_prompt(request, CC_DIGEST.extra("architecture"), now, CC_DIGEST.text(),
                                     CC_DIGEST.extra_note("architecture"))


def _call_chat_runner(system: str, prompt: str, model: str) -> str:
    """One «Спросить по звонку» answer: the same Claude Code CLI call as «Спросить», with the routed model."""
    import daily_work_summarizer as summarizer  # Next to this file in ~/scripts (deploy_to_scripts.sh copies it).
    cli = summarizer.find_cli(os.environ.get("CC_ASSISTANT_CLAUDE"))
    if not cli:
        raise RuntimeError("claude_not_found")
    return summarizer.call_claude(cli, model, system, prompt, summarizer.DEFAULT_OUT / summarizer.WORKDIR_NAME)


CALL_CHAT = call_chat.CallChat(_call_chat_runner, lambda: call_chat.chats_dir(HOME))
# Резюме голосового разговора с Jarvis (HQ#811): законченный разговор → резюме тем же Claude CLI → экран /voice и Telegram.
VOICE_SUMMARIES = jarvis_voice_summary.Summaries(_call_chat_runner)
if 'unittest' not in sys.modules:  # тесты импортируют сервер: никаких вызовов модели и отправок в Telegram
    jarvis_voice_history.ENDED_HOOK = VOICE_SUMMARIES.start
    # Резюме, которые прервал прошлый рестарт (автодеплой), дособираются в фоне (ревью #388).
    threading.Thread(target=VOICE_SUMMARIES.recover, daemon=True).start()


def _architecture_payload() -> dict:
    # Anonymous visitors may open the tab too: one projection per 20 seconds is enough.
    with _ARCHITECTURE_LOCK:
        cached = _ARCHITECTURE_CACHE.get("payload")
        if cached and time.monotonic() - _ARCHITECTURE_CACHE["at"] < 20:
            return cached
        try:
            payload = _architecture_build()
        except Exception:
            payload = {"schema": "command_center_architecture_v1", "available": False}
        _ARCHITECTURE_CACHE.update(payload=payload, at=time.monotonic())
        return payload


def _architecture_build() -> dict:
    now = datetime.now(timezone.utc)
    try:
        tasks = _bridge_request("GET", "/api/tasks?limit=24&include_messages=1")
        campus = _department_campus_payload(tasks)
    except Exception:
        tasks, campus = None, None
    return collect_architecture(
        home=HOME,
        campus=campus,
        bridge_tasks=tasks,
        launchctl_raw=_run_text(["launchctl", "list"], timeout=5) or None,
        now=now,
    )


def _department_campus_document() -> str:
    campus_css = _runtime_asset_block(
        "style.css",
        "/* ── Pixel Verse Department Boulevard ── */",
        "/* ── Agent Theater v2: AI Town-inspired town map ── */",
    )
    campus_script = _runtime_asset_block(
        "script.js",
        "// ── Department Campus ──",
        "// ── End Department Campus ──",
    )
    campus_scene_script = _runtime_asset_block(
        "script.js",
        "// ── Campus 3D Scene ──",
        "// ── End Campus 3D Scene ──",
    )
    return f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Кампус отделов</title>
<script>
// The same light or dark choice as the rest of Command Center (one key, per browser).
try {{ if (localStorage.getItem('command-center.theme.v3') === 'dark') document.documentElement.dataset.theme = 'dark'; }} catch (error) {{}}
window.addEventListener('storage', event => {{
  if (event.key === 'command-center.theme.v3') document.documentElement.dataset.theme = event.newValue === 'dark' ? 'dark' : 'light';
}});
// Command Center tells the campus its theme directly when they are on different origins.
window.addEventListener('message', event => {{
  if (event.source !== window.parent || event.data?.type !== 'cc-theme') return;
  if (event.data.theme === 'dark' || event.data.theme === 'light') document.documentElement.dataset.theme = event.data.theme;
}});
</script>
<style>
:root {{ color-scheme: light; }}
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; min-height: 100%; background: #09090b; color: #f2f0ea; }}
body {{ font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }}
button {{ font: inherit; }}
.section {{ margin: 0; }}
.section-head {{ display: flex; align-items: center; gap: 0.6rem; padding: 0.8rem; }}
.section-dot {{ width: 6px; height: 6px; border-radius: 50%; flex: 0 0 auto; }}
.section-title {{ color: #f2f0ea; font-size: 0.72rem; font-weight: 800; letter-spacing: 0.08em; text-transform: uppercase; }}
.section-count {{ color: #d3d0ca; font: 0.58rem ui-monospace, SFMono-Regular, Menlo, monospace; }}
{campus_css}
</style>
</head>
<body>
{build_department_campus_html()}
<script>{campus_script}</script>
<script>{campus_scene_script}</script>
</body>
</html>
"""


def _context_catalog_path() -> Path:
    """One private location shared by the owner API and static-serving denylist."""
    return Path(os.environ.get(
        'COMMAND_CENTER_CONTEXT_CATALOG',
        str(HOME / '.agent-bridge' / 'context-library' / 'catalog.json'),
    ))


class Handler(http.server.SimpleHTTPRequestHandler):
    def _host_name(self) -> str:
        return self.headers.get("Host", "").split(":", 1)[0].lower()

    def _is_public_request(self) -> bool:
        return self._host_name() in PUBLIC_HOSTS

    def _cors_origin(self) -> str:
        if self._is_public_request():
            return f"https://{self._host_name()}"
        return "*"

    def _read_json_body(self, max_bytes: int = 4096) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        if length > max_bytes:
            raise ValueError(f"request body too large; max {max_bytes} bytes")
        return json.loads(self.rfile.read(length)) if length else {}

    def _cloudflare_access_owner(self) -> bool:
        """Signed in through Cloudflare Access: its login policy lets only the owner through."""
        token = self.headers.get("Cf-Access-Jwt-Assertion", "").strip()
        if not token:
            return False
        if getattr(self, "command", "").upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            # The Access cookie also rides on requests other sites start; writes must come from this page.
            if self.headers.get("Origin", "") not in {f"https://{host}" for host in PUBLIC_HOSTS}:
                return False
        return OWNER_ACCESS.owner_email(token) is not None

    def _dashboard_run_authorized(self) -> bool:
        if not self._is_public_request():
            return True
        if self._cloudflare_access_owner():
            return True
        write_method = getattr(self, "command", "").upper() in {
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
        }
        expected = _dashboard_run_token(create_if_missing=write_method)
        provided = self.headers.get("X-Dashboard-Run-Token", "").strip()
        return (
            bool(expected)
            and bool(provided)
            and secrets.compare_digest(provided, expected)
        )

    def _require_dashboard_run_auth(self) -> bool:
        if self._dashboard_run_authorized():
            return True
        self._json_response(
            401,
            {
                "error": "dashboard_run_token_required",
                "message": "Public task launch is locked by dashboard token.",
            },
        )
        return False

    def _redirect_legacy_dashboard(self) -> None:
        self.send_response(302)
        self.send_header("Location", "/?tab=agents&v=pixel-agents")
        self.end_headers()

    def _serve_docxx_info_page(self, path: str, *, head: bool = False) -> bool:
        """Serve fixed information only; never map this namespace to a filesystem."""
        body = DOCXX_INFO_PAGES.get(path)
        if body is None:
            if path == '/jarvis-docxx' or path.startswith('/jarvis-docxx/'):
                self.send_error(404)
                return True
            return False
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'public, max-age=300')
        self.send_header('Content-Security-Policy', DOCXX_INFO_CSP)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.end_headers()
        if not head:
            self.wfile.write(body)
        return True

    def _serve_call_page(self) -> None:
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(CALL_PAGE)))
        self.send_header('Content-Security-Policy', CALL_CSP)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(CALL_PAGE)

    def _handle_call_chat_ask(self) -> None:
        # «Спросить по звонку» (Max 2026-12-16, #374): owner only; the model only answers.
        body = self._platform_owner_body(call_chat.MAX_BODY_BYTES)
        if body is None:
            return
        try:
            request = call_chat.parse_request(body)
            now = datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')
            prompt, live = call_chat.prompt_for(
                request, meetings=orange_meetings(orange_audio_path(HOME)), live=call_chat.read_live(call_chat.live_dir(HOME)),
                calls=call_chat.load_tasks(call_chat.tasks_dir(HOME)), chats=call_chat.chats_dir(HOME), now=now)
            job = CALL_CHAT.ask(request, prompt, live)
        except ValueError:
            self._json_response(400, {'error': 'invalid_question'})
        except LookupError:
            self._json_response(404, {'error': 'not_found'})
        except call_chat.ChatBusy:
            self._json_response(429, {'error': 'busy'})
        except OSError:
            self._json_response(503, {'error': 'chat_unavailable'})
        else:
            self._json_response(202, job)

    def _handle_call_chat_task(self) -> None:
        # «→ задача»: one line in call-tasks/adds.jsonl; call_tasks.py on this Mac writes it into the CRM card.
        body = self._platform_owner_body(4096)
        if body is None:
            return
        try:
            task = call_chat.parse_task(body)
            folder = call_chat.tasks_dir(HOME)
            card = call_chat.card_for(call_chat.load_tasks(folder), task['meeting']) if task.get('meeting') else None
            call_chat.queue_task(folder, task, card)
        except ValueError:
            self._json_response(400, {'error': 'invalid_task'})
        except OSError:
            self._json_response(503, {'error': 'tasks_unavailable'})
        else:
            self._json_response(200, {'queued': True, 'card': bool(card)})

    def _serve_jarvis_voice_page(self) -> None:
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(JARVIS_VOICE_PAGE)))
        self.send_header('Content-Security-Policy', JARVIS_VOICE_CSP)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Permissions-Policy', 'microphone=(self), camera=(self), display-capture=(self)')
        self.end_headers()
        self.wfile.write(JARVIS_VOICE_PAGE)

    def translate_path(self, path):
        clean_path = urlsplit(path).path
        if clean_path == '/agent-dashboard.html' or clean_path == '/legacy-dashboard.html':
            return str(HOME / 'agent-dashboard.html')
        if clean_path == '/live-feed.json' or clean_path == '/scripts/live-feed.json':
            return str(HOME / 'scripts' / 'live-feed.json')
        if clean_path == '/' or clean_path == '/index.html':
            return str(HOME / 'mac-mini-dashboard' / 'index.html')
        return str(HOME / clean_path.lstrip('/'))

    def send_head(self):
        # Static serving must not bypass the token-gated decision endpoints,
        # including through a private Host, HEAD request or filesystem alias.
        try:
            translated = Path(self.translate_path(self.path))
            target = translated.resolve()
            targets = [Path(os.path.abspath(translated)), target]
            if target.is_dir():
                # SimpleHTTPRequestHandler selects these implicit index files in
                # this order. Check the effective file as well as the directory.
                for name in ("index.html", "index.htm"):
                    candidate = target / name
                    if candidate.is_file():
                        targets.append(candidate.resolve())
                        break
            private_state = (HOME / '.agent-bridge').resolve()
            # Claude mode requests carry an Access sign-in; settings.json is agent configuration (2026-11-17).
            claude_private = ((HOME / '.claude-mode').resolve(), (HOME / '.claude').resolve(), RU_VPN_DIR.resolve())
            private_files = {MANAGER_DECISIONS_FILE.resolve(),
                             (JARVIS_VAULT_ROOT / "35-Systems" / "PORTFOLIO-REGISTRY.json").resolve()}
            # A configured factory database can live outside the normal private state directory.
            factory_dir = media_factory.default_db_path().parent
            preview_manifest = factory_dir / "editorial-previews.json"
            carousel_dir = factory_dir / "instagram-carousels"
            channel_manifest = factory_dir / media_channel_directory.FILENAME
            private_files.update({Path(os.path.abspath(channel_manifest)), channel_manifest.resolve()})
            private_files.update({Path(os.path.abspath(preview_manifest)), preview_manifest.resolve()})
            carousel_roots = {Path(os.path.abspath(carousel_dir)), carousel_dir.resolve()}
            context_catalog = _context_catalog_path()
            # The entire state directory includes manifests and pending intent
            # payloads. Protect its configured and resolved locations even when
            # an operator overrides the default or requests an implicit index.
            context_roots = {context_catalog.parent.resolve(), context_catalog.resolve().parent,
                             docxx_state_path(HOME).resolve()}
            # APFS ignores letter case and resolve() keeps the request's spelling: /.CLAUDE-MODE is
            # the same folder as /.claude-mode, so compare case-folded paths.
            def _fold(value):
                return Path(str(value).casefold())
            roots = [_fold(root) for root in (private_state, *claude_private, *context_roots, *carousel_roots)]
            files = {_fold(item) for item in private_files}
            channel_parents = {_fold(Path(os.path.abspath(factory_dir))), _fold(factory_dir.resolve())}
            protected = any(
                _fold(path) in files or any(_fold(path).is_relative_to(root) for root in roots)
                or (_fold(path.parent) in channel_parents
                    and path.name.casefold().startswith(media_channel_directory.PRIVATE_PREFIX))
                for path in targets
            )
        except (OSError, ValueError, RuntimeError):
            self.send_error(403, 'Forbidden')
            return None
        if protected:
            self.send_error(403, 'Forbidden')
            return None
        return super().send_head()

    def do_POST(self):
        parsed = urlsplit(self.path)
        if parsed.path == '/api/kanban':
            payload = self._platform_owner_body(8192)
            if payload is None:
                return
            try:
                if not isinstance(payload, dict):
                    raise ValueError('Нужен объект задачи')
                board = PersonalBoard()
                result = board.apply(payload['action'], payload)
            except BoardConflict as exc:
                self._json_response(409, {'error': str(exc)})
            except (KeyError, TypeError, ValueError):
                self._json_response(400, {'error': 'Проверь поля задачи и даты'})
            except (OSError, RuntimeError, subprocess.SubprocessError, sqlite3.Error):
                self._json_response(503, {'error': 'Не удалось подтвердить результат. Обнови доску.'})
            else:
                # A board answered from a copy that is being refreshed: the page asks again in a moment.
                self._json_response(200, result, {'X-Board-Stale': '1'} if board.stale else None)
            return
        if parsed.path == '/api/jarvis-voice/live':
            # SDP offer → GPT-Live answer through the local Jarvis backend (the OpenAI key stays on the Mac mini).
            body = self._platform_owner_body(jarvis_voice.SDP_MAX + 2048)
            if body is None:
                return
            try:
                self._json_response(200, jarvis_voice.create_live_session(body.get('sdp')))
            except ValueError:
                self._json_response(400, {'error': 'invalid_sdp'})
            except jarvis_voice.Unavailable as error:
                self._json_response(503, {'error': 'jarvis_voice_unavailable', 'reason': str(error)[:120]})
            return
        if parsed.path == '/api/jarvis-voice/ask':
            # What Max said → one Jarvis turn (voice-session rights); the page polls GET ?id= for the answer.
            body = self._platform_owner_body(jarvis_voice.TEXT_MAX * 4 + jarvis_voice.CONTEXT_MAX * 4 + 512)
            if body is None:
                return
            if 'cancel_job' in body:
                job_id = body['cancel_job']
                if not isinstance(job_id, str) or not jarvis_voice_history.valid_id(job_id):
                    self._json_response(400, {'error': 'invalid_job'})
                    return
                self._json_response(200, {'requested': jarvis_voice.jobs().cancel_job(job_id)})
                return
            call = body.get('voice_call')
            if 'voice_call' in body or 'cancel_call' in body:
                if not isinstance(call, str) or not jarvis_voice_history.valid_id(call):
                    self._json_response(400, {'error': 'invalid_voice_call'})
                    return
                if body.get('cancel_call') is True:
                    jarvis_voice.jobs().cancel_call(call)
                    self._json_response(200, {'requested': True})
                    return
            # A chat (HQ#839): Jarvis gets that chat's own session and its saved turns as context, so an old chat
            # continued after a closed tab or from another Mac remembers what was said.
            conv = body.get('conv') or None
            if conv is not None and not jarvis_voice_history.valid_id(conv):
                self._json_response(400, {'error': 'invalid_conv'})
                return
            try:
                context = jarvis_voice_history.context_for(conv, body.get('context') or '', jarvis_voice.CONTEXT_MAX,
                                                           ask=str(body.get('text') or ''))
                opts = {'managed': True} if conv and body.get('background') is True else {}
                job_id = jarvis_voice.jobs().start(body.get('text'), context, conv=conv, call=call, **opts)
                self._json_response(200, {'id': job_id})
            except ValueError as exc:
                self._json_response(400, {'error': 'call_stopped' if str(exc) == 'call_stopped' else 'empty_text'})
            return
        if parsed.path == '/api/jarvis-voice/usage':
            # How long a voice talk lasts (the page reports every 30 s and at the end) → the «💸 Расходы» card.
            body = self._platform_owner_body(512)
            if body is None:
                return
            try:
                self._json_response(200, jarvis_voice_usage.record(
                    body.get('session_id'), body.get('seconds'), source=str(body.get('source') or 'page'),
                    device=jarvis_voice_usage.device_of(self.headers.get('User-Agent', '')),
                    talk=body.get('talk'), video_seconds=body.get('video_seconds')))
            except ValueError as error:
                self._json_response(400, {'error': str(error)})
            return
        if parsed.path == '/api/jarvis-voice/history':
            # The talk's turns (every few seconds and at the end) → history in the panel menu + a corp-crm record.
            body = self._platform_owner_body(jarvis_voice_history.MAX_BODY)
            if body is None:
                return
            try:
                saved = jarvis_voice_history.save(
                    body.get('id'), body.get('turns'), start=body.get('from') or 0, ended=bool(body.get('ended')),
                    device=jarvis_voice_usage.device_of(self.headers.get('User-Agent', '')))
                self._json_response(200 if saved.get('ok') else (410 if saved.get('error') == 'deleted' else 409), saved)
            except ValueError as error:
                self._json_response(400, {'error': str(error)})
            except OSError:
                self._json_response(503, {'error': 'history_unwritable'})
            return
        if parsed.path == '/api/jarvis-voice/history/delete':
            # Remove a chat from the list (HQ#839): the file moves to conversations/deleted/, the CRM copy stays.
            body = self._platform_owner_body(256)
            if body is None:
                return
            try:
                gone = jarvis_voice_history.delete(body.get('id'))
                self._json_response(200 if gone else 404, {'deleted': gone})
            except ValueError:
                self._json_response(400, {'error': 'invalid_id'})
            except OSError:
                self._json_response(503, {'error': 'history_unwritable'})
            return
        if parsed.path == '/api/jarvis-voice/reset':
            if self._platform_owner_body(256) is None:
                return
            jarvis_voice.jobs().bridge.reset()
            self._json_response(200, {'state': 'reset'})
            return
        if parsed.path == '/api/call-tasks':
            # A tick on a task from a call: one line in marks.jsonl; call_tasks.py on this Mac writes it into the
            # CRM card and the Jarvis day plan. Same owner guard as the other owner writes.
            body = self._platform_owner_body(2048)
            if body is None:
                return
            try:
                self._json_response(200, {'state': 'saved', **call_task_mark(call_tasks_dir(HOME), body)})
            except LookupError:
                self._json_response(404, {'error': 'task_not_found'})
            except ValueError:
                self._json_response(400, {'error': 'invalid_task_mark'})
            except OSError:
                self._json_response(503, {'error': 'call_tasks_unavailable'})
            return
        if parsed.path == '/api/manager/decisions/respond':
            self._handle_manager_decision_response()
            return
        if parsed.path == '/api/jarvis/tasks/draft':
            self._handle_jarvis_task_draft()
            return
        if parsed.path == '/api/platform-edits':
            self._handle_platform_edits_save()
            return
        if parsed.path == '/api/platform-cards':
            self._handle_platform_cards_save()
            return
        if parsed.path == '/api/machine-layout':
            self._handle_machine_layout_save()
            return
        if parsed.path == '/api/ui-prefs':
            self._handle_ui_prefs_save()
            return
        if parsed.path == '/api/growth':
            self._handle_growth_edit()
            return
        if parsed.path == '/api/money/mark':
            # Max 2026-12-05 (HQ #475): «оплачено» / «скрыть» / «вернуть» on a finance-agent item. Owner only;
            # writes one local marks file, never pays anything.
            body = self._platform_owner_body(512)
            if body is None:
                return
            try:
                self._json_response(200, money_view.mark(body))
            except LookupError:
                self._json_response(404, {'error': 'unknown_item'})
            except ValueError as error:
                self._json_response(400, {'error': 'invalid_mark', 'reason': str(error)})
            except OSError:
                self._json_response(503, {'error': 'money_unavailable'})
            return
        if parsed.path == '/api/telephony':
            # Owner edits a SIM card on «Телефония»; same guard as the other owner writes.
            body = self._platform_owner_body(2048)
            if body is None:
                return
            try:
                self._json_response(200, telephony_view.change(body))
            except LookupError:
                self._json_response(404, {'error': 'sim_not_found'})
            except ValueError as error:
                self._json_response(400, {'error': 'invalid_sim', 'reason': str(error)})
            except OSError:
                self._json_response(503, {'error': 'telephony_unavailable'})
            return
        if parsed.path == '/api/iterations':
            # Max 2026-12-13 «используй итерации»: отметить, поправить, добавить пункт итерации. Owner only;
            # пишет один приватный файл ~/.agent-bridge/iterations.json.
            body = self._platform_owner_body(iterations_view.MAX_BODY_BYTES)
            if body is None:
                return
            try:
                self._json_response(200, iterations_view.change(body))
            except LookupError as error:
                self._json_response(404, {'error': 'iteration_not_found', 'reason': str(error)})
            except ValueError as error:
                self._json_response(400, {'error': 'invalid_iteration_change', 'reason': str(error)})
            except OSError:
                self._json_response(503, {'error': 'iterations_unavailable'})
            return
        if parsed.path == '/api/today/sport':
            # Отметка «тренировка была» за день. Owner only; пишет один файл today-sport.json.
            body = self._platform_owner_body(today_view.MAX_BODY_BYTES)
            if body is None:
                return
            try:
                self._json_response(200, today_view.mark_sport(body))
            except ValueError as error:
                self._json_response(400, {'error': 'invalid_sport_mark', 'reason': str(error)})
            except OSError:
                self._json_response(503, {'error': 'today_unavailable'})
            return
        if parsed.path == '/api/call-chat':
            self._handle_call_chat_ask()
            return
        if parsed.path == '/api/call-chat/task':
            self._handle_call_chat_task()
            return
        if parsed.path == '/api/assistant':
            # «Спросить» (Max 2026-12-06): a question about the Command Center. Owner only; the model only answers.
            body = self._platform_owner_body(cc_assistant.MAX_BODY_BYTES)
            if body is None:
                return
            try:
                request = cc_assistant.parse_request(body)
                now = datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')
                job_id = CC_ASSISTANT.ask(request, _assistant_prompt(request, now))
            except ValueError:
                self._json_response(400, {'error': 'invalid_question'})
            except cc_assistant.AssistantBusy:
                self._json_response(429, {'error': 'busy'})
            else:
                self._json_response(202, {'id': job_id, 'state': 'thinking'})
            return
        if parsed.path == '/api/weekly/build':
            self._handle_weekly_build()
            return
        if parsed.path == '/api/owner-todo':
            self._handle_owner_todo_save()
            return
        if parsed.path == '/api/claude-mode':
            self._handle_claude_mode_request()
            return
        if parsed.path == '/api/ru-vpn':
            self._handle_ru_vpn_request()
            return
        if parsed.path == '/api/machines/repairs':
            self._handle_repair_log_save()
            return
        if parsed.path == '/api/machines/fix':
            self._handle_machine_fix()
            return
        if parsed.path == '/api/machines/ollama':
            self._handle_machine_ollama()
            return
        if parsed.path in MEDIA_LINKEDIN_ACTIONS:
            self._handle_media_linkedin_action(parsed.path)
            return
        if parsed.path == "/api/media/factory/channel-directory":
            self._handle_media_channel_directory(write=True)
            return
        if parsed.path == "/api/media/manual":
            self._handle_media_manual(write=True)
            return
        if parsed.path in MEDIA_SCHEDULE_ROUTES:
            self._handle_media_schedule(write=True, platform=MEDIA_SCHEDULE_ROUTES[parsed.path])
            return
        if parsed.path in ("/api/media/factory/collect", "/api/media/factory/snapshot", "/api/media/factory/publication"):
            self._handle_media_factory_post(parsed.path)
            return
        if parsed.path == '/api/manager/campus-archive':
            self._handle_campus_archive_change()
            return
        if parsed.path == '/api/docxx/decide':
            self._handle_docxx_decide()
            return
        if parsed.path == '/api/jarvis/pipeline/ping':
            self._handle_jarvis_pipeline_ping()
            return
        if parsed.path == '/api/jarvis/pipeline/run':
            self._handle_jarvis_pipeline_run()
            return
        if parsed.path == '/api/live-sessions/reply':
            self._handle_live_session_reply()
            return

        if self._is_public_request():
            self._json_response(403, {"error": "public_dashboard_read_only"})
            return

        air_path = _air_proxy_path(parsed.path)
        pro_path = _pro_proxy_path(parsed.path)
        if air_path and re.match(r"^/api/service/.+/(start|stop)$", air_path):
            try:
                self._json_response(200, _air_health_request("POST", air_path))
            except Exception as e:
                self._json_response(502, {"error": str(e)})
            return
        if pro_path and re.match(r"^/api/service/.+/(start|stop)$", pro_path):
            try:
                self._json_response(200, _pro_health_request("POST", pro_path))
            except Exception as e:
                self._json_response(502, {"error": str(e)})
            return

        if re.match(r"^/api/service/.+/(start|stop)$", self.path):
            try:
                self._json_response(200, _health_request("POST", self.path))
            except Exception as e:
                self._json_response(502, {"error": str(e)})
            return

        if self.path == '/api/mode':
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            new_mode = body.get("mode", "")
            valid = ("claude-claude", "claude-codex", "codex-codex")
            if new_mode not in valid:
                self._json_response(400, {"error": f"Invalid mode. Use: {valid}"})
                return
            # Update orchestrator.json
            orch = json.loads(ORCH_FILE.read_text()) if ORCH_FILE.exists() else {}
            orch["mode"] = new_mode
            orch["changed_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            orch["changed_reason"] = "dashboard"
            ORCH_FILE.write_text(json.dumps(orch, indent=2) + "\n")
            # Rebuild dashboard
            subprocess.Popen([sys.executable, str(BUILD_SCRIPT)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._json_response(200, {"mode": new_mode, "status": "ok"})

        elif self.path == '/api/github/token':
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            token = str(body.get("token", "")).strip()
            if not token:
                self._json_response(400, {"error": "token is required"})
                return
            GITHUB_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
            GITHUB_TOKEN_FILE.write_text(token + "\n")
            GITHUB_TOKEN_FILE.chmod(0o600)
            self._json_response(200, {"status": "ok"})

        elif self.path == '/api/github/commit':
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            repo_path = str(body.get("path", "")).strip()
            message = str(body.get("message", "")).strip()
            data = body.get("data")
            if not repo_path or not message:
                self._json_response(400, {"error": "path and message are required"})
                return
            if data is None:
                self._json_response(400, {"error": "data is required"})
                return
            if not GITHUB_TOKEN_FILE.exists():
                self._json_response(401, {"error": "token_missing"})
                return
            token = GITHUB_TOKEN_FILE.read_text().strip()
            if not token:
                self._json_response(401, {"error": "token_missing"})
                return
            try:
                ok = _github_commit(
                    token=token,
                    repo=GITHUB_REPO,
                    path=repo_path,
                    message=message,
                    data=data,
                )
                if ok:
                    self._json_response(200, {"status": "ok"})
                else:
                    self._json_response(502, {"error": "github_commit_failed"})
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    self._json_response(401, {"error": "token_invalid"})
                else:
                    self._json_response(502, {"error": f"github_http_{e.code}"})
            except Exception as e:
                self._json_response(500, {"error": str(e)})

        elif self.path == '/api/usage':
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            agent = body.get("agent", "").lower()
            if agent not in ("claude", "codex"):
                self._json_response(400, {"error": "agent must be 'claude' or 'codex'"})
                return
            # Load existing
            data = json.loads(USAGE_FILE.read_text()) if USAGE_FILE.exists() else {}
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            entry = data.get(agent, {})
            entry["updated_at"] = now
            if "pct" in body:
                entry["used_pct"] = round(float(body["pct"]), 1)
            if "amount" in body:
                entry["used_amount"] = body["amount"]
            if "limit" in body:
                entry["limit"] = body["limit"]
            if "resets" in body:
                entry["resets"] = body["resets"]
            # History
            history = entry.get("history", [])
            history.append({"ts": now, "pct": entry.get("used_pct", 0),
                            "amount": entry.get("used_amount", "")})
            entry["history"] = history[-30:]
            data[agent] = entry
            USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
            USAGE_FILE.write_text(json.dumps(data, indent=2) + "\n")
            # Rebuild
            subprocess.Popen([sys.executable, str(BUILD_SCRIPT)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._json_response(200, {"status": "ok", "agent": agent,
                                       "pct": entry.get("used_pct", 0)})

        elif self.path == '/api/orchestrator/toggle':
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            activate = body.get("active", True)
            results = []
            for svc in MANAGED_SERVICES:
                plist = LAUNCH_AGENTS_DIR / f"{svc}.plist"
                if not plist.exists():
                    results.append({"service": svc, "status": "plist_missing"})
                    continue
                try:
                    if activate:
                        subprocess.run(
                            ["launchctl", "load", "-w", str(plist)],
                            capture_output=True, text=True, timeout=10,
                        )
                        results.append({"service": svc, "status": "loaded"})
                    else:
                        subprocess.run(
                            ["launchctl", "unload", "-w", str(plist)],
                            capture_output=True, text=True, timeout=10,
                        )
                        results.append({"service": svc, "status": "unloaded"})
                except Exception as e:
                    results.append({"service": svc, "status": f"error: {e}"})
            # Update orchestrator.json
            orch = json.loads(ORCH_FILE.read_text()) if ORCH_FILE.exists() else {}
            orch["paused"] = not activate
            orch["toggle_ts"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            orch["toggle_source"] = "dashboard-toggle"
            ORCH_FILE.write_text(json.dumps(orch, indent=2) + "\n")
            # Rebuild dashboard
            subprocess.Popen([sys.executable, str(BUILD_SCRIPT)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._json_response(200, {"active": activate, "services": results})

        elif self.path == '/api/model':
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            agent = str(body.get("agent", "")).strip()
            model = str(body.get("model", "")).strip()
            if not agent or not model:
                self._json_response(400, {"error": "agent and model are required"})
                return
            orch = json.loads(ORCH_FILE.read_text()) if ORCH_FILE.exists() else {}
            models = orch.get("agent_models", {})
            models[agent] = model
            orch["agent_models"] = models
            orch["model_changed_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            ORCH_FILE.write_text(json.dumps(orch, indent=2) + "\n")
            subprocess.Popen([sys.executable, str(BUILD_SCRIPT)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._json_response(200, {"status": "ok", "agent": agent, "model": model})

        elif self.path == '/api/orchestrator/run':
            orch = json.loads(ORCH_FILE.read_text()) if ORCH_FILE.exists() else {}
            mode = orch.get("mode", "claude-codex")
            launched = None
            try:
                if mode == "claude-claude":
                    launched = SCRIPTS_DIR / "claude-autonomous-executor.py"
                    subprocess.Popen(
                        [sys.executable, str(launched)],
                        cwd=str(SCRIPTS_DIR),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                else:
                    launched = SCRIPTS_DIR / "light-linear-worker.py"
                    subprocess.Popen(
                        [sys.executable, str(launched)],
                        cwd=str(SCRIPTS_DIR),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                self._json_response(200, {"status": "ok", "mode": mode, "launched": str(launched)})
            except Exception as e:
                self._json_response(500, {"error": str(e), "mode": mode})

        elif self.path == '/api/rebuild':
            subprocess.Popen([sys.executable, str(BUILD_SCRIPT)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._json_response(200, {"status": "rebuilding"})

        elif self.path == '/api/bridge/dispatch':
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            desc = str(body.get("description", "")).strip()
            if not desc:
                self._json_response(400, {"error": "description is required"})
                return
            payload = {
                "description": desc,
                "agent_role": body.get("agent_role") or "BUILDER",
                "project": body.get("project") or None,
            }
            try:
                self._json_response(200, _bridge_request("POST", "/api/dispatch", payload))
            except Exception as e:
                self._json_response(502, {"error": str(e)})

        elif self.path == '/api/service/restart':
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            name = str(body.get("name", "")).strip()
            # Find the service spec
            spec = next((s for s in LOCAL_SERVICE_WATCH if s["name"] == name), None)
            if not spec:
                # Also check managed services
                spec = next((s for s in MANAGED_SERVICES if name in s), None)
                if spec:
                    spec = {"name": name, "kind": "launchd", "label": spec}
            if not spec:
                self._json_response(400, {"error": f"Unknown service: {name}"})
                return
            if spec["kind"] == "launchd":
                label = spec["label"]
                uid = os.getuid()
                # kickstart = stop + start
                result = subprocess.run(
                    ["launchctl", "kickstart", "-k", f"gui/{uid}/{label}"],
                    capture_output=True, text=True, timeout=10,
                )
                if result.returncode == 0:
                    self._json_response(200, {"status": "restarted", "service": name})
                else:
                    # Fallback: bootout + bootstrap
                    plist = LAUNCH_AGENTS_DIR / f"{label}.plist"
                    if plist.exists():
                        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{label}"],
                                       capture_output=True, timeout=5)
                        subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)],
                                       capture_output=True, timeout=5)
                        self._json_response(200, {"status": "restarted_via_bootstrap", "service": name})
                    else:
                        self._json_response(500, {"error": result.stderr or "kickstart failed"})
            else:
                self._json_response(400, {"error": "Can only restart launchd services"})

        elif self.path == '/api/service/logs':
            length = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            name = str(body.get("name", "")).strip()
            lines_n = int(body.get("lines", 20))
            # Find log files
            log_dir = HOME / "Library" / "Logs"
            candidates = [
                log_dir / f"{name}.log",
                log_dir / f"{name}.err.log",
                HOME / ".agent-bridge" / "logs" / f"{name}.log",
            ]
            spec = next((s for s in LOCAL_SERVICE_WATCH if s["name"] == name), None)
            if spec and spec["kind"] == "launchd":
                candidates.append(log_dir / f"{spec['label']}.log")
                candidates.append(log_dir / f"{spec['label']}.err.log")

            log_content = ""
            log_file = None
            for candidate in candidates:
                if candidate.exists() and candidate.stat().st_size > 0:
                    log_file = str(candidate)
                    try:
                        all_lines = candidate.read_text(errors="replace").splitlines()
                        log_content = "\n".join(all_lines[-lines_n:])
                    except Exception:
                        pass
                    break
            self._json_response(200, {
                "service": name,
                "file": log_file,
                "lines": log_content,
            })

        else:
            self._json_response(404, {"error": "not found"})

    def _handle_jarvis_task_draft(self):
        if not self._require_dashboard_run_auth():
            return
        try:
            body = self._read_json_body(max_bytes=8192)
        except Exception as exc:
            self._json_response(400, {"error": str(exc)})
            return

        task = str(body.get("task", "")).strip()
        if not task:
            self._json_response(400, {"error": "task is required"})
            return
        if len(task) > 1200:
            self._json_response(400, {"error": "task is too long; max 1200 chars"})
            return
        if _redact_sensitive_text(task) != task:
            self._json_response(400, {"error": "task contains secret-like text"})
            return
        project = str(body.get("project") or "jarvis").strip()
        source_id = f"dashboard:{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}:{secrets.token_hex(4)}"
        if bool(body.get("dry_run")):
            self._json_response(200, {"status": "dry_run", "project": project})
            return
        if not JARVIS_PYTHON.is_file():
            self._json_response(500, {"error": "JARVIS Python runtime is missing"})
            return

        env = os.environ.copy()
        env.update(
            {
                "PYTHONPATH": str(JARVIS_REPO / "src"),
                "JARVIS_PROJECT_REGISTRY_PATH": str(JARVIS_REPO / "project-registry.yaml"),
                "JARVIS_VAULT_PATH": str(JARVIS_VAULT_ROOT),
            }
        )
        try:
            result = subprocess.run(
                (str(JARVIS_PYTHON), "-m", "jarvis.dashboard_task_intake"),
                input=json.dumps(
                    {"task": task, "project": project, "source_id": source_id},
                    ensure_ascii=False,
                ),
                capture_output=True,
                text=True,
                cwd=str(JARVIS_REPO),
                env=env,
                timeout=45,
            )
            payload = json.loads((result.stdout or "{}").strip() or "{}")
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            self._json_response(500, {"error": f"GitHub draft intake failed: {exc}"})
            return
        if result.returncode != 0:
            self._json_response(
                502,
                {"error": str(payload.get("error") or result.stderr or "GitHub draft intake failed")[:500]},
            )
            return
        self._json_response(201, payload)

    def _handle_jarvis_pipeline_run(self):
        if not self._require_dashboard_run_auth():
            return
        try:
            body = self._read_json_body(max_bytes=8192)
        except Exception as exc:
            self._json_response(400, {"error": str(exc)})
            return

        task = str(body.get("task", "")).strip()
        if not task:
            self._json_response(400, {"error": "task is required"})
            return
        if len(task) > 1200:
            self._json_response(400, {"error": "task is too long; max 1200 chars"})
            return
        task_redacted = _redact_sensitive_text(task)

        project_key = str(body.get("project") or "jarvis").strip().lower()
        project_dir = JARVIS_PROJECTS.get(project_key)
        if not project_dir:
            self._json_response(400, {"error": "unknown project", "projects": sorted(JARVIS_PROJECTS)})
            return
        provider = str(body.get("provider") or "auto").strip().lower()
        if provider not in {"auto", "claude", "codex"}:
            self._json_response(400, {"error": "unknown provider", "providers": ["auto", "claude", "codex"]})
            return
        budget = str(body.get("budget") or "normal").strip().lower()
        if budget not in {"cheap", "normal", "deep"}:
            self._json_response(400, {"error": "unknown budget", "budgets": ["cheap", "normal", "deep"]})
            return
        if not project_dir.exists():
            self._json_response(500, {"error": "project directory missing", "path": str(project_dir)})
            return
        if not JARVIS_PIPELINE_SCRIPT.exists():
            self._json_response(500, {"error": "pipeline script missing", "path": str(JARVIS_PIPELINE_SCRIPT)})
            return

        run_id = f"{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        report_path = JARVIS_PIPELINE_REPORT_DIR / f"{run_id}.md"

        if bool(body.get("dry_run")):
            self._json_response(
                200,
                {
                    "status": "dry_run",
                    "run_id": run_id,
                    "project": project_key,
                    "provider": provider,
                    "budget": budget,
                    "project_dir": str(project_dir),
                    "report_path": str(report_path),
                    "task": task_redacted,
                    "usage_estimate": _pipeline_usage_estimate("", {}, budget),
                    "steps": _pipeline_steps("starting", {}),
                },
            )
            return

        JARVIS_PIPELINE_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        JARVIS_PIPELINE_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env.update(
            {
                "JARVIS_PROJECT_DIR": str(project_dir),
                "JARVIS_PROJECT_NAME": project_key,
                "JARVIS_AGENT_RUN_ID": run_id,
                "JARVIS_AGENT_REPORT_DIR": str(JARVIS_PIPELINE_REPORT_DIR),
                "JARVIS_AGENT_PROVIDER": provider,
                "JARVIS_AGENT_BUDGET": budget,
            }
        )
        try:
            log_file = JARVIS_PIPELINE_LOG_FILE.open("a", encoding="utf-8")
            proc = subprocess.Popen(
                [str(JARVIS_PIPELINE_SCRIPT), task],
                cwd=str(project_dir),
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            log_file.close()
        except Exception as exc:
            self._json_response(500, {"error": str(exc)})
            return

        self._json_response(
            202,
            {
                "status": "started",
                "pid": proc.pid,
                "run_id": run_id,
                "project": project_key,
                "provider": provider,
                "budget": budget,
                "project_dir": str(project_dir),
                "report_path": str(report_path),
                "task": task_redacted,
                "usage_estimate": _pipeline_usage_estimate("", {}, budget),
                "steps": _pipeline_steps("starting", {}),
            },
        )

    def _handle_jarvis_pipeline_ping(self):
        """Start one fixed, read-only agent availability check."""
        if not self._require_dashboard_run_auth():
            return
        try:
            body = self._read_json_body(max_bytes=512)
        except ValueError as exc:
            status = 413 if "too large" in str(exc).lower() else 400
            self._json_response(status, {"error": "invalid_ping_request"})
            return
        except (TypeError, json.JSONDecodeError):
            self._json_response(400, {"error": "invalid_ping_request"})
            return

        if not isinstance(body, dict) or set(body) != {"role"}:
            self._json_response(400, {"error": "invalid_ping_request"})
            return
        role = body.get("role")
        if not isinstance(role, str) or role not in JARVIS_PING_ROLES:
            self._json_response(422, {"error": "unknown_agent_role"})
            return

        project_dir = JARVIS_PROJECTS.get("jarvis")
        if not project_dir or not project_dir.is_dir():
            self._json_response(503, {"error": "agent_ping_unavailable"})
            return
        if not JARVIS_PIPELINE_SCRIPT.is_file() or not os.access(JARVIS_PIPELINE_SCRIPT, os.X_OK):
            self._json_response(503, {"error": "agent_ping_unavailable"})
            return

        global _JARVIS_PING_PROCESS
        with _JARVIS_PING_LOCK:
            if _JARVIS_PING_PROCESS is not None and _JARVIS_PING_PROCESS.poll() is None:
                self._json_response(409, {"error": "agent_ping_busy"})
                return

            run_id = f"ping-{role}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
            try:
                JARVIS_PIPELINE_REPORT_DIR.mkdir(parents=True, exist_ok=True)
                JARVIS_PIPELINE_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                self._json_response(503, {"error": "agent_ping_unavailable"})
                return
            env = os.environ.copy()
            env.update(
                {
                    "JARVIS_PROJECT_DIR": str(project_dir),
                    "JARVIS_PROJECT_NAME": "jarvis",
                    "JARVIS_AGENT_RUN_ID": run_id,
                    "JARVIS_AGENT_REPORT_DIR": str(JARVIS_PIPELINE_REPORT_DIR),
                    "JARVIS_AGENT_PROVIDER": "auto",
                    "JARVIS_AGENT_BUDGET": "cheap",
                    "JARVIS_AGENT_SELF_HEAL_MAX_RETRIES": "0",
                    "JARVIS_AGENT_PING_ROLE": role,
                    "JARVIS_GITHUB_TASKS_ENABLED": "1",
                }
            )
            log_file = None
            try:
                log_file = JARVIS_PIPELINE_LOG_FILE.open("a", encoding="utf-8")
                _JARVIS_PING_PROCESS = subprocess.Popen(
                    [str(JARVIS_PIPELINE_SCRIPT), JARVIS_PING_TASK],
                    cwd=str(project_dir),
                    env=env,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            except (OSError, subprocess.SubprocessError):
                _JARVIS_PING_PROCESS = None
                self._json_response(503, {"error": "agent_ping_unavailable"})
                return
            finally:
                if log_file is not None:
                    log_file.close()
            _JARVIS_PING_RUNS[run_id] = role
            while len(_JARVIS_PING_RUNS) > 64:
                _JARVIS_PING_RUNS.pop(next(iter(_JARVIS_PING_RUNS)))

        self._json_response(
            202,
            {
                "status": "accepted",
                "run_id": run_id,
                "role": role,
            },
        )

    def _handle_jarvis_pipeline_status(self, parsed):
        if not self._require_dashboard_run_auth():
            return

        query = parse_qs(parsed.query)
        run_id = (query.get("run_id") or [""])[0].strip()
        report_path = None
        if run_id:
            if not re.match(r"^[A-Za-z0-9._-]+$", run_id):
                self._json_response(400, {"error": "invalid run_id"})
                return
            report_path = JARVIS_PIPELINE_REPORT_DIR / f"{run_id}.md"
        else:
            reports = sorted(JARVIS_PIPELINE_REPORT_DIR.glob("*.md"), key=lambda item: item.stat().st_mtime)
            if reports:
                report_path = reports[-1]
                run_id = report_path.stem

        if not report_path or not report_path.exists():
            payload = {
                "exists": False,
                "run_id": run_id or None,
                "status": "waiting",
                "usage_estimate": _pipeline_usage_estimate("", {}),
                "steps": _pipeline_steps("waiting", {}),
                "report_tail": "",
            }
            ping_role = _jarvis_ping_role(run_id)
            if ping_role:
                payload = {
                    "run_id": run_id,
                    "role": ping_role,
                    "state": "checking",
                    "summary": "Проверяем связь и одобренные задачи.",
                    "next_step": "Дождитесь ответа агента.",
                    "auto_started": False,
                    "updated_at": None,
                }
            else:
                payload["report_path"] = str(report_path) if report_path else None
            self._json_response(200, payload)
            return

        ping_role = _jarvis_ping_role(run_id) or _pipeline_report_field(
            report_path.read_text(encoding="utf-8", errors="replace"),
            "Ping role",
        )
        if ping_role in JARVIS_PING_ROLES:
            try:
                raw_payload = _pipeline_report_payload(report_path, include_tail=False)
                updated_at = raw_payload.get("updated_at")
            except Exception:
                updated_at = None
            payload = _jarvis_ping_report_status(
                report_path,
                run_id=run_id,
                role=ping_role,
                updated_at=updated_at,
            )
            self._json_response(200, payload)
            return

        try:
            payload = _pipeline_report_payload(report_path, include_tail=True)
        except Exception as exc:
            self._json_response(500, {"error": str(exc), "run_id": run_id})
            return
        payload["run_id"] = run_id
        self._json_response(200, payload)

    def _decision_owner_authorized(self) -> bool:
        # New choice records require the owner token or a Cloudflare Access sign-in on every host.
        # Never infer authority from a caller-controlled Host header.
        if self._cloudflare_access_owner():
            return True
        # Max 2026-12-05: his own Command Center window on the Mac mini (localhost, his account, not the tunnel).
        if local_owner.is_owner_window(self.headers, getattr(self, 'client_address', None), PORT):
            return True
        try:
            expected = _dashboard_run_token(create_if_missing=False)
        except (OSError, RuntimeError):
            return False
        provided = self.headers.get('X-Dashboard-Run-Token', '').strip()
        return bool(expected and provided and provided.isascii() and secrets.compare_digest(expected, provided))

    def _handle_manager_decisions(self, *, responses: bool = False):
        owner = self._decision_owner_authorized()
        if responses and not owner:
            self._json_response(401, {'error': 'owner_token_required'})
            return
        try:
            records = DecisionJournal(MANAGER_DECISIONS_FILE).read() if owner else []
            if responses:
                self._json_response(200, {'responses': records, 'record_only': True})
                return
            data = _bridge_request('GET', '/api/tasks?limit=24&include_messages=1')
            payload = _manager_decisions_payload(data, owner=owner, records=records)
            self._json_response(200, payload)
        except (OSError, ValueError, RuntimeError):
            self._json_response(503, {'error': 'decisions_unavailable', 'state': 'unavailable', 'decisions': [], 'activity': []})

    def _platform_owner_body(self, max_bytes: int):
        """Read an owner write for the Platforms tab, or answer the refusal and return None."""
        # Owner-only, same guard as decisions: Access sign-in (Origin-checked for writes) or the owner token.
        if not self._decision_owner_authorized():
            self._json_response(401, {'error': 'owner_token_required'})
            return None
        origin, host = self.headers.get('Origin'), self.headers.get('Host', '')
        if origin and origin not in {f'http://{host}', f'https://{host}'}:
            self._json_response(403, {'error': 'origin_not_allowed'})
            return None
        if 'application/json' not in self.headers.get('Content-Type', ''):
            self._json_response(415, {'error': 'json_required'})
            return None
        try:
            if not 1 <= int(self.headers.get('Content-Length', 0)) <= max_bytes:
                raise ValueError('invalid_body_length')
            return self._read_json_body(max_bytes=max_bytes)
        except ValueError:
            self._json_response(400, {'error': 'invalid_request'})
            return None

    def _handle_docxx_decide(self):
        # Mark sorts a «Нужен разбор» document from the Documents tab; same owner guard as Platforms.
        body = self._platform_owner_body(8192)
        if body is None:
            return
        try:
            self._json_response(200, docxx_apply(docxx_state_path(HOME), docxx_decisions_path(HOME), body, docxx_suggestions_path(HOME)))
        except ValueError as error:
            self._json_response(400, {'error': str(error) if str(error) in {
                'invalid_action', 'invalid_keys', 'invalid_folder', 'library_unavailable', 'no_trash'} else 'invalid_request'})
        except OSError:
            self._json_response(503, {'error': 'docxx_decisions_unavailable'})

    def _handle_campus_archive_change(self):
        # Mark's «В архив» / «Вернуть» on the Agents campus; same owner guard as Platforms.
        body = self._platform_owner_body(CAMPUS_ARCHIVE_MAX_BYTES)
        if body is None:
            return
        try:
            change_campus_archive(CAMPUS_ARCHIVE_FILE, body, known_routes=_campus_route_ids(),
                                  now=datetime.now(timezone.utc))
            self._json_response(200, {'state': 'ready'})
        except ValueError:
            self._json_response(400, {'error': 'invalid_campus_archive_change'})
        except OSError:
            self._json_response(503, {'error': 'campus_archive_unavailable'})

    def _handle_machine_layout_save(self):
        # Mark's order and archive of the computers on «Техника»; same owner guard as Platforms.
        body = self._platform_owner_body(MACHINE_LAYOUT_MAX_BYTES)
        if body is None:
            return
        try:
            self._json_response(200, {'state': 'ready', **save_layout(MACHINE_LAYOUT_FILE, body)})
        except ValueError:
            self._json_response(400, {'error': 'invalid_machine_layout'})
        except OSError:
            self._json_response(503, {'error': 'machine_layout_unavailable'})

    def _handle_ui_prefs_save(self):
        # Max 2026-12-13: one look (menu, Platforms, theme…) on every device; same owner guard as Platforms.
        body = self._platform_owner_body(UI_PREFS_MAX_BYTES)
        if body is None:
            return
        try:
            self._json_response(200, {'state': 'ready', **save_ui_prefs(UI_PREFS_FILE, body)})
        except ValueError as error:
            self._json_response(409 if str(error) == 'not_seeded' else 400,
                                {'error': 'not_seeded' if str(error) == 'not_seeded' else 'invalid_ui_prefs'})
        except OSError:
            self._json_response(503, {'error': 'ui_prefs_unavailable'})

    def _handle_platform_edits_save(self):
        body = self._platform_owner_body(PLATFORM_EDITS_MAX_BYTES)
        if body is None:
            return
        try:
            record = save_card_edit(PLATFORM_EDITS_FILE, body)
            self._json_response(200, {'state': 'ready', **record})
        except ValueError:
            self._json_response(400, {'error': 'invalid_platform_edits'})
        except OSError:
            self._json_response(503, {'error': 'platform_edits_unavailable'})

    def _handle_platform_cards_save(self):
        body = self._platform_owner_body(PLATFORM_CARDS_MAX_BYTES)
        if body is None:
            return
        try:
            record = change_cards(PLATFORM_CARDS_FILE, body)
            self._json_response(200, {'state': 'ready', **record})
        except LookupError:
            self._json_response(404, {'error': 'card_not_found'})
        except ValueError as error:
            self._json_response(400, {'error': 'invalid_platform_card', 'reason': str(error)})
        except OSError:
            self._json_response(503, {'error': 'platform_cards_unavailable'})

    def _handle_media_linkedin_action(self, path: str):
        # «Медиа» tab (Mark 2026-10-31): schedule, preview and batch send for LinkedIn.
        body = self._platform_owner_body(64 * 1024)
        if body is None:
            return
        try:
            status, payload = MEDIA_LINKEDIN_ACTIONS[path](body)
        except ValueError:
            self._json_response(400, {'error': 'invalid_request'})
            return
        except media_linkedin.MediaUnavailable as error:
            self._json_response(503, {'error': 'media_unavailable', 'state': str(error)})
            return
        self._json_response(status, payload)

    def _handle_media_channel_directory(self, *, write: bool = False):
        if write:
            body = self._platform_owner_body(media_channel_directory.EDIT_LIMIT)
            if body is None:
                return
        elif not self._decision_owner_authorized():
            self._json_response(401, {'error': 'owner_token_required'})
            return
        try:
            result = media_channel_directory.edit(body) if write else media_channel_directory.overview()
            self._json_response(200, result)
        except media_channel_directory.DirectoryError as error:
            self._json_response(error.status, {'error': str(error)})

    def _handle_media_manual(self, *, write: bool = False, period: str = "current"):
        # Max 2026-12-22: numbers for the posts he publishes himself, apart from autoposting. Owner only.
        if write:
            body = self._platform_owner_body(media_manual.BODY_LIMIT)
            if body is None:
                return
        elif not self._decision_owner_authorized():
            self._json_response(401, {'error': 'owner_token_required'})
            return
        try:
            self._json_response(200, media_manual.apply(body) if write else media_manual.overview(period=period))
        except media_manual.ManualError as error:
            self._json_response(error.status, {'error': error.code})

    def _handle_media_schedule(self, *, write=False, platform="instagram"):
        if write:
            # X takes up to four 1 MiB images as base64, Instagram up to ten 2 MiB slides.
            network = media_schedule_runtime.LANES[platform].network
            image_limit = (6 if network == "x" else 28) * 1024 * 1024
            video_limit = media_schedule.video_body_limit(network)
            body = self._platform_owner_body(max(image_limit, video_limit))
            if body is None:
                return
            if not isinstance(body, dict):
                self._json_response(400, {"error": "invalid_request"})
                return
            video = media_video.FIELDS <= body.keys() and "images" not in body
            limit = video_limit if video else image_limit
            if int(self.headers["Content-Length"]) > limit:
                self._json_response(400, {"error": "invalid_request"})
                return
        elif not self._decision_owner_authorized():
            self._json_response(401, {"error": "owner_token_required"})
            return
        try:
            if not write:
                self._json_response(200, media_schedule_runtime.overview(platform))
                return
            schedule = media_schedule_runtime.config(platform)
            if schedule is None:
                self._json_response(409, {"error": "schedule_unconfigured"})
                return
            self._json_response(200, media_schedule_runtime.act(platform, schedule, body))
        except media_schedule.ScheduleError as error:
            self._json_response(error.status, {"error": error.message})
        except (OSError, ValueError, sqlite3.Error):
            self._json_response(503, {"error": "schedule_unavailable"})

    def _handle_media_schedule_image(self, query: dict):
        # A slide of a planned post, so the owner sees the post before it goes out.
        if not self._decision_owner_authorized():
            self._json_response(401, {"error": "owner_token_required"})
            return
        platform = query.get("platform", [""])[0]
        try:
            schedule = media_schedule_runtime.config(platform) if platform in media_schedule_runtime.LANES else None
            found = schedule and media_schedule.image(schedule, query.get("id", [""])[0], query.get("n", [""])[0])
        except media_schedule.ScheduleError as error:
            self._json_response(error.status, {"error": error.message})
            return
        except (OSError, ValueError, sqlite3.Error):
            self._json_response(503, {"error": "schedule_unavailable"})
            return
        if not found:
            self._json_response(404, {"error": "image_not_found"})
            return
        data, mime = found
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", len(data))
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _handle_media_factory_post(self, path: str):
        body = self._platform_owner_body(64 * 1024)
        if body is None:
            return
        if not isinstance(body, dict):
            self._json_response(400, {'error': 'invalid_request'})
            return
        try:
            if path == "/api/media/factory/collect":
                pages = body.get("pages", 2)
                if "pages" in body and body["pages"] is None:
                    raise media_factory.FactoryError(400, "Поле pages должно быть целым числом от 1 до 10")
                self._json_response(200, media_factory.collect(pages=pages))
                return
            if path == "/api/media/factory/snapshot":
                self._json_response(201, media_factory.add_snapshot(body))
                return
            if path == "/api/media/factory/publication":
                res = media_factory.create_publication(body)
                self._json_response(201 if res.get("created") else 200, res)
                return
        except media_factory.FactoryError as error:
            self._json_response(error.status, {'error': error.message})
            return

    def _handle_media_linkedin_image(self, candidate_id: str):
        # The post's picture, so Mark sees the whole LinkedIn post (2026-11-02). Owner only.
        try:
            found = media_linkedin.image(candidate_id)
        except ValueError:
            self._json_response(400, {'error': 'invalid_request'})
            return
        except media_linkedin.MediaUnavailable as error:
            self._json_response(503, {'error': 'media_unavailable', 'state': str(error)})
            return
        if found is None:
            self._json_response(404, {'error': 'image_not_found'})
            return
        data, mime = found
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', len(data))
        self.send_header('Cache-Control', 'private, no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(data)

    def _handle_media_personal_file(self, item_id: str):
        # One stored video or picture, with byte ranges so Safari can play and seek a video.
        try:
            found = media_personal.file_for(item_id)
        except ValueError:
            self._json_response(400, {'error': 'invalid_request'})
            return
        if found is None:
            self._json_response(404, {'error': 'file_not_found'})
            return
        path, mime = found
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
            handle = os.fdopen(fd, 'rb')
            size = os.fstat(fd).st_size
        except OSError:
            self._json_response(404, {'error': 'file_not_found'})
            return
        with handle:
            start, end = 0, size - 1
            ranged = False
            match = re.match(r'^bytes=(\d*)-(\d*)$', self.headers.get('Range', '').strip())
            if match and size and (match.group(1) or match.group(2)):
                if match.group(1):
                    start = int(match.group(1))
                    end = min(int(match.group(2)), size - 1) if match.group(2) else size - 1
                else:
                    start = max(0, size - int(match.group(2)))
                if match.group(1) and match.group(2) and int(match.group(2)) < start:
                    start, end = 0, size - 1  # RFC 9110: an invalid range is ignored
                    match = None
                elif start >= size or (not match.group(1) and int(match.group(2)) == 0):
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                ranged = match is not None
            length = end - start + 1 if size else 0
            self.send_response(206 if ranged else 200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(length))
            self.send_header('Accept-Ranges', 'bytes')
            if ranged:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.send_header('Cache-Control', 'private, no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            handle.seek(start)
            left = length
            while left > 0:
                chunk = handle.read(min(left, 256 * 1024))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                left -= len(chunk)

    def _handle_weekly_build(self):
        # Mark 2026-11-07: «Собрать сводку сейчас». Owner only; builds the week so far and saves it, and sends it
        # to Telegram only when asked. The Monday job still sends the finished week.
        body = self._platform_owner_body(256)
        if body is None:
            return
        if not _WEEKLY_BUILD_LOCK.acquire(blocking=False):
            self._json_response(409, {'ok': False, 'error': 'weekly_build_running'})
            return
        try:
            result = _weekly_digest_module().run(manual=True, send_now=body.get('send') is True)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self._json_response(200, {'ok': False, 'error': 'weekly_build_failed'})
            return
        finally:
            _WEEKLY_BUILD_LOCK.release()
        payload = _weekly_payload(True)
        payload['build'] = {key: result.get(key) for key in ('week', 'sent', 'reason', 'notes')}
        self._json_response(200, payload)

    def _handle_claude_mode_request(self):
        # Only a browser signed in through Cloudflare Access may ask: the owner key that agents on this
        # machine could read is not enough here. The switcher re-checks the same sign-in before it acts.
        token = self.headers.get("Cf-Access-Jwt-Assertion", "").strip()
        if not self._cloudflare_access_owner():
            self._json_response(401, {'error': 'access_sign_in_required'})
            return
        body = self._platform_owner_body(512)
        if body is None:
            return
        mode = body.get('mode') if isinstance(body, dict) else None
        if mode not in ('bypass', 'standard'):
            self._json_response(400, {'error': 'invalid_mode'})
            return
        try:
            request_id = _claude_mode_enqueue(mode, token)
        except OSError:
            self._json_response(503, {'error': 'claude_mode_unavailable'})
            return
        self._json_response(202, {'state': 'pending', 'id': request_id, 'mode': mode})

    def _handle_ru_vpn_request(self):
        # Same guard as the Claude mode switch: Access sign-in only, re-checked by the switcher.
        token = self.headers.get("Cf-Access-Jwt-Assertion", "").strip()
        if not self._cloudflare_access_owner():
            self._json_response(401, {'error': 'access_sign_in_required'})
            return
        body = self._platform_owner_body(512)
        if body is None:
            return
        action = body.get('action') if isinstance(body, dict) else None
        if action not in ('on', 'off'):
            self._json_response(400, {'error': 'invalid_action'})
            return
        try:
            request_id = _ru_vpn_enqueue(action, token)
        except OSError:
            self._json_response(503, {'error': 'ru_vpn_unavailable'})
            return
        self._json_response(202, {'state': 'pending', 'id': request_id, 'action': action})

    def _handle_live_session_reply(self):
        # Max 2026-12-28 «сделай, чтобы я мог сразу давать ок»: an answer from the session window goes to
        # the waiting session as its next prompt. Owner only, same guard as the other owner writes.
        body = self._platform_owner_body(live_replies.TEXT_LIMIT * 4 + 512)
        if body is None:
            return
        if not isinstance(body, dict):
            self._json_response(400, {'error': 'invalid_request'})
            return
        try:
            text = live_replies.clean_text(body.get('text'))
            session = live_replies.find_session(
                LIVE_SESSIONS_DIR, LIVE_REPLY_MACHINE, str(body.get('tool') or ''), str(body.get('id') or ''))
            record = live_replies.create(LIVE_REPLIES_DIR, LIVE_REPLY_MACHINE, session, text)
        except live_replies.ReplyRefused as refused:
            self._json_response(refused.status, {'error': refused.code})
            return
        except OSError:
            self._json_response(503, {'error': 'replies_unavailable'})
            return
        if not _start_live_reply(record['id']):
            live_replies.update(LIVE_REPLIES_DIR, record['id'], state='failed', detail='runner_not_started')
            self._json_response(503, {'error': 'runner_not_started'})
            return
        self._json_response(202, {'state': 'sending', 'id': record['id'], 'answer': live_replies.public(record)})

    def _handle_owner_todo_save(self):
        body = self._platform_owner_body(OWNER_TODO_MAX_BYTES)
        if body is None:
            return
        try:
            record = change_owner_todo(OWNER_TODO_FILE, body)
            if body.get('action') == 'assign':
                _kick_agent_runner()  # Mark pressed «Выполнить»: start now, not at the next 5-minute tick.
            self._json_response(200, {'state': 'ready', **record, 'runner': _agent_runner_status()})
        except LookupError:
            self._json_response(404, {'error': 'item_not_found'})
        except ValueError as error:
            self._json_response(400, {'error': 'invalid_owner_todo', 'reason': str(error)})
        except OSError:
            self._json_response(503, {'error': 'owner_todo_unavailable'})

    def _handle_machine_fix(self):
        # Mark 2026-11-03: the Медик offers «Запустить» next to a stopped service. Owner only, the same
        # guard as the repair log; it only starts (or restarts) a launchd job through that computer's
        # own health API, exactly what the service list's start button does on the local dashboard.
        body = self._platform_owner_body(1024)
        if body is None:
            return
        machine, label, action = body.get('machine'), body.get('label'), body.get('action')
        if (machine not in MACHINE_FIX_TARGETS or action not in ('start', 'restart')
                or not isinstance(label, str) or not MACHINE_FIX_LABEL.match(label)):
            self._json_response(400, {'error': 'invalid_fix'})
            return
        request = MACHINE_FIX_TARGETS[machine]
        try:
            if action == 'restart':
                try:
                    request('POST', f'/api/service/{label}/stop')
                except Exception:
                    pass  # A job that is already down cannot be stopped; starting it is what matters.
                time.sleep(1)
            result = request('POST', f'/api/service/{label}/start')
        except Exception:
            self._json_response(502, {'error': 'machine_unreachable'})
            return
        self._json_response(200, {'state': 'done', 'machine': machine, 'label': label, 'action': action, 'result': result})

    def _handle_machine_ollama(self):
        # Mark 2026-11-18 «сделай переключатель для qwen в команд центре»: owner only, the same guard as
        # the Медик's buttons. It only switches the local Qwen (Ollama) on the MacBook Pro on or off
        # through that computer's own health API; the model files stay on disk either way.
        body = self._platform_owner_body(256)
        if body is None:
            return
        action = body.get('action')
        if action not in ('start', 'stop'):
            self._json_response(400, {'error': 'invalid_action'})
            return
        request_id = secrets.token_hex(8)
        _audit_machine_command(request_id, 'pro', f'ollama.{action}', 'sent')
        try:
            result = MACHINE_FIX_TARGETS['pro']('POST', f'/api/ollama/{action}', {'request_id': request_id})
        except urllib.error.HTTPError as error:
            _audit_machine_command(request_id, 'pro', f'ollama.{action}', 'refused', status=error.code)
            self._json_response(502, {'error': 'machine_refused', 'status': error.code, 'request_id': request_id})
            return
        except TimeoutError:
            # The MacBook may still have run it: the outcome is unknown, not a failure.
            _audit_machine_command(request_id, 'pro', f'ollama.{action}', 'unknown')
            self._json_response(504, {'error': 'delivery_unknown', 'request_id': request_id})
            return
        except Exception:
            _audit_machine_command(request_id, 'pro', f'ollama.{action}', 'unreachable')
            self._json_response(502, {'error': 'machine_unreachable', 'request_id': request_id})
            return
        ok = not (isinstance(result, dict) and result.get('ok') is False)
        _audit_machine_command(request_id, 'pro', f'ollama.{action}', 'done' if ok else 'failed')
        self._json_response(200 if ok else 502, {'state': 'done' if ok else 'failed', 'machine': 'pro', 'action': action,
                                                 'request_id': request_id, 'result': result})

    def _handle_repair_log_save(self):
        body = self._platform_owner_body(REPAIR_LOG_MAX_BYTES)
        if body is None:
            return
        try:
            self._json_response(200, {'state': 'ready', **change_repair_log(REPAIR_LOG_FILE, body)})
        except LookupError:
            self._json_response(404, {'error': 'entry_not_found'})
        except ValueError as error:
            self._json_response(400, {'error': 'invalid_repair', 'reason': str(error)})
        except OSError:
            self._json_response(503, {'error': 'repair_log_unavailable'})

    def _handle_manager_decision_response(self):
        if not self._decision_owner_authorized():
            self._json_response(401, {'error': 'owner_token_required'})
            return
        origin, host = self.headers.get('Origin'), self.headers.get('Host', '')
        if origin and origin not in {f'http://{host}', f'https://{host}'}:
            self._json_response(403, {'error': 'origin_not_allowed'})
            return
        try:
            if not 1 <= int(self.headers.get('Content-Length', 0)) <= 4096:
                raise ValueError('invalid_body_length')
            body = self._read_json_body(max_bytes=4096)
            data = _bridge_request('GET', '/api/tasks?limit=24&include_messages=1')
            # Keep already-recorded revisions here for safe, idempotent retries.
            payload = _manager_decisions_payload(data, owner=True, records=[])
            response = reviewed_response(body, payload['decisions'])
            recorded = DecisionJournal(MANAGER_DECISIONS_FILE).record(response)
            self._json_response(200, {'recorded': recorded, 'record_only': True})
        except DecisionConflict:
            self._json_response(409, {'error': 'decision_changed', 'message': 'Обнови решение и проверь новое резюме.'})
        except ValueError:
            self._json_response(400, {'error': 'invalid_decision_response'})
        except (OSError, RuntimeError):
            self._json_response(503, {'error': 'decisions_unavailable'})

    def _handle_jarvis_pipeline_history(self, parsed):
        query = parse_qs(parsed.query)
        try:
            limit = int((query.get("limit") or ["12"])[0])
        except ValueError:
            limit = 12
        limit = max(1, min(50, limit))

        try:
            issues = _github_task_issues()
        except Exception:
            self._json_response(
                502,
                {
                    "error": "github_history_unavailable",
                    "items": [],
                    "count": 0,
                    "source": "github",
                },
            )
            return

        owner_view = self._dashboard_run_authorized()
        items = []
        for issue in issues:
            if _github_issue_stage(issue) != "jarvis:done":
                continue
            number = int(issue.get("number") or 0)
            if number <= 0:
                continue
            issue_updated_at = issue.get("closed_at") or issue.get("updated_at")
            age_seconds = _timestamp_age_seconds(issue_updated_at)
            items.append(
                {
                    "status": "done",
                    "task": (
                        _clip_public_text(issue.get("title"), 160)
                        if owner_view
                        else f"GitHub #{number}"
                    ),
                    "result_summary": "Выполнено и подтверждено в GitHub.",
                    "updated_at": issue_updated_at,
                    "url": issue.get("html_url")
                    or f"https://github.com/{JARVIS_GITHUB_REPO}/issues/{number}",
                    "source": "github",
                    "freshness": (
                        "unknown"
                        if age_seconds is None
                        else "fresh" if age_seconds <= 7 * 24 * 60 * 60 else "stale"
                    ),
                    "age_seconds": age_seconds,
                }
            )
            if len(items) >= limit:
                break

        try:
            bridge_payload = _bridge_request("GET", "/api/tasks?limit=100&include_messages=0")
            bridge_tasks = bridge_payload.get("tasks") if isinstance(bridge_payload, dict) else []
            reconciliation = _github_bridge_reconciliation(
                issues,
                bridge_tasks if isinstance(bridge_tasks, list) else [],
            )
        except Exception:
            reconciliation = {
                "checked_count": 0,
                "mismatch_count": 0,
                "status": "unavailable",
                "mismatches": [],
            }

        self._json_response(
            200,
            {
                "items": items,
                "count": len(items),
                "source": "github",
                "privacy": "owner" if owner_view else "anonymous_summary",
                "reconciliation": reconciliation,
                "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )

    def _handle_daily_work(self, parsed):
        # Owner view (token or private host) adds names, titles and topics;
        # the public view is numbers only.
        query = parse_qs(parsed.query)
        try:
            days = int((query.get('days') or ['30'])[0])
        except ValueError:
            days = 30
        selected = (query.get('date') or [None])[0]
        project = (query.get('project') or [None])[0]
        try:
            payload = work_projection(
                DAILY_WORK_DIR,
                days=days,
                selected=selected,
                owner=self._dashboard_run_authorized(),
                project=project[:80] if project else None,
                edition=(query.get('edition') or ['0'])[0] == '1',
                calendar=(query.get('calendar') or ['0'])[0] == '1',
            )
        except Exception:
            # Keep the cause in the server log: the page only learns that the day data failed.
            traceback.print_exc(file=sys.stderr)
            self._json_response(200, {"ok": False, "state": "unavailable", "reason": "daily_work_unreadable"})
            return
        self._json_response(200, payload)

    def _handle_growth(self):
        # «Точки роста» from the Obsidian note; the public view is a count only.
        try:
            payload = growth_projection(GROWTH_NOTE_FILE, DAILY_WORK_DIR, owner=self._dashboard_run_authorized())
        except Exception:
            self._json_response(200, {"ok": False, "state": "unavailable", "reason": "growth_unreadable"})
            return
        self._json_response(200, payload)

    def _handle_growth_edit(self):
        # Mark 2026-10-22: tick, add and remove steps and add areas on the site; the note stays the source.
        body = self._platform_owner_body(GROWTH_EDIT_MAX_BYTES)
        if body is None:
            return
        try:
            change_note(GROWTH_NOTE_FILE, body, journal=GROWTH_EDITS_JOURNAL)
        except NoteConflict as error:
            self._json_response(409, {'ok': False, 'error': 'note_changed', 'reason': str(error)})
            return
        except ValueError as error:
            self._json_response(400, {'ok': False, 'error': 'invalid_growth_edit', 'reason': str(error)})
            return
        except OSError:
            self._json_response(503, {'ok': False, 'error': 'growth_unavailable'})
            return
        self._json_response(200, growth_projection(GROWTH_NOTE_FILE, DAILY_WORK_DIR, owner=True))

    def _handle_infra_changes(self, parsed):
        # Owner view adds the timeline itself; the public view is counts only.
        query = parse_qs(parsed.query)
        try:
            days = int((query.get('days') or ['14'])[0])
        except ValueError:
            days = 14
        try:
            payload = infra_projection(
                INFRA_CHANGES_DIR,
                DAILY_WORK_DIR,
                days=days,
                owner=self._dashboard_run_authorized(),
            )
        except Exception:
            self._json_response(200, {"ok": False, "state": "unavailable", "reason": "infra_changes_unreadable"})
            return
        self._json_response(200, payload)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', self._cors_origin())
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-Dashboard-Run-Token')
        self.end_headers()

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path in ('/', '/index.html'):
            self._serve_index()
            return
        if parsed.path == '/kanban':
            self.send_response(302)
            self.send_header('Location', '/?tab=tasks')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if parsed.path in ('/rules', '/rules/'):
            # Макс 2026-11-23: «вкладка правила» — read-only view of the HQ and Jarvis rule files.
            self.send_response(302)
            self.send_header('Location', '/?tab=rules')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if parsed.path in ('/call', '/call/'):
            # Макс 2026-12-16 (#374): «Спросить по звонку» в формате Granola. Страница без данных.
            self._serve_call_page()
            return
        if parsed.path in ('/voice', '/voice/'):
            # Макс 2026-12-08: живой голосовой разговор с Jarvis с телефона/Mac mini/MacBook. Страница без данных;
            # всё рабочее — в /api/jarvis-voice/* только владельцу.
            self._serve_jarvis_voice_page()
            return
        if parsed.path == '/jarvis-dock.js':
            # The 🎙 Jarvis button on every Command Center page; code only, no data.
            self.send_response(200)
            body, zipped = gzip_body(JARVIS_DOCK_JS, self.headers.get('Accept-Encoding'))
            self.send_header('Content-Type', 'text/javascript; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            if zipped:
                self.send_header('Content-Encoding', 'gzip')
            self.send_header('Vary', 'Accept-Encoding')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == '/api/jarvis-voice/costs':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            self._json_response(200, jarvis_voice_usage.summary(brain_loader=jarvis_voice.brain_usage_cached))
            return
        if parsed.path == '/api/jarvis-voice/history':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            conv_id = parse_qs(parsed.query).get('id', [''])[0]
            if conv_id:
                conv = jarvis_voice_history.get(conv_id)
                self._json_response(200 if conv else 404, conv or {'error': 'unknown_conversation'})
            else:
                self._json_response(200, jarvis_voice_history.listing())
            return
        if parsed.path == '/api/jarvis-voice/summary':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            view = VOICE_SUMMARIES.view(parse_qs(parsed.query).get('id', [''])[0])
            self._json_response(200 if view else 404, view or {'error': 'unknown_conversation'})
            return
        if parsed.path == '/api/jarvis-voice/status':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            self._json_response(200, jarvis_voice.status())
            return
        if parsed.path == '/api/jarvis-voice/ask':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            if parse_qs(parsed.query).get('active') == ['1']:
                self._json_response(200, {'items': jarvis_voice.jobs().active()})
                return
            job = jarvis_voice.jobs().get(parse_qs(parsed.query).get('id', [''])[0])
            self._json_response(200 if job else 404, job or {'error': 'unknown_job'})
            return
        if parsed.path == '/api/rules':
            # Owner sees the files; anyone else only how many there are. Never writes.
            try:
                self._json_response(200, rules_library.projection(HOME, owner=self._decision_owner_authorized()))
            except OSError:
                self._json_response(200, {'ok': False, 'state': 'unavailable', 'reason': 'rules_unreadable'})
            return
        if self._serve_docxx_info_page(parsed.path):
            return
        if parsed.path == '/api/docxx':
            owner = self._decision_owner_authorized()
            decisions = docxx_load_decisions(docxx_decisions_path(HOME)) if owner else None
            suggestions = docxx_load_suggestions(docxx_suggestions_path(HOME)) if owner else None
            self._json_response(200, docxx_projection(docxx_state_path(HOME), owner=owner, decisions=decisions,
                                                      suggestions=suggestions))
            return
        if parsed.path == '/api/weekly':
            # Owner sees the weeks; anyone else only how many there are.
            try:
                self._json_response(200, _weekly_payload(self._decision_owner_authorized()))
            except OSError:
                self._json_response(200, {'ok': False, 'state': 'unavailable', 'reason': 'weekly_unreadable'})
            return
        if parsed.path == '/api/docxx/folders':
            if not self._decision_owner_authorized():
                self._json_response(200, {'state': 'owner_required'})
                return
            self._json_response(200, docxx_folders(docxx_state_path(HOME), docxx_decisions_path(HOME)))
            return
        if parsed.path == '/api/docxx/search':
            owner = self._decision_owner_authorized()
            query = parse_qs(parsed.query, keep_blank_values=True)
            self._json_response(200, docxx_search(docxx_state_path(HOME), query.get('q', [''])[0], owner=owner))
            return
        if parsed.path == '/api/context-library':
            owner = self._decision_owner_authorized()
            query = parse_qs(parsed.query, keep_blank_values=True)
            catalog = _context_catalog_path()
            self._json_response(200, context_library_projection(
                catalog, owner=owner, query=query.get('q', [''])[0],
                source=query.get('source', [''])[0], kind=query.get('kind', [''])[0],
                record_id=query.get('id', [None])[0]))
            return
        if parsed.path == '/api/call-tasks':
            # Tasks from calls with their call, project and status (Mark 2026-11-25). Owner only.
            self._json_response(200, call_tasks_projection(call_tasks_dir(HOME), owner=self._decision_owner_authorized()))
            return
        if parsed.path == '/api/orange-audio':
            # Orange Audio + Granola meetings (Mark 2026-11-23). Owner only; the catalog lives in ~/.agent-bridge,
            # which static serving already refuses.
            owner = self._decision_owner_authorized()
            query = parse_qs(parsed.query, keep_blank_values=True)
            self._json_response(200, orange_audio_projection(
                orange_audio_path(HOME), owner=owner, query=query.get('q', [''])[0],
                meeting_id=query.get('id', [None])[0]))
            return
        if parsed.path == '/api/platform-resources':
            owner = self._decision_owner_authorized()
            registry = JARVIS_VAULT_ROOT / "35-Systems" / "PORTFOLIO-REGISTRY.json"
            self._json_response(200, platform_resources_projection(registry, owner=owner))
            return
        if parsed.path == '/api/work-tools':
            # GitHub, Linear and Notion on «Платформы» (Mark 2026-10-29). Links for everyone,
            # short live lists (titles and links only) for the owner.
            self._json_response(200, work_tools_projection(owner=self._decision_owner_authorized()))
            return
        if parsed.path == '/api/site-version':
            self._json_response(200, _site_version())
            return
        if parsed.path == '/api/machine-layout':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            self._json_response(200, {'state': 'ready', **load_layout(MACHINE_LAYOUT_FILE)})
            return
        if parsed.path == '/api/ui-prefs':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            self._json_response(200, {'state': 'ready', **load_ui_prefs(UI_PREFS_FILE)})
            return
        if parsed.path == '/api/platform-edits':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required', 'edits': {}})
                return
            self._json_response(200, {'state': 'ready', **load_edits(PLATFORM_EDITS_FILE)})
            return
        if parsed.path == '/api/platform-cards':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required', 'cards': []})
                return
            try:
                record = load_cards(PLATFORM_CARDS_FILE)
            except OSError:
                self._json_response(503, {'error': 'platform_cards_unavailable', 'state': 'unavailable', 'cards': []})
                return
            self._json_response(200, {'state': 'ready', **record})
            return
        if parsed.path == '/api/media/linkedin':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            self._json_response(200, media_linkedin.overview())
            return
        if parsed.path == '/api/media/linkedin/image':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            self._handle_media_linkedin_image(parse_qs(parsed.query).get('id', [''])[0])
            return
        if parsed.path == '/api/rent':
            # Max 2026-12-25: «Аренда», статистика объявлений и кто написал. Owner only: tenants' names and messages.
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            self._json_response(200, rent_view.overview())
            return
        if parsed.path == '/api/telephony':
            # Mark 2026-12-03: «Телефония», all his SIM cards. Owner only: numbers and balances.
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            self._json_response(200, telephony_view.overview())
            return
        if parsed.path == '/api/call-chat':
            # «Спросить по звонку»: a live call, a meeting or the home list, with its chat. Owner only.
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            self._json_response(200, call_chat.view(
                query, meetings=orange_meetings(orange_audio_path(HOME)), live=call_chat.read_live(call_chat.live_dir(HOME)),
                chats=call_chat.chats_dir(HOME)))
            return
        if parsed.path == '/api/call-chat/job':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            job = CALL_CHAT.get(parse_qs(parsed.query).get('id', [''])[0])
            self._json_response(200 if job else 404, job or {'error': 'unknown_question'})
            return
        if parsed.path == '/api/assistant':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            job = CC_ASSISTANT.get(parse_qs(parsed.query).get('id', [''])[0])
            self._json_response(200 if job else 404, job or {'error': 'unknown_question'})
            return
        if parsed.path == '/api/iterations':
            # «Итерации» плана жизни: неделя, месяц, год, 5 лет, видение. Owner only.
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            self._json_response(200, iterations_view.overview())
            return
        if parsed.path == '/api/today':
            # Max 2026-12-06: «Сегодня» — погода, главные дела, уровни Тело · Дела · Общение из данных Jarvis.
            # Owner only; читает файлы Jarvis и ничего в них не меняет.
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            self._json_response(200, today_view.overview())
            return
        if parsed.path == '/api/logo':
            # Max 2026-12-28: значки организаций в «Деньгах». Только сайты из org_logos.ORGS, значок из кэша на диске;
            # нет значка — 404, страница оставляет буквы. Данных Макса здесь нет: на вход — название известной организации.
            name = (parse_qs(parsed.query).get('n') or [''])[0]
            got = org_logos.logo(name)
            if not got:
                self.send_response(404)
                self.send_header('Content-Length', '0')
                self.send_header('Cache-Control', 'public, max-age=3600')
                self.end_headers()
                return
            body, kind = got
            self.send_response(200)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'public, max-age=604800')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; sandbox")
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == '/api/money':
            # Max 2026-12-03: подписки из почты и траты из SMS банков. Owner only, read only.
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            self._json_response(200, money_view.overview())
            return
        if parsed.path == '/api/media/personal':
            # Mark 2026-11-24: «личные медиа», his own published generations. Owner only.
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required', 'items': []})
                return
            self._json_response(200, media_personal.overview())
            return
        if parsed.path == '/api/media/personal/file':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            self._handle_media_personal_file(parse_qs(parsed.query).get('id', [''])[0])
            return
        if parsed.path == '/api/media/factory/channel-directory':
            self._handle_media_channel_directory()
            return
        if parsed.path in MEDIA_SCHEDULE_ROUTES:
            self._handle_media_schedule(platform=MEDIA_SCHEDULE_ROUTES[parsed.path])
            return
        if parsed.path == '/api/media/factory/schedule/image':
            self._handle_media_schedule_image(parse_qs(parsed.query))
            return
        if parsed.path == '/api/media/day-report':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            period = parse_qs(parsed.query).get('period', ['today'])[0]
            if period not in ('today', 'yesterday'):
                self._json_response(400, {'error': 'invalid_period'})
                return
            try:
                self._json_response(200, media_day_report.overview(period))
            except (OSError, sqlite3.Error):
                self._json_response(503, {'error': 'day_report_unavailable'})
            return
        if parsed.path == '/api/media/growth':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            query = parse_qs(parsed.query)
            filters = {name: query[name][0] for name in ('snapshot', 'period', 'brand', 'network', 'form', 'experiment') if name in query}
            self._json_response(200, media_growth.overview(**filters))
            return
        if parsed.path == '/api/media/manual':
            self._handle_media_manual(period=parse_qs(parsed.query).get('period', ['current'])[0])
            return
        if parsed.path == '/api/media/factory':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            qs = parse_qs(parsed.query)
            self._json_response(200, media_factory.overview(
                platform=qs.get('platform', ['all'])[0],
                q=qs.get('q', [''])[0],
            ))
            return
        if parsed.path == '/api/media/factory/item':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            raw_id = parse_qs(parsed.query).get('id', [''])[0]
            if not raw_id.isdigit():
                self._json_response(400, {'error': 'invalid_id'})
                return
            try:
                self._json_response(200, media_factory.detail(int(raw_id)))
            except media_factory.FactoryError as error:
                self._json_response(error.status, {'error': error.message})
            return
        if parsed.path == '/api/media/factory/carousel-slide':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            qs = parse_qs(parsed.query)
            try:
                data = media_factory.carousel_slide(qs.get('id', [''])[0], qs.get('slide', [''])[0])
            except media_factory.FactoryError as error:
                self._json_response(error.status, {'error': error.message})
                return
            if data is None:
                self._json_response(404, {'error': 'slide_not_found'})
                return
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', len(data))
            self.send_header('Cache-Control', 'private, no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(data)
            return
        if parsed.path == '/api/media/factory/export.csv':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            qs = parse_qs(parsed.query)
            csv_bytes = media_factory.export_csv(
                platform=qs.get('platform', ['all'])[0],
                q=qs.get('q', [''])[0],
            )
            stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d')
            self.send_response(200)
            self.send_header('Content-Type', 'text/csv; charset=utf-8')
            self.send_header('Content-Disposition', f'attachment; filename="content-factory-{stamp}.csv"')
            self.send_header('Content-Length', len(csv_bytes))
            self.send_header('Cache-Control', 'private, no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(csv_bytes)
            return
        if parsed.path == '/api/claude-mode':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            self._json_response(200, _claude_mode_view())
            return
        if parsed.path == '/api/ru-vpn':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required'})
                return
            self._json_response(200, _ru_vpn_view())
            return
        if parsed.path == '/api/owner-todo':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required', 'items': []})
                return
            try:
                record = load_owner_todo(OWNER_TODO_FILE)
            except OSError:
                self._json_response(503, {'error': 'owner_todo_unavailable', 'state': 'unavailable', 'items': []})
                return
            self._json_response(200, {'state': 'ready', **record, 'runner': _agent_runner_status()})
            return
        if parsed.path == '/api/genealogy':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required'})
                return
            try:
                record = load_genealogy(GENEALOGY_FILE)
            except FileNotFoundError:
                self._json_response(404, {'error': 'genealogy_missing', 'state': 'missing'})
                return
            except (OSError, GenealogyUnavailable):
                self._json_response(503, {'error': 'genealogy_unavailable', 'state': 'unavailable'})
                return
            self._json_response(200, record)
            return
        if parsed.path == '/api/machines/repairs':
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required', 'entries': []})
                return
            try:
                record = load_repair_log(REPAIR_LOG_FILE)
            except OSError:
                self._json_response(503, {'error': 'repair_log_unavailable', 'state': 'unavailable', 'entries': []})
                return
            self._json_response(200, {'state': 'ready', **record})
            return
        if parsed.path == '/api/live-sessions':
            # Claude Code and Codex sessions open on Mark's Macs (Mark 2026-10-25). Owner only.
            if not self._decision_owner_authorized():
                self._json_response(401, {'error': 'owner_token_required', 'state': 'owner_required', 'sessions': []})
                return
            self._json_response(200, live_sessions_projection(
                LIVE_SESSIONS_DIR, replies_dir=LIVE_REPLIES_DIR, local_machine=LIVE_REPLY_MACHINE))
            return
        if parsed.path == '/api/work/board':
            # «Решения» as a kanban of sessions and PRs with their history (Mark 2026-12-07). Counts without the owner.
            self._json_response(200, work_board.projection(LIVE_SESSIONS_DIR, DAILY_WORK_DIR, owner=self._decision_owner_authorized(),
                                                                 pr_check=work_board.live_pr_check))
            return
        if parsed.path == '/api/shared-tasks':
            if not self._decision_owner_authorized():
                self._json_response(401, {'state': 'owner_required', 'tasks': []})
                return
            self._json_response(200, shared_task_board_projection())
            return
        if parsed.path == '/api/architecture':
            # «Архитектура» (Mark 2026-10-26): how the agent system on the Mac mini is wired and what
            # is confirmed live. Read-only and the same for every viewer: no paths, chat ids or task text.
            self._json_response(200, _architecture_payload())
            return
        if parsed.path == '/api/owner-projects':
            # Private project cards (status + document links) for MAIN MANAGER; owner only, same registry.
            owner = self._decision_owner_authorized()
            # The cloud registry can stall independently of the local aggregate.
            if parse_qs(parsed.query).get("view") == ["crm"]:
                # CRM opportunities by project; read only for the owner, nothing for anyone else.
                self._json_response(200, {"crm": crm_view(HOME)} if owner else {})
                return
            if parse_qs(parsed.query).get("view") == ["workspaces"]:
                self._json_response(200, {"workspaces": workspace_counts(HOME), "queue": mini_queue(HOME)} if owner else {})
                return
            registry = JARVIS_VAULT_ROOT / "35-Systems" / "PORTFOLIO-REGISTRY.json"
            self._json_response(200, owner_projects_projection(registry, owner=owner))
            return
        if parsed.path in {'/api/manager/decisions', '/api/manager/decisions/responses'}:
            self._handle_manager_decisions(responses=parsed.path.endswith('/responses'))
            return
        if parsed.path in {"/agent-dashboard.html", "/legacy-dashboard.html"}:
            self._redirect_legacy_dashboard()
            return
        if parsed.path == "/department-campus.html":
            body = _department_campus_document().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == '/api/jarvis/pipeline/status':
            self._handle_jarvis_pipeline_status(parsed)
            return
        if parsed.path == '/api/jarvis/pipeline/history':
            self._handle_jarvis_pipeline_history(parsed)
            return

        air_path = _air_proxy_path(parsed.path)
        pro_path = _pro_proxy_path(parsed.path)
        if self._is_public_request():
            if (
                parsed.path.startswith("/api/logs/")
                or (air_path and air_path.startswith("/api/logs/"))
                or (pro_path and pro_path.startswith("/api/logs/"))
            ):
                self._json_response(403, {"error": "public_logs_disabled"})
                return
            if (
                parsed.path not in PUBLIC_API_PATHS
                and parsed.path not in PUBLIC_LOCAL_PATHS
                and parsed.path not in PUBLIC_BRIDGE_PATHS
                and air_path not in PUBLIC_API_PATHS
                and pro_path not in PUBLIC_API_PATHS
                and parsed.path not in PUBLIC_FILE_PATHS
            ):
                self.send_error(404)
                return

        if air_path:
            try:
                suffix = f"?{parsed.query}" if parsed.query else ""
                data = _air_health_request("GET", f"{air_path}{suffix}")
                if self._is_public_request():
                    data = _public_dashboard_payload(data)
                self._json_response(200, data)
            except Exception as e:
                self._json_response(502, {"error": str(e)})
            return
        if pro_path:
            try:
                suffix = f"?{parsed.query}" if parsed.query else ""
                data = _pro_health_request("GET", f"{pro_path}{suffix}")
                if self._is_public_request():
                    data = _public_dashboard_payload(data)
                self._json_response(200, data)
            except Exception as e:
                self._json_response(502, {"error": str(e)})
            return

        if parsed.path == '/api/local-services':
            self._json_response(200, _local_service_snapshot())
            return
        if parsed.path == '/api/health':
            try:
                suffix = f"?{parsed.query}" if parsed.query else ""
                data = _health_request("GET", f"{parsed.path}{suffix}")
                if self._is_public_request():
                    data = _public_dashboard_payload(data)
                else:
                    data["agent_auth"] = _agent_auth_snapshot()
                self._json_response(200, data)
            except Exception as e:
                self._json_response(502, {"error": str(e)})
            return
        if parsed.path in PUBLIC_API_PATHS or (not self._is_public_request() and parsed.path.startswith('/api/logs/')):
            try:
                suffix = f"?{parsed.query}" if parsed.query else ""
                data = _health_request("GET", f"{parsed.path}{suffix}")
                if parsed.path in {"/api/all", "/api/services/detailed"}:
                    data = _mini_services_payload(data, include_unlisted=self._decision_owner_authorized())
                if self._is_public_request():
                    data = _public_dashboard_payload(data)
                self._json_response(200, data)
            except Exception as e:
                self._json_response(502, {"error": str(e)})
            return
        if parsed.path == '/api/manager/departments':
            try:
                data = _bridge_request("GET", "/api/tasks?limit=24&include_messages=1")
                if self._dashboard_run_authorized():
                    payload = _department_campus_payload(data, owner_view=True)
                else:
                    payload = _department_campus_payload(data)
                payload = apply_campus_archive(payload, CAMPUS_ARCHIVE_FILE, now=datetime.now(timezone.utc))
                self._json_response(200, payload)
            except Exception:
                self._json_response(
                    200,
                    department_campus_projection(None, now=datetime.now(timezone.utc)),
                )
            return
        if parsed.path == '/api/work/daily':
            self._handle_daily_work(parsed)
            return
        if parsed.path == '/api/infra/changes':
            self._handle_infra_changes(parsed)
            return
        if parsed.path == '/api/machines/care':
            # Owner only: process names, firewall and update lists stay off the public page.
            machine = (parse_qs(parsed.query).get('machine') or ['macbook-pro'])[0]
            self._json_response(200, care_projection(MAC_CARE_DIR, machine, owner=self._dashboard_run_authorized()))
            return
        if parsed.path == '/api/env/routing':
            # Counts for everyone; task titles and links only for the owner.
            self._json_response(200, env_routing_projection(
                ENV_ROUTING_FILE, owner=self._dashboard_run_authorized(), offrys_ci_path=OFFRYS_CI_ADMISSION_FILE))
            return
        if parsed.path == '/api/frame/health':
            # Owner only, like machine care: service names and bead counts are not for the public page.
            self._json_response(200, frame_health_projection(FRAME_HEALTH_FILE, owner=self._dashboard_run_authorized()))
            return
        if parsed.path == '/api/growth':
            self._handle_growth()
            return
        if parsed.path == '/api/manager/events':
            try:
                data = _bridge_request("GET", "/api/tasks?limit=24&include_messages=1")
                self._json_response(200, _manager_event_payload(data))
            except Exception:
                self._json_response(502, _manager_event_payload({}))
            return
        if parsed.path == '/api/bridge/tasks':
            suffix = parsed.query or "limit=12&include_messages=1"
            if "include_messages" not in suffix:
                suffix += "&include_messages=1"
            anonymous_public = self._is_public_request() and not self._dashboard_run_authorized()
            if anonymous_public:
                suffix = "limit=12&include_messages=0"
            try:
                data = _bridge_request("GET", f"/api/tasks?{suffix}")
                if anonymous_public:
                    data = _public_bridge_payload(data)
                self._json_response(200, data)
            except Exception as e:
                error = "bridge_unavailable" if self._is_public_request() else str(e)
                self._json_response(502, {"error": error, "tasks": []})
            return
        if parsed.path == '/api/bridge/status':
            try:
                data = _bridge_request("GET", "/api/status")
                if self._is_public_request():
                    data = _public_bridge_payload(data)
                self._json_response(200, data)
            except Exception as e:
                error = "bridge_unavailable" if self._is_public_request() else str(e)
                self._json_response(502, {"error": error, "tasks": {}})
            return
        if self.path == '/api/github/token':
            has_token = GITHUB_TOKEN_FILE.exists() and bool(GITHUB_TOKEN_FILE.read_text().strip())
            self._json_response(200, {"has_token": has_token})
            return
        if self.path == '/api/orchestrator':
            if ORCH_FILE.exists():
                data = json.loads(ORCH_FILE.read_text())
            else:
                data = {"mode": "claude-codex"}
            self._json_response(200, data)
            return
        if self.path == '/api/usage':
            data = json.loads(USAGE_FILE.read_text()) if USAGE_FILE.exists() else {}
            self._json_response(200, data)
            return
        if self.path == '/bookmarklets':
            self._serve_bookmarklets_page()
            return
        super().do_GET()

    def do_HEAD(self):
        parsed = urlsplit(self.path)
        if parsed.path in ('/', '/index.html'):
            self._serve_index(head=True)
            return
        if self._serve_docxx_info_page(parsed.path, head=True):
            return
        if parsed.path in {"/agent-dashboard.html", "/legacy-dashboard.html"}:
            self._redirect_legacy_dashboard()
            return
        super().do_HEAD()

    def do_DELETE(self):
        if self._is_public_request():
            self._json_response(403, {"error": "public_dashboard_read_only"})
            return

        if self.path == '/api/github/token':
            try:
                if GITHUB_TOKEN_FILE.exists():
                    GITHUB_TOKEN_FILE.unlink()
            except Exception:
                pass
            self._json_response(200, {"status": "ok"})
            return
        self._json_response(404, {"error": "not found"})

    def _serve_bookmarklets_page(self):
        html = """<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Usage Bookmarklets</title>
<style>
body{background:#0d1117;color:#c9d1d9;font-family:system-ui;max-width:700px;margin:2rem auto;padding:1rem}
h1{color:#ff6b35;font-size:1.5rem}
.bm{display:inline-block;padding:0.8rem 1.5rem;margin:0.5rem;border-radius:8px;
font-weight:700;font-size:1rem;text-decoration:none;cursor:grab}
.bm-claude{background:#ff6b35;color:#000}
.bm-codex{background:#3fb950;color:#000}
code{background:rgba(255,255,255,0.1);padding:0.2rem 0.5rem;border-radius:4px;font-size:0.85rem}
.step{margin:1rem 0;padding:0.75rem;border-left:3px solid #ff6b35;background:rgba(255,255,255,0.02)}
.step b{color:#ff6b35}
</style></head><body>
<h1>Usage Tracker Bookmarklets</h1>
<p>Drag these buttons to your bookmarks bar:</p>

<a class="bm bm-claude" href="javascript:void(function(){var d=document.body.innerText,p=d.match(/(\\d+(?:\\.\\d+)?)\\s*%/g),a=d.match(/\\$([\\d,.]+)/g);var pct=prompt('Claude usage %:',p?p[0].replace('%',''):'');if(!pct)return;var amt=prompt('Amount spent (e.g. $67):',a&&a[0]?a[0]:'');var lim=prompt('Plan limit:','200');var res=prompt('Resets on:','');fetch('http://localhost:7777/api/usage',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({agent:'claude',pct:parseFloat(pct),amount:amt||'',limit:lim||'200',resets:res||''})}).then(r=>r.json()).then(j=>alert('Claude updated: '+j.pct+'%')).catch(e=>alert('Error: '+e));}())">📊 Claude Usage</a>

<a class="bm bm-codex" href="javascript:void(function(){var d=document.body.innerText,p=d.match(/(\\d+(?:\\.\\d+)?)\\s*%/g),a=d.match(/\\$([\\d,.]+)/g);var pct=prompt('Codex usage %:',p?p[0].replace('%',''):'');if(!pct)return;var amt=prompt('Amount spent (e.g. $24):',a&&a[0]?a[0]:'');var lim=prompt('Plan limit:','200');var res=prompt('Resets on:','');fetch('http://localhost:7777/api/usage',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({agent:'codex',pct:parseFloat(pct),amount:amt||'',limit:lim||'200',resets:res||''})}).then(r=>r.json()).then(j=>alert('Codex updated: '+j.pct+'%')).catch(e=>alert('Error: '+e));}())">📊 Codex Usage</a>

<h2>How to use</h2>
<div class="step"><b>1.</b> Drag the button above to your bookmarks bar</div>
<div class="step"><b>2.</b> Open <code>claude.ai/settings/usage</code> or <code>chatgpt.com/codex/settings/usage</code></div>
<div class="step"><b>3.</b> Click the bookmarklet — it reads numbers from the page and pre-fills them</div>
<div class="step"><b>4.</b> Confirm → data sent to dashboard, auto-rebuilds</div>

<h2>Or use CLI</h2>
<pre style="background:rgba(255,255,255,0.05);padding:1rem;border-radius:8px">
python3 ~/scripts/orchestrator_tokens.py update claude 67 '$134' '200' 'Apr 15'
python3 ~/scripts/orchestrator_tokens.py update codex 23 '$46' '200' 'Apr 15'
</pre>
</body></html>"""
        body = html.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', len(body))
        self.end_headers()
        self.wfile.write(body)

    def _json_response(self, code, data, headers=None):
        body, zipped = gzip_body(json.dumps(data).encode(), self.headers.get('Accept-Encoding'))
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', len(body))
        if zipped:
            self.send_header('Content-Encoding', 'gzip')
        self.send_header('Vary', 'Accept-Encoding')
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header('Cache-Control', 'no-store, no-cache, max-age=0, must-revalidate')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')
        self.send_header('Access-Control-Allow-Origin', self._cors_origin())
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-Dashboard-Run-Token')
        self.end_headers()
        self.wfile.write(body)

    def _serve_index(self, *, head: bool = False) -> None:
        """The page itself: from memory, gzip, and 304 when the browser already has this version."""
        try:
            page = INDEX_PAGE.load()
        except OSError:
            self.send_error(404)
            return
        if etag_matches(self.headers.get('If-None-Match'), page.etag):
            self.send_response(304)
            self.send_header('ETag', page.etag)
            self.send_header('Vary', 'Accept-Encoding')
            self.end_headers()
            return
        body, zipped = page.body(self.headers.get('Accept-Encoding'))
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        if zipped:
            self.send_header('Content-Encoding', 'gzip')
        self.send_header('Vary', 'Accept-Encoding')
        self.send_header('ETag', page.etag)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def end_headers(self):
        parsed = urlsplit(self.path)
        if parsed.path in {"/", "/index.html"}:
            # Revalidate on every load (a new deploy shows at once) but let an unchanged page come back as 304.
            self.send_header("Cache-Control", "no-cache, must-revalidate")
        elif parsed.path in {"/agent-dashboard.html", "/legacy-dashboard.html"}:
            self.send_header("Cache-Control", "no-store, no-cache, max-age=0, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        else:
            self.send_header('Cache-Control', 'no-cache')
        self.send_header('Access-Control-Allow-Origin', self._cors_origin())
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-Dashboard-Run-Token')
        super().end_headers()

    def log_message(self, format, *args):
        pass

AGENT_TASK_RUNNER_LABEL = "com.pirajoke.agent-task-runner"


def _start_live_reply(request_id, start=subprocess.Popen):
    """Run live_session_reply.py for one answer, apart from the server, so a long Codex turn holds nothing."""
    try:
        start([sys.executable, str(LIVE_REPLY_RUNNER), request_id, "--dir", str(LIVE_REPLIES_DIR)],
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
              start_new_session=True, cwd=str(LIVE_REPLY_RUNNER.parent))
        return True
    except OSError:
        return False


def _kick_agent_runner(start=subprocess.Popen):
    """Start the agent runner right away; launchd ignores this while it is already running."""
    try:
        start(["launchctl", "kickstart", f"gui/{os.getuid()}/{AGENT_TASK_RUNNER_LABEL}"],
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False  # No launchctl (not the Mac mini): the 5-minute tick still picks it up.


def _agent_runner_status(status_file=None):
    """When the agent runner last ran and whether it could (owner-only, «Ждёт тебя»)."""
    try:
        data = json.loads((status_file or AGENT_TASK_STATUS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"state": "unknown"}
    if not isinstance(data, dict):
        return {"state": "unknown"}
    reason = str(data.get("reason") or "")
    known = next((code for code in ("claude_not_found", "claude_auth_failed", "todo_unreadable") if reason.startswith(code)), None)
    return {"state": "ok" if data.get("ok") else "error", "last_run": str(data.get("last_run") or "")[:20],
            **({"reason": known or "other"} if not data.get("ok") else {})}


def _site_version(state_file: Path | None = None) -> dict:
    """When the site code last went live, for «Сайт обновлён …» and the refresh prompt.

    auto_deploy.py sets deployed_at only on a real deploy (or deploy_to_scripts.sh);
    commits that touch only generated files move deployed_sha but not this time,
    so an open tab is not asked to refresh after every data rebuild.
    """
    unknown = {"state": "unknown", "version": None, "deployed_at": None}
    try:
        state = json.loads((state_file or AUTO_DEPLOY_STATE_FILE).read_text())
        deployed_at = datetime.fromisoformat(str(state["deployed_at"]).replace("Z", "+00:00"))
    except (OSError, ValueError, TypeError, KeyError):
        return unknown
    if deployed_at.tzinfo is None:
        return unknown
    stamp = deployed_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"state": "ready", "version": stamp, "deployed_at": stamp}


def _github_api_request(token, method, url, payload=None):
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw) if raw else {}


def _github_commit(token, repo, path, message, data):
    base_url = f"https://api.github.com/repos/{repo}/contents/{path}"
    sha = None
    try:
        existing = _github_api_request(token, "GET", base_url)
        sha = existing.get("sha")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise

    encoded = base64.b64encode(
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    body = {
        "message": message,
        "content": encoded,
    }
    if sha:
        body["sha"] = sha
    _github_api_request(token, "PUT", base_url, body)
    return True


class DashboardHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    # Очередь подключений: страница при открытии шлёт пачку из ~50 запросов, а очередь Python по умолчанию — 5;
    # под нагрузкой лишние подключения сбрасывались и страница не грузилась. 128 = kern.ipc.somaxconn на macOS.
    request_queue_size = 128


if __name__ == '__main__':
    server = DashboardHTTPServer(('127.0.0.1', PORT), Handler)
    threading.Thread(target=personal_kanban_warm, daemon=True).start()
    CC_DIGEST.start()
    print(f"Dashboard server on http://localhost:{PORT}")
    server.serve_forever()
