#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC_DIR="$REPO_DIR/builder"
source "$SRC_DIR/launchd/install_agent.sh"
SCRIPTS_DIR="${DASHBOARD_SCRIPTS_DIR:-$HOME/scripts}"
PUBLIC_ASSETS_DIR="${DASHBOARD_PUBLIC_ASSETS_DIR:-$HOME/dashboard-assets}"
MAC_MINI_DASHBOARD_DIR="${MAC_MINI_DASHBOARD_DIR:-$HOME/mac-mini-dashboard}"
LOCAL_BIN_DIR="${DASHBOARD_LOCAL_BIN_DIR:-$HOME/.local/bin}"
SERVER_LABEL="${DASHBOARD_SERVER_LABEL:-com.pirajoke.dashboard-server-m4}"
SERVER_PLIST="$HOME/Library/LaunchAgents/$SERVER_LABEL.plist"

mkdir -p "$SCRIPTS_DIR/dashboard_builder" "$SCRIPTS_DIR/dashboard-assets" "$PUBLIC_ASSETS_DIR" "$MAC_MINI_DASHBOARD_DIR" "$LOCAL_BIN_DIR"

cp "$SRC_DIR/build-agent-dashboard.py" "$SCRIPTS_DIR/build-agent-dashboard.py"
cp "$SRC_DIR/dashboard-rebuild.sh" "$SCRIPTS_DIR/dashboard-rebuild.sh"
cp "$SRC_DIR/dashboard-server-m4.py" "$SCRIPTS_DIR/dashboard-server-m4.py"
cp "$SRC_DIR/jarvis-agent-pipeline" "$SCRIPTS_DIR/jarvis-agent-pipeline"
cp "$SRC_DIR/jarvis-pixel-agent-event" "$SCRIPTS_DIR/jarvis-pixel-agent-event"
cp "$SRC_DIR/main_manager_status_publisher.py" "$SCRIPTS_DIR/main_manager_status_publisher.py"
cp "$SRC_DIR/daily_work_collector.py" "$SCRIPTS_DIR/daily_work_collector.py"
cp "$SRC_DIR/infra_change_collector.py" "$SCRIPTS_DIR/infra_change_collector.py"
cp "$SRC_DIR/live_sessions_collector.py" "$SCRIPTS_DIR/live_sessions_collector.py"
cp "$SRC_DIR/live_session_reply.py" "$SCRIPTS_DIR/live_session_reply.py"
cp "$SRC_DIR/media_direct_publish.py" "$SCRIPTS_DIR/media_direct_publish.py"
cp "$SRC_DIR/media_schedule_worker.py" "$SCRIPTS_DIR/media_schedule_worker.py"
cp "$SRC_DIR/media_day_report.py" "$SCRIPTS_DIR/media_day_report.py"
cp "$SRC_DIR/media_stats.py" "$SCRIPTS_DIR/media_stats.py"
cp "$SRC_DIR/media_buffer_setup.py" "$SCRIPTS_DIR/media_buffer_setup.py"
cp "$SRC_DIR/daily_work_summarizer.py" "$SCRIPTS_DIR/daily_work_summarizer.py"
cp "$SRC_DIR/auto_deploy.py" "$SCRIPTS_DIR/auto_deploy.py"
cp "$SRC_DIR/launchd_watchdog.py" "$SCRIPTS_DIR/launchd_watchdog.py"
cp "$SRC_DIR/owner_project_card.py" "$SCRIPTS_DIR/owner_project_card.py"
cp "$SRC_DIR/weekly_digest.py" "$SCRIPTS_DIR/weekly_digest.py"
cp "$SRC_DIR/daily_digest.py" "$SCRIPTS_DIR/daily_digest.py"
cp "$SRC_DIR/agent_task_runner.py" "$SCRIPTS_DIR/agent_task_runner.py"
cp "$SRC_DIR/context_retell.py" "$SCRIPTS_DIR/context_retell.py"
cp "$SRC_DIR/docxx_suggest.py" "$SCRIPTS_DIR/docxx_suggest.py"
cp "$SRC_DIR/claude_mode_switch.py" "$SCRIPTS_DIR/claude_mode_switch.py"
cp "$SRC_DIR/ru_vpn_switch.py" "$SCRIPTS_DIR/ru_vpn_switch.py"
cp "$SRC_DIR/retire_job_mail.py" "$SCRIPTS_DIR/retire_job_mail.py"
cp "$SRC_DIR/mm-command-center-auth" "$LOCAL_BIN_DIR/mm-command-center-auth"
cp "$SRC_DIR/dashboard_builder/"*.py "$SCRIPTS_DIR/dashboard_builder/"
cp -R "$SRC_DIR/twitter_text" "$SCRIPTS_DIR/"

