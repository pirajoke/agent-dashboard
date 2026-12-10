#!/usr/bin/env python3
"""CPU-сторож for the MacBook Pro: finds what loads the processor, decides, explains.

Mark 2026-12-03 «чтобы советы давал или говорил что грузит … чтобы агент решал в
моменте и я видел в команд центре решения и историю». The old ``cpu-watchdog.sh``
only listed the three heaviest processes («BTLEServer 99%, WebContent 27%…»).
This one runs in its place (launchd ``com.mark.cpu-watchdog``, every 5 minutes,
through the ``~/scripts/cpu-watchdog.sh`` wrapper that ``deploy_macbook.sh`` writes)
and for every heavy process:

1. names the cause in plain words from a table of known macOS processes;
2. takes a safe, reversible step itself when one exists: restarts a stuck system
   daemon that launchd starts again (Bluetooth), or restarts Plaud / Google Drive,
   as the old script did. It never closes the owner's other apps and never kills a
   process that could lose work; for those it only advises;
3. sends one notification: cause, what it did, one recommendation;
4. checks on the next run whether the step helped;
5. keeps every decision in ``~/.agent-bridge/cpu-guard/events.json`` (14 days).
   ``mac_care_collector.py`` sends them to the Mac mini, where Command Center →
   Техника → MacBook Pro shows «CPU-сторож: решения».

Only the standard library and macOS tools (ps, pmset, killall, osascript): it runs
with the system ``/usr/bin/python3``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

HOME = Path.home()
STATE_DIR = Path(os.environ.get("CPU_GUARD_STATE_DIR", HOME / ".agent-bridge" / "cpu-guard"))
LOG = Path(os.environ.get("CPU_GUARD_LOG", HOME / "Library" / "Logs" / "cpu-watchdog.log"))
JARVIS_NOTIFY = HOME / "scripts" / "notify-jarvis.sh"

HOG_THRESHOLD = 150          # % CPU of one cause (many processes of the same kind add up)
HOG_STRIKES = 6              # 6 × 5 min = 30 min in a row
BATTERY_TOTAL = 250          # % CPU of the whole Mac on battery
BATTERY_REPEAT = timedelta(minutes=60)
OVERLOAD_STRIKES = 2         # 2 checks in a row (~10 min) for total CPU / load overload
OVERLOAD_REPEAT = timedelta(minutes=30)
SAME_CAUSE_REPEAT = timedelta(minutes=60)
ACTION_REPEAT = timedelta(hours=2)  # the same automatic step at most once in 2 h
CHECK_AFTER = timedelta(minutes=4)  # the next run checks whether the step helped
HYGIENE_INTERVAL = timedelta(hours=6)
INSTALLER_MAX_AGE = timedelta(days=14)
LOG_MAX_BYTES = 50 * 1024 * 1024
LOG_KEEP_BYTES = 2 * 1024 * 1024
REPORT_MAX_AGE = timedelta(days=30)
CLEANUP_NOTIFY_BYTES = 10 * 1024 * 1024
KEEP_EVENTS = timedelta(days=14)
MAX_EVENTS = 300

MINI_RUN = "тяжёлые команды запускай через «mini run …» — они пойдут на Mac mini"
RENICE_PATTERNS = re.compile(
    r"^(node|tsx|bun|deno|esbuild|vite|tsc|cargo|rustc|clang|clang\+\+|ld|swift-frontend|go|pytest|"
    r"python\d?(?:\.\d+)?)$",
    re.I,
)
ORPHAN_WORKER_RE = re.compile(
    r"(?:\bnode\b.*--test-isolation=|\btsx\b.*--test\b|\bjest-worker\b|\bvitest\b.*worker|"
    r"\besbuild\b.*--service\b|\btsc\b.*--watch\b)",
    re.I,
)

# What a process is, in plain words, and what can be done about it.
# ``action``: None — advice only; «restart_daemon» — killall, launchd starts it again
# (only system daemons, nothing of the owner's); «restart_app» — quit and reopen
# (only apps the owner allowed: Plaud, Google Drive).
# ``threshold``/``strikes``: when the step is taken (cause's CPU, checks in a row).
RULES: list[dict[str, Any]] = [
    {"id": "bluetooth", "match": r"^(BTLEServer|bluetoothd|BTServer|BlueTool)$",
     "cause": "Bluetooth-служба macOS зависла (часто после переподключения наушников или клавиатуры)",
     "action": "restart_daemon", "threshold": 80, "strikes": 2,
     "did": "перезапустил Bluetooth-службу, macOS сама подняла её заново",
     "advice": "если повторится — выключи и включи Bluetooth в Пункте управления"},
    {"id": "plaud", "match": r"Plaud", "cause": "Plaud завис",
     "action": "restart_app", "app": "Plaud", "reopen": False, "threshold": HOG_THRESHOLD, "strikes": HOG_STRIKES,
     "did": "закрыл Plaud", "advice": "открой Plaud снова, когда понадобится"},
    {"id": "google-drive", "match": r"Google Drive", "cause": "Google Drive завис на синхронизации",
     "action": "restart_app", "app": "Google Drive", "reopen": True, "threshold": HOG_THRESHOLD, "strikes": HOG_STRIKES,
     "did": "перезапустил Google Drive", "advice": "если не помогло — поставь синхронизацию на паузу в меню Drive"},
    {"id": "safari-tab", "match": r"WebKit\.WebContent|WebKit\.GPU|^Safari",
     "cause": "тяжёлая вкладка в Safari или веб-окно в приложении",
     "advice": "закрой тяжёлые вкладки (видео, Figma, дашборды); какая именно — видно в Мониторе активности"},
    {"id": "chrome-tab", "match": r"(Google Chrome|Chromium|Arc|Brave).*Helper|^(Google Chrome|Arc|Brave Browser)$",
     "cause": "тяжёлая вкладка в браузере",
     "advice": "Chrome: ⋮ → Ещё → Диспетчер задач, закрой вкладку с самым большим CPU"},
    {"id": "graphics", "match": r"^WindowServer$",
     "cause": "графика macOS: много окон, видео, анимации или внешний монитор",
     "advice": "закрой видео и лишние окна; на батарее лучше без внешнего монитора"},
    {"id": "overheat", "match": r"^kernel_task$",
     "cause": "macOS тормозит процессор, чтобы он остыл",
     "advice": "дай Mac остыть: не на коленях и не на мягком, закрой тяжёлые программы"},
    {"id": "spotlight", "match": r"^(mds|mds_stores|mdworker|mdworker_shared|mdsync|corespotlightd)$",
     "cause": "Spotlight индексирует диск",
     "advice": "это временно (10–30 мин после больших изменений файлов); если часами — добавь папки с node_modules "
               "в Настройки → Spotlight → Конфиденциальность"},
    {"id": "photos", "match": r"^(photoanalysisd|mediaanalysisd|photolibraryd|cloudphotod)$",
     "cause": "Фото анализирует медиатеку",
     "advice": "само закончится; на зарядке пройдёт быстрее"},
    {"id": "icloud", "match": r"^(bird|cloudd|fileproviderd|FileProvider)$",
     "cause": "синхронизация iCloud Drive",
     "advice": "само закончится; если долго — проверь, не копируется ли большая папка в iCloud"},
    {"id": "backup", "match": r"^backupd", "cause": "резервная копия Time Machine",
     "advice": "можно дождаться или пропустить копию в меню Time Machine"},
    {"id": "update", "match": r"^(softwareupdated|installd|com\.apple\.MobileSoftwareUpdate.*)$",
     "cause": "macOS скачивает или ставит обновление",
     "advice": "лучше поставить обновление на зарядке"},
    {"id": "vm", "match": r"Virtualization\.VirtualMachine|^(qemu|com\.docker|Docker|colima|limactl)",
     "cause": "виртуальная машина (Claude Cowork, Docker или Colima)",
     "advice": "если она сейчас не нужна, закрой задачу в Claude Cowork или останови Docker/Colima; " + MINI_RUN},
    {"id": "agent", "match": r"^(claude|codex|node|bun|deno|python\d?(\.\d+)?|Python|ruby|java|cargo|rustc|go|"
                             r"swift-frontend|clang|ld|esbuild|vite|tsc|ollama|ollama_llama_server)$",
     "cause": "работа агента, сборка или локальная модель",
     "advice": "для тестов передавай --test-concurrency=4, либо " + MINI_RUN},
    {"id": "disk-search", "match": r"^(bfs|find|rg|fd|mdfind|du|fswatch)$",
     "cause": "поиск или подсчёт по всему диску",
     "advice": "обычно закончится сам; если запускал агент — пусть ищет в одной папке, а не по всему диску"},
    {"id": "editor", "match": r"^(Code Helper.*|Cursor Helper.*|Electron)$",
     "cause": "редактор кода (VS Code/Cursor) или его расширение",
     "advice": "перезагрузи окно редактора (Developer: Reload Window)"},
]
_COMPILED = [(rule, re.compile(rule["match"], re.I)) for rule in RULES]


def iso_z(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def classify(name: str) -> dict[str, Any]:
    for rule, pattern in _COMPILED:
        if pattern.search(name):
            return rule
    return {"id": "proc:" + name, "cause": f"{name} грузит процессор",
            "advice": f"если {name} сейчас не нужен — закрой его; если это задача агента — " + MINI_RUN}


def parse_ps(text: str) -> list[dict[str, Any]]:
    """``ps -axo pid=,%cpu=,comm=`` → [{pid, cpu, name}]; French locale writes «99,0»."""
    rows = []
    for line in text.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) != 3:
            continue
        try:
            pid, cpu = int(parts[0]), float(parts[1].replace(",", "."))
        except ValueError:
            continue
        name = os.path.basename(parts[2].strip().rstrip("/")) or parts[2].strip()
        rows.append({"pid": pid, "cpu": cpu, "name": name})
    return rows


def parse_ps_detailed(text: str) -> list[dict[str, Any]]:
    """``ps -axo pid=,ppid=,%cpu=,nice=,comm=`` → [{pid, ppid, cpu, nice, name}]."""
    rows = []
    for line in text.splitlines():
        parts = line.strip().split(None, 4)
        if len(parts) != 5:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
            cpu = float(parts[2].replace(",", "."))
            nice = int(parts[3])
        except ValueError:
            continue
        name = os.path.basename(parts[4].strip().rstrip("/")) or parts[4].strip()
        rows.append({"pid": pid, "ppid": ppid, "cpu": cpu, "nice": nice, "name": name})
    return rows


def group_causes(processes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add up processes of the same cause (Safari has one WebContent per tab), heaviest first."""
    causes: dict[str, dict[str, Any]] = {}
    for proc in processes:
        if proc["cpu"] <= 0:
            continue
        rule = classify(proc["name"])
        item = causes.setdefault(rule["id"], {"rule": rule, "cpu": 0.0, "names": {}})
        item["cpu"] += proc["cpu"]
        item["names"][proc["name"]] = item["names"].get(proc["name"], 0.0) + proc["cpu"]
    ordered = sorted(causes.values(), key=lambda item: item["cpu"], reverse=True)
    for item in ordered:
        item["cpu"] = round(item["cpu"])
        item["top_name"] = max(item["names"], key=item["names"].get)
    return ordered


