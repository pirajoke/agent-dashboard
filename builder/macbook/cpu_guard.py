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
OVERLOAD_REPEAT = timedelta(minutes=30)
OVERLOAD_SAMPLE_WINDOW = timedelta(minutes=10)  # checks normally run 5 min apart
SAME_CAUSE_REPEAT = timedelta(minutes=60)
ACTION_REPEAT = timedelta(hours=2)  # the same automatic step at most once in 2 h
CHECK_AFTER = timedelta(minutes=4)  # the next run checks whether the step helped
KEEP_EVENTS = timedelta(days=14)
MAX_EVENTS = 300

MINI_RUN = "тяжёлые команды запускай через «mini run …» — они пойдут на Mac mini"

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
     "advice": MINI_RUN},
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
    ncpu = os.cpu_count()

    def ps(self) -> str:
        return subprocess.run(["ps", "-axo", "pid=,%cpu=,comm="], capture_output=True, text=True, timeout=20).stdout

    def loadavg(self) -> tuple[float, float, float]:
        try:
            return os.getloadavg()
        except OSError:
            return (0.0, 0.0, 0.0)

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
        """killall: launchd starts a system daemon again by itself. Fails without rights (root daemons)."""
        try:
            return subprocess.run(["killall", name], capture_output=True, timeout=15).returncode == 0
        except (OSError, subprocess.SubprocessError):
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


def check_outcomes(events: list[dict[str, Any]], causes: dict[str, dict[str, Any]], now: datetime) -> None:
    """A step taken on an earlier run helped when that cause is now below its threshold."""
    for event in events:
        if event.get("outcome") != "pending":
            continue
        moment = parse_time(event.get("t"))
        if not moment or now - moment < CHECK_AFTER:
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


def overload(
    mac: Mac, total: int, battery: bool, top: dict[str, Any] | None,
    state: dict[str, Any], events: list[dict[str, Any]], now: datetime,
) -> tuple[dict[str, Any] | None, bool]:
    """Warn on a sustained high load or one severe sample, without taking action."""
    ncpu = getattr(mac, "ncpu", None)
    if not ncpu:
        return None, False
    load = mac.loadavg()[0]
    high = total >= max(600, ncpu * 65) or load >= ncpu * 1.5
    severe = total >= ncpu * 90 or load >= ncpu * 3
    previous_check = parse_time(state.get("checked_at"))
    sustained = bool(
        high and state.get("overloaded") and previous_check and previous_check.tzinfo
        and timedelta(0) < now - previous_check <= OVERLOAD_SAMPLE_WINDOW
    )
    if not (severe or sustained) or recently(events, now, OVERLOAD_REPEAT, lambda e: e.get("kind") == "overload"):
        return None, high

    rule = top["rule"] if top else {}
    advice = rule.get("advice", "проверь процессы с высоким CPU в Мониторе активности")
    if rule.get("id") == "agent":
        advice = "уменьши параллелизм тестов или сборки; если Mac mini свободен — «mini run …»"
    return {
        "id": uuid.uuid4().hex[:10], "t": iso_z(now), "kind": "overload",
        "total": total, "cpu_percent": round(total / ncpu), "load": round(load, 1), "battery": battery,
        "process": top["top_name"] if top else None, "cpu": top["cpu"] if top else None,
        "cause_id": rule.get("id"), "cause": rule.get("cause", "высокая общая нагрузка"),
        "advice": advice,
    }, high