# Register tools when this is the host of the existing Jarvis profile.
# The running Telegram gateway loads the config on its next coordinated reload.
if [[ -f "$HOME/.hermes/profiles/jarvis/config.yaml" ]]; then
  uv_bin="$(PATH="$LOCAL_BIN_DIR:/opt/homebrew/bin:$PATH" command -v uv || true)"
  if [[ -n "$uv_bin" ]]; then
    if ! PATH="$(dirname "$uv_bin"):$PATH" UV_HTTP_TIMEOUT=15 UV_HTTP_RETRIES=1 \
        "$uv_bin" run --script "$SCRIPTS_DIR/dashboard_builder/kanban_setup.py"; then
      echo "Command Center MCP registration pending; inspect the Jarvis profile." >&2
    fi
  else
    echo "Command Center MCP registration pending; uv was not found." >&2
  fi
fi
cp "$SRC_DIR/dashboard-assets/style.css" "$SCRIPTS_DIR/dashboard-assets/style.css"
cp "$SRC_DIR/dashboard-assets/script.js" "$SCRIPTS_DIR/dashboard-assets/script.js"
cp "$SRC_DIR/dashboard-assets/ai-town-32x32folk.png" "$SCRIPTS_DIR/dashboard-assets/ai-town-32x32folk.png"
cp "$SRC_DIR/dashboard-assets/ai-town-32x32folk.png" "$PUBLIC_ASSETS_DIR/ai-town-32x32folk.png"
cp "$SRC_DIR/dashboard-assets/pixel-verse-campus-bg.webp" "$PUBLIC_ASSETS_DIR/pixel-verse-campus-bg.webp"
cp "$SRC_DIR/dashboard-assets/three.module.min.js" "$PUBLIC_ASSETS_DIR/three.module.min.js"
for asset in manifest.json icon-192.png icon-512.png apple-touch-icon.png favicon-32.png doto-latin.woff2 hokusai-great-wave.webp hokusai-red-fuji.webp; do
  cp "$SRC_DIR/dashboard-assets/$asset" "$PUBLIC_ASSETS_DIR/$asset"
done

if [[ -f "$SRC_DIR/mac-mini-dashboard/index.html" ]]; then
  cp "$SRC_DIR/mac-mini-dashboard/index.html" "$MAC_MINI_DASHBOARD_DIR/index.html"
fi

chmod +x "$SCRIPTS_DIR/dashboard-rebuild.sh"
chmod +x "$SCRIPTS_DIR/jarvis-agent-pipeline"
chmod +x "$SCRIPTS_DIR/jarvis-pixel-agent-event"
chmod +x "$LOCAL_BIN_DIR/mm-command-center-auth"