# ─── State ───

def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def prune(events: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    kept = [e for e in events if isinstance(e, dict) and (parse_time(e.get("t")) or now) >= now - KEEP_EVENTS]
    return kept[-MAX_EVENTS:]


# ─── Mac side effects (replaced in tests) ───

class Mac:
    def ps(self) -> str:
        return subprocess.run(["ps", "-axo", "pid=,%cpu=,comm="], capture_output=True, text=True, timeout=20).stdout

    def ps_detailed(self) -> list[dict[str, Any]]:
        out = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,%cpu=,nice=,comm="], capture_output=True, text=True, timeout=20
        ).stdout
        return parse_ps_detailed(out)

    def ps_args(self, pids: list[int]) -> dict[int, str]:
        if not pids:
            return {}
        pid_list = ",".join(str(p) for p in pids)
        try:
            out = subprocess.run(["ps", "-p", pid_list, "-o", "pid=,args="], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return {}
        result: dict[int, str] = {}
        for line in out.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and parts[0].isdigit():
                result[int(parts[0])] = parts[1]
        return result

    def ncpu(self) -> int:
        return os.cpu_count() or 8

    def loadavg(self) -> float:
        try:
            return round(os.getloadavg()[0], 2)
        except OSError:
            return 0.0

    def renice(self, pids: list[int], priority: int = 10) -> list[int]:
        """Lower CPU priority (higher nice) for heavy background workers without stopping them."""
        changed: list[int] = []
        for pid in pids:
            try:
                if subprocess.run(["renice", f"+{priority}", "-p", str(pid)], capture_output=True, timeout=5).returncode == 0:
                    changed.append(pid)
            except (OSError, subprocess.SubprocessError):
                pass
        return changed

    def terminate_pid(self, pid: int) -> bool:
        try:
            os.kill(pid, signal.SIGTERM)
            return True
        except OSError:
            return False

    def on_battery(self) -> bool:
        try:
            out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return "Battery Power" in out

    def battery_percent(self) -> int | None:
        try:
            out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        match = re.search(r"(\d+)%", out)
        return int(match.group(1)) if match else None

    def restart_daemon(self, name: str) -> bool:
        """killall: launchd starts a system daemon again by itself. Falls back to sudo -n if configured."""
        for cmd in (["killall", name], ["sudo", "-n", "killall", name]):
            try:
                if subprocess.run(cmd, capture_output=True, timeout=15).returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
        return False

    def restart_app(self, app: str, reopen: bool) -> bool:
        try:
            subprocess.run(["osascript", "-e", f'quit app "{app}"'], capture_output=True, timeout=20)
            time.sleep(10)
            subprocess.run(["pkill", "-9", "-f", f"{app}.app"], capture_output=True, timeout=10)
            if reopen:
                time.sleep(2)
                subprocess.run(["open", "-a", app], capture_output=True, timeout=20)
            return True
        except (OSError, subprocess.SubprocessError):
            return False

    def clean_hygiene(self, now: datetime) -> dict[str, Any]:
        """Safely clean old installers (.dmg/.pkg -> Trash), oversized logs (>50 MB), and old hygiene reports."""
        installers: list[str] = []
        logs: list[str] = []
        reports = 0
        freed_bytes = 0

        downloads = HOME / "Downloads"
        trash = HOME / ".Trash"
        cutoff_installer = (now - INSTALLER_MAX_AGE).timestamp()
        if downloads.is_dir() and trash.is_dir():
            for entry in downloads.iterdir():
                if entry.suffix.lower() not in {".dmg", ".pkg"} or not entry.is_file():
                    continue
                try:
                    stat = entry.stat()
                    if stat.st_mtime >= cutoff_installer:
                        continue
                    dest = trash / entry.name
                    if dest.exists():
                        dest = trash / f"{entry.stem}-{int(now.timestamp())}{entry.suffix}"
                    shutil.move(str(entry), str(dest))
                    installers.append(entry.name)
                    freed_bytes += stat.st_size
                except OSError:
                    pass

        logs_dir = HOME / "Library" / "Logs"
        if logs_dir.is_dir():
            for path in logs_dir.rglob("*.log"):
                try:
                    stat = path.stat()
                    if not path.is_file() or stat.st_size <= LOG_MAX_BYTES:
                        continue
                    # Preserve inode in case a launchd service holds an open file descriptor.
                    with path.open("r+b") as handle:
                        handle.seek(max(0, stat.st_size - LOG_KEEP_BYTES))
                        tail = handle.read(LOG_KEEP_BYTES)
                        handle.seek(0)
                        handle.write(tail)
                        handle.truncate()
                    logs.append(path.name)
                    freed_bytes += max(0, stat.st_size - len(tail))
                except OSError:
                    pass

        reports_dir = HOME / "Reports" / "mac-hygiene"
        cutoff_report = (now - REPORT_MAX_AGE).timestamp()
        if reports_dir.is_dir():
            for path in reports_dir.glob("20*.md"):
                try:
                    if path.is_file() and path.stat().st_mtime < cutoff_report:
                        freed_bytes += path.stat().st_size
                        path.unlink()
                        reports += 1
                except OSError:
                    pass

        return {"installers": installers, "logs": logs, "reports": reports, "freed_bytes": freed_bytes}

    def notify(self, title: str, subtitle: str, body: str) -> None:
        script = ['-e', 'on run argv',
                  '-e', 'display notification (item 3 of argv) with title (item 1 of argv) subtitle (item 2 of argv)',
                  '-e', 'end run']
        try:
            subprocess.run(["osascript", *script, title, subtitle, body], capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass
        if os.access(JARVIS_NOTIFY, os.X_OK):
            try:  # Telegram through Jarvis on the Mac mini, in the background
                subprocess.Popen([str(JARVIS_NOTIFY), f"💻 MacBook: {subtitle}\n{body}"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass


def log_line(text: str, now: datetime) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(f"{now.astimezone().strftime('%Y-%m-%d %H:%M:%S')} {text}\n")


# ─── Decisions ───

def recently(events: list[dict[str, Any]], now: datetime, window: timedelta, test: Callable[[dict], bool]) -> bool:
    for event in reversed(events):
        moment = parse_time(event.get("t"))
        if moment and now - moment < window and test(event):
            return True
    return False


def check_outcomes(
    events: list[dict[str, Any]],
    causes: dict[str, dict[str, Any]],
    now: datetime,
    total: int | None = None,
    overload_threshold: int | None = None,
) -> None:
    """A step taken on an earlier run helped when that cause is now below its threshold."""
    for event in events:
        if event.get("outcome") != "pending":
            continue
        moment = parse_time(event.get("t"))
        if not moment or now - moment < CHECK_AFTER:
            continue
        if event.get("kind") == "overload" and total is not None and overload_threshold is not None:
            event["outcome"] = "helped" if total < overload_threshold else "not_helped"
            event["outcome_cpu"] = total
            event["checked_at"] = iso_z(now)
            continue
        rule = next((r for r in RULES if r["id"] == event.get("cause_id")), None)
        threshold = rule.get("threshold", HOG_THRESHOLD) if rule else HOG_THRESHOLD
        current = causes.get(event.get("cause_id"), {}).get("cpu", 0)
        event["outcome"] = "helped" if current < threshold else "not_helped"
        event["outcome_cpu"] = current
        event["checked_at"] = iso_z(now)


def act(rule: dict[str, Any], item: dict[str, Any], mac: Mac) -> bool:
    if rule.get("action") == "restart_daemon":
        return mac.restart_daemon(item["top_name"])
    if rule.get("action") == "restart_app":
        return mac.restart_app(rule["app"], bool(rule.get("reopen")))
    return False


def _handle_orphans(
    mac: Mac, processes: list[dict[str, Any]], prev_orphans: set[int], dry_run: bool
) -> tuple[list[str], list[int]]:
    """Terminate repeated ppid==1 ephemeral test/build workers that lost their parent."""
    candidates = [p["pid"] for p in processes if p.get("ppid") == 1 and p["cpu"] >= 50.0]
    if not candidates or not hasattr(mac, "ps_args"):
        return [], candidates
    repeated = [pid for pid in candidates if pid in prev_orphans]
    if not repeated:
        return [], candidates
    args_map = mac.ps_args(repeated)
    killed: list[str] = []
    killed_pids: set[int] = set()
    for pid in repeated:
        cmdline = args_map.get(pid, "")
        if not ORPHAN_WORKER_RE.search(cmdline):
            continue
        if dry_run or (hasattr(mac, "terminate_pid") and mac.terminate_pid(pid)):
            name = next((p["name"] for p in processes if p["pid"] == pid), str(pid))
            killed.append(name)
            killed_pids.add(pid)
    return killed, [pid for pid in candidates if pid not in killed_pids]


def _handle_overload(
    mac: Mac,
    causes: dict[str, dict[str, Any]],
    processes: list[dict[str, Any]],
    total: int,
    ncpu: int,
    load1: float,
    events: list[dict[str, Any]],
    now: datetime,
    dry_run: bool,
    prev_strikes: int,
    killed_orphans: list[str],
) -> tuple[dict[str, Any] | None, int]:
    """Detect full-Mac CPU/load saturation early and throttle heavy background builds."""
    overload_threshold = max(600, ncpu * 65)
    is_overloaded = total >= overload_threshold or load1 >= ncpu * 1.5
    is_extreme = total >= ncpu * 90 or load1 >= ncpu * 3.0
    strikes = (prev_strikes + 1) if is_overloaded else 0

    if not is_overloaded and not killed_orphans:
        return None, strikes
    if not killed_orphans and strikes < OVERLOAD_STRIKES and not is_extreme:
        return None, strikes
    if not killed_orphans and recently(events, now, OVERLOAD_REPEAT, lambda e: e.get("kind") == "overload"):
        return None, strikes

    renice_pids = [
        p["pid"] for p in processes
        if p.get("nice", 0) < 10 and p["cpu"] >= 25.0 and RENICE_PATTERNS.search(p["name"])
    ]
    reniced: list[int] = []
    if renice_pids and hasattr(mac, "renice") and not dry_run:
        reniced = mac.renice(renice_pids, priority=10)
    elif renice_pids and dry_run:
        reniced = renice_pids

    top = list(causes.values())[:3]
    main = top[0] if top else None
    actions: list[str] = []
    if killed_orphans:
        actions.append(f"остановил {len(killed_orphans)} осиротевших воркеров ({', '.join(killed_orphans[:3])})")
    if reniced:
        actions.append(f"притормозил (renice +10) {len(reniced)} фоновых процессов сборки/тестов")

    event: dict[str, Any] = {
        "id": uuid.uuid4().hex[:10],
        "t": iso_z(now),
        "kind": "overload",
        "total": total,
        "load": load1,
        "battery": mac.on_battery(),
        "top": [{"name": i["top_name"], "cpu": i["cpu"], "cause": i["rule"]["cause"]} for i in top],
        "cause_id": main["rule"]["id"] if main else None,
        "process": main["top_name"] if main else "система",
        "cpu": main["cpu"] if main else total,
        "cause": main["rule"]["cause"] if main else "много параллельных процессов",
        "advice": main["rule"]["advice"] if main else MINI_RUN,
    }
    if actions:
        event.update(action="; ".join(actions), action_ok=True, outcome="pending")
    return event, 0


def _handle_hygiene(
    mac: Mac, now: datetime, last_hygiene_at: datetime | None, dry_run: bool
) -> tuple[dict[str, Any] | None, str | None, bool]:
    """Run safe periodic disk cleanup at most once per HYGIENE_INTERVAL."""
    if not hasattr(mac, "clean_hygiene"):
        return None, iso_z(last_hygiene_at) if last_hygiene_at else None, False
    if last_hygiene_at is not None and now - last_hygiene_at < HYGIENE_INTERVAL:
        return None, iso_z(last_hygiene_at), False
    if dry_run:
        return None, iso_z(last_hygiene_at) if last_hygiene_at else None, False

    summary = mac.clean_hygiene(now)
    new_stamp = iso_z(now)
    installers = summary.get("installers") or []
    logs = summary.get("logs") or []
    reports = int(summary.get("reports") or 0)
    freed = int(summary.get("freed_bytes") or 0)
    if not installers and not logs and not reports:
        return None, new_stamp, False

    found: list[str] = []
    did: list[str] = []
    if installers:
        found.append(f"установщики >14 дн.: {len(installers)} шт.")
        did.append(f"убрал в Корзину: {', '.join(installers[:3])}")
    if logs:
        found.append(f"логи >50 МБ: {len(logs)} шт.")
        did.append(f"обрезал логи: {', '.join(logs[:3])}")
    if reports:
        found.append(f"старые отчёты >30 дн.: {reports} шт.")
        did.append(f"удалил {reports} старых отчётов")
    freed_mb = round(freed / (1024 * 1024), 1)
    event = {
        "id": uuid.uuid4().hex[:10],
        "t": new_stamp,
        "kind": "cleanup",
        "process": "диск",
        "cpu": 0,
        "cause": "; ".join(found),
        "action": f"{'; '.join(did)} (освобождено ~{freed_mb} МБ)",
        "action_ok": True,
        "advice": "проверь Корзину при желании, старые .dmg/.pkg можно удалить окончательно",
    }
    should_notify = freed >= CLEANUP_NOTIFY_BYTES or len(installers) > 0
    return event, new_stamp, should_notify


def decide(mac: Mac, now: datetime | None = None, dry_run: bool = False) -> list[dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    state_path = STATE_DIR / "state.json"
    events_path = STATE_DIR / "events.json"
    state = load_json(state_path, {})
    events = prune(load_json(events_path, []), now)
    strikes_before: dict[str, int] = state.get("strikes", {}) if isinstance(state.get("strikes"), dict) else {}

    processes = mac.ps_detailed() if hasattr(mac, "ps_detailed") else parse_ps(mac.ps())
    causes = {item["rule"]["id"]: item for item in group_causes(processes)}
    total = round(sum(p["cpu"] for p in processes))
    ncpu = mac.ncpu() if hasattr(mac, "ncpu") else 18
    load1 = mac.loadavg() if hasattr(mac, "loadavg") else 0.0
    overload_threshold = max(600, ncpu * 65)
    battery = mac.on_battery()
    check_outcomes(events, causes, now, total=total, overload_threshold=overload_threshold)

    strikes: dict[str, int] = {}
    new_events: list[dict[str, Any]] = []
    for cause_id, item in causes.items():
        rule = item["rule"]
        threshold = rule.get("threshold", HOG_THRESHOLD)
        if item["cpu"] < threshold:
            continue
        strikes[cause_id] = strikes_before.get(cause_id, 0) + 1
        needed = rule.get("strikes", HOG_STRIKES)
        if strikes[cause_id] < needed:
            continue
        has_action = bool(rule.get("action"))
        if has_action and recently(events, now, ACTION_REPEAT,
                                   lambda e: e.get("cause_id") == cause_id and e.get("action")):
            has_action = False  # already tried recently: advise instead of repeating
        if not has_action and (strikes[cause_id] != needed or recently(
                events, now, SAME_CAUSE_REPEAT, lambda e: e.get("cause_id") == cause_id)):
            continue  # an advice-only hog is reported once per streak and at most once an hour
        advice = rule["advice"]
        event = {"id": uuid.uuid4().hex[:10], "t": iso_z(now), "kind": "hog", "cause_id": cause_id,
                 "process": item["top_name"], "cpu": item["cpu"], "minutes": strikes[cause_id] * 5,
                 "cause": rule["cause"], "advice": advice, "battery": battery, "total": total}
        if has_action:
            ok = False if dry_run else act(rule, item, mac)
            if ok:
                action_text = rule["did"]
            elif cause_id == "bluetooth":
                action_text = "не получилось (нет прав root): " + rule["did"]
                event["advice"] = "выполни один раз в терминале: sudo killall BTLEServer (или перезагрузи Mac)"
            else:
                action_text = "не получилось: " + rule["did"]
            event.update(action=action_text, action_ok=ok, outcome="pending" if ok else None)
            strikes[cause_id] = 0
        new_events.append(event)

    prev_orphans = {int(p) for p in state.get("orphan_pids", []) if isinstance(p, int) or str(p).isdigit()}
    killed_orphans, next_orphans = _handle_orphans(mac, processes, prev_orphans, dry_run)
    prev_overload = int(state.get("overload_strikes") or 0)
    overload_event, next_overload = _handle_overload(
        mac, causes, processes, total, ncpu, load1, events, now, dry_run, prev_overload, killed_orphans
    )

    # On battery with heavy total load: say what loads it and what to do, at most once an hour.
    battery_event = None
    if battery and total >= BATTERY_TOTAL and not recently(events, now, BATTERY_REPEAT, lambda e: e.get("kind") == "battery"):
        top = list(causes.values())[:3]
        main = top[0] if top else None
        done = [e for e in new_events if e.get("action_ok")]
        if overload_event and overload_event.get("action_ok"):
            done.append(overload_event)
        battery_event = {"id": uuid.uuid4().hex[:10], "t": iso_z(now), "kind": "battery", "total": total, "battery": True,
                         "battery_percent": mac.battery_percent(),
                         "top": [{"name": i["top_name"], "cpu": i["cpu"], "cause": i["rule"]["cause"]} for i in top],
                         "cause_id": main["rule"]["id"] if main else None,
                         "process": main["top_name"] if main else None, "cpu": main["cpu"] if main else None,
                         "cause": main["rule"]["cause"] if main else "много мелких процессов",
                         "advice": main["rule"]["advice"] if main else MINI_RUN}
        if done:
            battery_event.update(action=done[0]["action"], action_ok=True)
        new_events.append(battery_event)

    if overload_event and not battery_event:
        new_events.append(overload_event)

    cleanup_event, new_hygiene_at, notify_cleanup = _handle_hygiene(
        mac, now, parse_time(state.get("hygiene_at")), dry_run
    )
    if cleanup_event:
        new_events.append(cleanup_event)

    # One notification per run: battery/overload already summarizes what was done.
    has_battery = battery_event is not None
    has_overload = overload_event is not None and not has_battery
    for event in new_events:
        if event["kind"] == "cleanup":
            if notify_cleanup and not has_battery and not has_overload:
                notify_event(event, mac, dry_run)
        elif has_battery:
            if event["kind"] == "battery":
                notify_event(event, mac, dry_run)
        elif has_overload:
            if event["kind"] == "overload":
                notify_event(event, mac, dry_run)
        else:
            notify_event(event, mac, dry_run)
        if not dry_run:
            log_line(log_text(event), now)

    if not dry_run:
        next_state: dict[str, Any] = {
            "strikes": strikes,
            "overload_strikes": next_overload,
            "orphan_pids": next_orphans,
            "checked_at": iso_z(now),
            "total": total,
            "load": load1,
            "battery": battery,
        }
        if new_hygiene_at:
            next_state["hygiene_at"] = new_hygiene_at
        write_json(state_path, next_state)
        write_json(events_path, events + new_events)
    return new_events


def log_text(event: dict[str, Any]) -> str:
    if event.get("kind") == "battery":
        head = f"battery heavy load {event['total']}%"
    elif event.get("kind") == "overload":
        head = f"overload {event['total']}% load={event.get('load', '?')}"
    elif event.get("kind") == "cleanup":
        head = "cleanup"
    else:
        head = f"{event['kind']} {event.get('process') or ''} {event.get('cpu') or ''}%".strip()
    parts = [head, event["cause"]]
    if event.get("action"):
        parts.append("сделал: " + event["action"])
    parts.append("совет: " + event["advice"])
    return " | ".join(parts)


def notify_event(event: dict[str, Any], mac: Mac, dry_run: bool) -> None:
    """Title, one line of cause, one line of what was done and one recommendation."""
    if event["kind"] == "battery":
        level = f" ({event['battery_percent']}%)" if event.get("battery_percent") is not None else ""
        subtitle = f"🔋 На батарее{level}, нагрузка {event['total']}%"
        cause = f"Главное: {event['process']} {event['cpu']}% — {event['cause']}" if event.get("process") else event["cause"]
    elif event["kind"] == "overload":
        subtitle = f"🔥 Перегруз Mac: CPU {event['total']}%, load {event.get('load', '?')}"
        cause = f"Главное: {event['process']} {event['cpu']}% — {event['cause']}" if event.get("process") else event["cause"]
    elif event["kind"] == "cleanup":
        subtitle = "🧹 Авто-очистка MacBook"
        cause = event["cause"][:1].upper() + event["cause"][1:]
    else:
        subtitle = f"{event['process']} {event['cpu']}% уже {event['minutes']} мин"
        cause = event["cause"][:1].upper() + event["cause"][1:]
    lines = [cause]
    if event.get("action"):
        lines.append(("✅ " if event.get("action_ok") else "⚠️ ") + event["action"][:1].upper() + event["action"][1:])
    lines.append("💡 " + event["advice"][:1].upper() + event["advice"][1:])
    body = "\n".join(lines)
    if dry_run:
        print(f"[уведомление] {subtitle}\n{body}\n")
        return
    mac.notify("CPU-сторож", subtitle, body)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="show what it would do, change nothing")
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        print("cpu_guard runs on macOS only", file=sys.stderr)
        return 2
    decide(Mac(), dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