def decide(mac: Mac, now: datetime | None = None, dry_run: bool = False) -> list[dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    state_path = STATE_DIR / "state.json"
    events_path = STATE_DIR / "events.json"
    state = load_json(state_path, {})
    events = prune(load_json(events_path, []), now)
    strikes_before: dict[str, int] = state.get("strikes", {}) if isinstance(state.get("strikes"), dict) else {}

    processes = parse_ps(mac.ps())
    causes = {item["rule"]["id"]: item for item in group_causes(processes)}
    total = round(sum(p["cpu"] for p in processes))
    battery = mac.on_battery()
    check_outcomes(events, causes, now)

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
                events, now, SAME_CAUSE_REPEAT,
                lambda e: e.get("kind") != "overload" and e.get("cause_id") == cause_id)):
            continue  # an advice-only hog is reported once per streak and at most once an hour
        event = {"id": uuid.uuid4().hex[:10], "t": iso_z(now), "kind": "hog", "cause_id": cause_id,
                 "process": item["top_name"], "cpu": item["cpu"], "minutes": strikes[cause_id] * 5,
                 "cause": rule["cause"], "advice": rule["advice"], "battery": battery, "total": total}
        if has_action:
            ok = False if dry_run else act(rule, item, mac)
            event.update(action=rule["did"] if ok else "не получилось: " + rule["did"],
                         action_ok=ok, outcome="pending" if ok else None)
            strikes[cause_id] = 0
        new_events.append(event)

    # On battery with heavy total load: say what loads it and what to do, at most once an hour.
    if battery and total >= BATTERY_TOTAL and not recently(events, now, BATTERY_REPEAT, lambda e: e.get("kind") == "battery"):
        top = list(causes.values())[:3]
        main = top[0] if top else None
        done = [e for e in new_events if e.get("action_ok")]
        event = {"id": uuid.uuid4().hex[:10], "t": iso_z(now), "kind": "battery", "total": total, "battery": True,
                 "battery_percent": mac.battery_percent(),
                 "top": [{"name": i["top_name"], "cpu": i["cpu"], "cause": i["rule"]["cause"]} for i in top],
                 "cause_id": main["rule"]["id"] if main else None,
                 "process": main["top_name"] if main else None, "cpu": main["cpu"] if main else None,
                 "cause": main["rule"]["cause"] if main else "много мелких процессов",
                 "advice": main["rule"]["advice"] if main else MINI_RUN}
        if done:
            event.update(action=done[0]["action"], action_ok=True)
        new_events.append(event)

    warning, overloaded = overload(mac, total, battery, next(iter(causes.values()), None), state, events, now)
    combined = bool(warning and new_events)
    extra = warning if combined else None
    if warning:
        new_events.append(warning)

    # Keep the existing battery summary and add the overload detail to an existing notice when possible.
    has_battery = any(e["kind"] == "battery" for e in new_events)
    for event in new_events:
        if event is warning:
            if not combined:
                notify_event(event, mac, dry_run)
        elif not has_battery or event["kind"] == "battery":
            notify_event(event, mac, dry_run, extra=extra)
            extra = None
        if not dry_run:
            log_line(log_text(event), now)

    if not dry_run:
        write_json(state_path, {"strikes": strikes, "checked_at": iso_z(now), "total": total,
                                "battery": battery, "overloaded": overloaded})
        write_json(events_path, events + new_events)
    return new_events


def log_text(event: dict[str, Any]) -> str:
    parts = [f"{event['kind']} {event.get('process') or ''} {event.get('cpu') or ''}%".strip()]
    if event.get("kind") == "battery":
        parts[0] = f"battery heavy load {event['total']}%"
    elif event.get("kind") == "overload":
        parts[0] = f"overload CPU {event['cpu_percent']}%, load {event['load']}"
        if event.get("process"):
            parts.append(f"{event['process']} {event['cpu']}%")
    parts.append(event["cause"])
    if event.get("action"):
        parts.append("сделал: " + event["action"])
    parts.append("совет: " + event["advice"])
    return " | ".join(parts)


def notify_event(event: dict[str, Any], mac: Mac, dry_run: bool, extra: dict[str, Any] | None = None) -> None:
    """Title, one line of cause, one line of what was done and one recommendation."""
    if event["kind"] == "battery":
        level = f" ({event['battery_percent']}%)" if event.get("battery_percent") is not None else ""
        subtitle = f"🔋 На батарее{level}, нагрузка {event['total']}%"
        cause = f"Главное: {event['process']} {event['cpu']}% — {event['cause']}" if event.get("process") else event["cause"]
    elif event["kind"] == "overload":
        subtitle = f"Общий перегруз: CPU ≈{event['cpu_percent']}%, load {event['load']}"
        cause = f"Главное: {event['process']} — {event['cause']}" if event.get("process") else event["cause"]
    else:
        subtitle = f"{event['process']} {event['cpu']}% уже {event['minutes']} мин"
        cause = event["cause"][:1].upper() + event["cause"][1:]
    lines = [cause]
    if event.get("action"):
        lines.append(("✅ " if event.get("action_ok") else "⚠️ ") + event["action"][:1].upper() + event["action"][1:])
    lines.append("💡 " + event["advice"][:1].upper() + event["advice"][1:])
    if extra:
        detail = f" · {extra['process']}" if extra.get("process") else ""
        lines.append(f"Общий перегруз: CPU ≈{extra['cpu_percent']}%, load {extra['load']}{detail}")
        if extra["advice"] != event["advice"]:
            lines.append("💡 " + extra["advice"][0].upper() + extra["advice"][1:])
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