cd "$SCRIPTS_DIR"
python3 -m py_compile build-agent-dashboard.py dashboard-server-m4.py main_manager_status_publisher.py daily_work_collector.py infra_change_collector.py daily_work_summarizer.py auto_deploy.py launchd_watchdog.py dashboard_builder/*.py
python3 -m py_compile weekly_digest.py daily_digest.py
python3 -m py_compile agent_task_runner.py
python3 -m py_compile context_retell.py
python3 -m py_compile docxx_suggest.py
python3 -m py_compile claude_mode_switch.py ru_vpn_switch.py
python3 -m py_compile retire_job_mail.py
python3 -m py_compile live_sessions_collector.py live_session_reply.py
python3 -m py_compile media_direct_publish.py media_schedule_worker.py media_day_report.py media_stats.py media_buffer_setup.py
python3 build-agent-dashboard.py

if [[ "${DASHBOARD_RESTART_SERVER:-1}" == "1" ]]; then
  if launchctl print "gui/$(id -u)/$SERVER_LABEL" >/dev/null 2>&1; then
    launchctl kickstart -k "gui/$(id -u)/$SERVER_LABEL"
  elif [[ -f "$SERVER_PLIST" ]]; then
    launchctl bootstrap "gui/$(id -u)" "$SERVER_PLIST"
  fi
fi

PUBLISHER_LABEL="com.pirajoke.main-manager-status-publisher"
PUBLISHER_PLIST="$HOME/Library/LaunchAgents/$PUBLISHER_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_STATUS_PUBLISHER:-1}" == "1" ]]; then
  mkdir -p "$HOME/Library/Logs/main-manager-status-publisher"
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" \
    "$SRC_DIR/launchd/$PUBLISHER_LABEL.plist.template" > "$PUBLISHER_PLIST.tmp"
  plutil -lint "$PUBLISHER_PLIST.tmp" >/dev/null
  install_launchd_agent "$PUBLISHER_PLIST.tmp" "$PUBLISHER_PLIST" "$PUBLISHER_LABEL"
fi

if [[ "${DASHBOARD_INSTALL_DAILY_WORK:-1}" == "1" ]]; then
  DAILY_WORK_INSTALL_DIR="$SCRIPTS_DIR" "$SRC_DIR/install_daily_work_collector.sh" --machine mac-mini --github --summaries
fi

# Monday digest of last week's work in Telegram (Mark 2026-10-22). Sends only once Mark has saved
# ~/.agent-bridge/telegram_digest.json; until then it writes the text to ~/.agent-bridge/weekly-digest/.
DIGEST_LABEL="com.pirajoke.weekly-digest"
DIGEST_PLIST="$HOME/Library/LaunchAgents/$DIGEST_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_WEEKLY_DIGEST:-1}" == "1" ]]; then
  mkdir -p "$HOME/Library/Logs/$DIGEST_LABEL"
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" \
    "$SRC_DIR/launchd/$DIGEST_LABEL.plist.template" > "$DIGEST_PLIST.tmp"
  plutil -lint "$DIGEST_PLIST.tmp" >/dev/null
  install_launchd_agent "$DIGEST_PLIST.tmp" "$DIGEST_PLIST" "$DIGEST_LABEL"
fi

# Evening summary of the day in Telegram, every day at 21:30 so it arrives by 22:00 (Mark 2026-10-23).
# Same Telegram settings as the Monday digest; without them it only writes ~/.agent-bridge/daily-digest/.
DAILY_DIGEST_LABEL="com.pirajoke.daily-digest"
DAILY_DIGEST_PLIST="$HOME/Library/LaunchAgents/$DAILY_DIGEST_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_DAILY_DIGEST:-1}" == "1" ]]; then
  mkdir -p "$HOME/Library/Logs/$DAILY_DIGEST_LABEL"
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" \
    "$SRC_DIR/launchd/$DAILY_DIGEST_LABEL.plist.template" > "$DAILY_DIGEST_PLIST.tmp"
  plutil -lint "$DAILY_DIGEST_PLIST.tmp" >/dev/null
  install_launchd_agent "$DAILY_DIGEST_PLIST.tmp" "$DAILY_DIGEST_PLIST" "$DAILY_DIGEST_LABEL"
fi

# Agents take things off Mark's «Ждёт тебя» list (Mark 2026-10-23: «включай исполнителя агентов на
# Mac mini»). Every 5 minutes, one item at a time, a draft PR or a report at most; see agent_task_runner.py.
RUNNER_LABEL="com.pirajoke.agent-task-runner"
RUNNER_PLIST="$HOME/Library/LaunchAgents/$RUNNER_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_AGENT_TASK_RUNNER:-1}" == "1" ]]; then
  mkdir -p "$HOME/Library/Logs/$RUNNER_LABEL"
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" \
    "$SRC_DIR/launchd/$RUNNER_LABEL.plist.template" > "$RUNNER_PLIST.tmp"
  plutil -lint "$RUNNER_PLIST.tmp" >/dev/null
  install_launchd_agent "$RUNNER_PLIST.tmp" "$RUNNER_PLIST" "$RUNNER_LABEL"
fi

# Контекст in plain Russian (Mark 2026-10-25: English agent updates were «невозможно читать»).
# Every 10 minutes new updates get a short Russian retelling; see context_retell.py.
RETELL_LABEL="com.pirajoke.context-retell"
RETELL_PLIST="$HOME/Library/LaunchAgents/$RETELL_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_CONTEXT_RETELL:-1}" == "1" ]]; then
  mkdir -p "$HOME/Library/Logs/$RETELL_LABEL"
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" \
    "$SRC_DIR/launchd/$RETELL_LABEL.plist.template" > "$RETELL_PLIST.tmp"
  plutil -lint "$RETELL_PLIST.tmp" >/dev/null
  install_launchd_agent "$RETELL_PLIST.tmp" "$RETELL_PLIST" "$RETELL_LABEL"
fi

# Folder suggestions for «Нужен разбор» documents (Mark 2026-10-26: «смотреть по контексту»).
# Every 10 minutes new review documents get one folder from the library, «мусор» or nothing.
SUGGEST_LABEL="com.pirajoke.docxx-suggest"
SUGGEST_PLIST="$HOME/Library/LaunchAgents/$SUGGEST_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_DOCXX_SUGGEST:-1}" == "1" ]]; then
  mkdir -p "$HOME/Library/Logs/$SUGGEST_LABEL"
  # The library sits on Google Drive: macOS lets the job read it only through hq-runner, which holds
  # Full Disk Access for allowlisted scripts (HQ#70, 21.11). Without the runner, plain python3 as before.
  SUGGEST_LAUNCHER="/usr/bin/python3"
  if [[ -x "$HOME/Applications/hq-runner/hq-runner" ]]; then
    SUGGEST_LAUNCHER="$HOME/Applications/hq-runner/hq-runner"
  fi
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" -e "s|__DOCXX_LAUNCHER__|$SUGGEST_LAUNCHER|g" \
    "$SRC_DIR/launchd/$SUGGEST_LABEL.plist.template" > "$SUGGEST_PLIST.tmp"
  plutil -lint "$SUGGEST_PLIST.tmp" >/dev/null
  install_launchd_agent "$SUGGEST_PLIST.tmp" "$SUGGEST_PLIST" "$SUGGEST_LABEL"
fi

# Claude Code permission mode switch for Command Center → Архитектура (Mark 2026-11-17). launchd runs it
# whenever the site drops a request into ~/.claude-mode/inbox, and every 5 minutes to keep the state fresh.
MODE_LABEL="com.pirajoke.claude-mode-switch"
MODE_PLIST="$HOME/Library/LaunchAgents/$MODE_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_CLAUDE_MODE_SWITCH:-1}" == "1" ]]; then
  mkdir -p "$HOME/Library/Logs/$MODE_LABEL" "$HOME/.claude-mode/inbox"
  chmod 700 "$HOME/.claude-mode"
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" \
    "$SRC_DIR/launchd/$MODE_LABEL.plist.template" > "$MODE_PLIST.tmp"
  plutil -lint "$MODE_PLIST.tmp" >/dev/null
  install_launchd_agent "$MODE_PLIST.tmp" "$MODE_PLIST" "$MODE_LABEL"
fi

# Russian route (Moscow VPN for .ru sites) for Command Center → Архитектура (Mark 2026-12-04). Same
# pattern as the Claude mode switch: the site drops a request into ~/.ru-vpn/inbox, launchd runs the switcher.
VPN_LABEL="com.pirajoke.ru-vpn-switch"
VPN_PLIST="$HOME/Library/LaunchAgents/$VPN_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_RU_VPN_SWITCH:-1}" == "1" ]]; then
  mkdir -p "$HOME/Library/Logs/$VPN_LABEL" "$HOME/.ru-vpn/inbox"
  chmod 700 "$HOME/.ru-vpn"
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" \
    "$SRC_DIR/launchd/$VPN_LABEL.plist.template" > "$VPN_PLIST.tmp"
  plutil -lint "$VPN_PLIST.tmp" >/dev/null
  install_launchd_agent "$VPN_PLIST.tmp" "$VPN_PLIST" "$VPN_LABEL"
fi

# Employer replies now live only in Job Radar's «Ответы» (Mark 2026-10-25). Stop Command Center's own
# watcher, hand its Gmail grant back to Google and drop the false «Ждёт тебя» items it made.
JOB_MAIL_LABEL="com.pirajoke.job-mail-watcher"
JOB_MAIL_PLIST="$HOME/Library/LaunchAgents/$JOB_MAIL_LABEL.plist"
if [[ -f "$JOB_MAIL_PLIST" ]] || launchctl print "gui/$(id -u)/$JOB_MAIL_LABEL" >/dev/null 2>&1; then
  launchctl bootout "gui/$(id -u)/$JOB_MAIL_LABEL" >/dev/null 2>&1 || true
  rm -f "$JOB_MAIL_PLIST"
fi
rm -f "$SCRIPTS_DIR/job_mail_watcher.py" "$SCRIPTS_DIR/dashboard_builder/job_mail.py"
if [[ -d "$HOME/.agent-bridge/job-mail" ]]; then
  python3 "$SCRIPTS_DIR/retire_job_mail.py" || true
fi

# Record what is deployed now, before agents with rollback checks start (RunAtLoad), so they see the new SHA.
DEPLOYED_SHA="${AUTO_DEPLOY_DEPLOYED_SHA:-$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || true)}"
if [[ -n "$DEPLOYED_SHA" ]]; then
  python3 "$SRC_DIR/auto_deploy.py" --record "$DEPLOYED_SHA"
fi

# Content Factory snapshots collector for Command Center → «Медиа» (2026-12-10). Every 30 minutes
# and at load, updates Telegram views, corp-media chains, and LinkedIn news-service items. Installed after
# the deployed commit is recorded so the RunAtLoad self-rollback check sees the new SHA.
MEDIA_FACTORY_COLLECT_LABEL="com.pirajoke.media-factory-collect"
MEDIA_FACTORY_COLLECT_PLIST="$HOME/Library/LaunchAgents/$MEDIA_FACTORY_COLLECT_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_MEDIA_FACTORY_COLLECT:-1}" == "1" ]] \
    && ! launchctl print-disabled "gui/$(id -u)" 2>/dev/null \
      | grep -Eq "\"$MEDIA_FACTORY_COLLECT_LABEL\" => (disabled|true)"; then
  cp "$SRC_DIR/media_factory_collector.py" "$SCRIPTS_DIR/media_factory_collector.py"
  python3 -m py_compile "$SCRIPTS_DIR/media_factory_collector.py"
  mkdir -p "$HOME/Library/Logs/$MEDIA_FACTORY_COLLECT_LABEL"
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" \
    "$SRC_DIR/launchd/$MEDIA_FACTORY_COLLECT_LABEL.plist.template" > "$MEDIA_FACTORY_COLLECT_PLIST.tmp"
  plutil -lint "$MEDIA_FACTORY_COLLECT_PLIST.tmp" >/dev/null
  install_launchd_agent "$MEDIA_FACTORY_COLLECT_PLIST.tmp" "$MEDIA_FACTORY_COLLECT_PLIST" "$MEDIA_FACTORY_COLLECT_LABEL"
fi

MEDIA_SCHEDULE_LABEL="com.pirajoke.media-schedule"
MEDIA_SCHEDULE_PLIST="$HOME/Library/LaunchAgents/$MEDIA_SCHEDULE_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_MEDIA_SCHEDULE:-1}" == "1" ]] \
    && ! launchctl print-disabled "gui/$(id -u)" 2>/dev/null \
      | grep -Eq "\"$MEDIA_SCHEDULE_LABEL\" => (disabled|true)"; then
  mkdir -p "$HOME/Library/Logs/$MEDIA_SCHEDULE_LABEL"
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" \
    "$SRC_DIR/launchd/$MEDIA_SCHEDULE_LABEL.plist.template" > "$MEDIA_SCHEDULE_PLIST.tmp"
  plutil -lint "$MEDIA_SCHEDULE_PLIST.tmp" >/dev/null
  install_launchd_agent "$MEDIA_SCHEDULE_PLIST.tmp" "$MEDIA_SCHEDULE_PLIST" "$MEDIA_SCHEDULE_LABEL"
fi

# After a power loss launchd may not load every service at login (2026-10-12). The watchdog loads
# back the services it has seen running; see launchd_watchdog.py. Installed after the deployed commit
# is recorded: the watchdog removes itself when that commit does not ship it (a rollback).
WATCHDOG_LABEL="com.pirajoke.launchd-watchdog"
WATCHDOG_PLIST="$HOME/Library/LaunchAgents/$WATCHDOG_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_LAUNCHD_WATCHDOG:-1}" == "1" ]]; then
  mkdir -p "$HOME/Library/Logs/$WATCHDOG_LABEL"
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" \
    "$SRC_DIR/launchd/$WATCHDOG_LABEL.plist.template" > "$WATCHDOG_PLIST.tmp"
  plutil -lint "$WATCHDOG_PLIST.tmp" >/dev/null
  install_launchd_agent "$WATCHDOG_PLIST.tmp" "$WATCHDOG_PLIST" "$WATCHDOG_LABEL"
fi

# Merged code reaches the site by itself: the auto-deploy agent watches main.
# It runs this script with DASHBOARD_INSTALL_AUTO_DEPLOY=0 so it never reloads itself mid-run.
AUTO_DEPLOY_LABEL="com.pirajoke.dashboard-auto-deploy"
AUTO_DEPLOY_PLIST="$HOME/Library/LaunchAgents/$AUTO_DEPLOY_LABEL.plist"
if [[ "${DASHBOARD_INSTALL_AUTO_DEPLOY:-1}" == "1" ]]; then
  mkdir -p "$HOME/Library/Logs/$AUTO_DEPLOY_LABEL"
  sed -e "s|__SCRIPTS_DIR__|$SCRIPTS_DIR|g" -e "s|__HOME__|$HOME|g" \
    "$SRC_DIR/launchd/$AUTO_DEPLOY_LABEL.plist.template" > "$AUTO_DEPLOY_PLIST.tmp"
  plutil -lint "$AUTO_DEPLOY_PLIST.tmp" >/dev/null
  install_launchd_agent "$AUTO_DEPLOY_PLIST.tmp" "$AUTO_DEPLOY_PLIST" "$AUTO_DEPLOY_LABEL"
fi

echo "Dashboard builder deployed to $SCRIPTS_DIR"
