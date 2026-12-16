#!/usr/bin/env python3
"""Russian route on the Mac mini, shown and switched from Command Center (Mark 2026-12-04).

Mark: «закинь его в команд центр» about the Russian route set up 2026-11-21 for .ru/.su/.рф sites only
(system PAC), everything else goes direct. Since 2026-12-16 (Max: «теперь доступ к 2 VPN») the PAC tries Max's
own server first and the friend's Moscow Outline second. The route itself lives outside this repo:
``~/.local/ru-proxy-bin/ru-proxy on|off`` starts or stops its launchd services and the PAC. Facts about the own
server (address, panel link) live only on the Mac mini in ~/.config/ru-proxy/own.json, never in this public repo.

The site never runs that script. It drops a request into ~/.ru-vpn/inbox and this script, run by launchd
(QueueDirectories on that inbox plus a 5-minute interval that keeps the state fresh), checks the request
the same way the Claude mode switch does (owner's Cloudflare Access sign-in, two-minute age, unique id),
runs ``ru-proxy on`` or ``ru-proxy off`` and writes the state the site shows: services, PAC, and which
country a request through the route actually leaves from. The key of the server is never read here.
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import time
from pathlib import Path

from claude_mode_switch import REQUEST_ID, MAX_REQUEST_AGE, _access_verifier, _iso, _read_request, _write_json_atomic

SCHEMA = "ru_vpn_v1"
ACTIONS = ("on", "off")
LABELS = ("com.pirajoke.ru-proxy-own", "com.pirajoke.ru-proxy", "com.pirajoke.ru-proxy-outline", "com.pirajoke.ru-proxy-pac")
# Max 2026-12-16 «теперь доступ к 2 VPN»: own Beget server in St Petersburg first (ssh -D tunnel, SOCKS 1084),
# the friend's Moscow Outline stays as the fallback (HTTP 1082). The PAC tries them in that order.
ROUTES = (
    ("own", "com.pirajoke.ru-proxy-own", ["--socks5-hostname", "127.0.0.1:1084"]),
    ("friend", "com.pirajoke.ru-proxy-outline", ["-x", "http://127.0.0.1:1082"]),
)
PAC_URL = "http://127.0.0.1:1090/ru.pac"
RECENT = 8
SETTLE_TRIES = 6
SETTLE_SECONDS = 2.0


def vpn_dir(home: Path) -> Path:
    return Path(os.environ.get("RU_VPN_DIR", home / ".ru-vpn"))


def control_script(home: Path) -> Path:
    return Path(os.environ.get("RU_VPN_CONTROL", home / ".local" / "ru-proxy-bin" / "ru-proxy"))


def own_info(home: Path) -> dict | None:
    """Plain facts about the own server for the card, kept on the Mac mini only (no keys in that file)."""
    try:
        data = json.loads((home / ".config" / "ru-proxy" / "own.json").read_text())
    except (OSError, ValueError):
        return None
    allowed = ("name", "provider", "city", "ip", "panel_url", "qr_command", "price")
    return {key: str(data[key]) for key in allowed if isinstance(data, dict) and data.get(key)}


def _run(args: list[str], timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def observe(run=_run, probe_exit: bool = True) -> dict:
    """What is true right now: services loaded, PAC on, and where a request through the route exits."""
    uid = os.getuid()
    services = {}
    for label in LABELS:
        try:
            services[label] = run(["launchctl", "print", f"gui/{uid}/{label}"], 10).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            services[label] = False
    try:
        proxy = run(["scutil", "--proxy"], 10).stdout
    except (OSError, subprocess.TimeoutExpired):
        proxy = ""
    pac = "ProxyAutoConfigEnable : 1" in proxy and PAC_URL in proxy
    routes = {}
    for name, label, via in ROUTES:
        info = {"ok": False, "reason": "service_off"}
        if probe_exit and services[label]:
            try:
                out = run(["curl", "-s", "-m", "15", *via, "https://ipinfo.io/json"], 20).stdout
                data = json.loads(out)
                info = {"ok": True, "city": data.get("city"), "country": data.get("country")}
            except (OSError, subprocess.TimeoutExpired, ValueError):
                info = {"ok": False, "reason": "no_answer"}
        routes[name] = info
    # What a .ru site actually gets: the first route of the PAC that answers.
    exit_info = next((dict(routes[n], route=n) for n, _, _ in ROUTES if routes[n].get("ok")), {"ok": False, "reason": "no_answer"} if probe_exit else {"ok": False})
    loaded = sum(services.values())
    state = "on" if loaded == len(LABELS) and pac else "off" if loaded == 0 and not pac else "partial"
    return {"state": state, "services": services, "pac": pac, "exit": exit_info, "routes": routes}


def _log(base: Path, entry: dict) -> None:
    with open(base / "switch.log", "a") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _log_entries(base: Path) -> list[dict]:
    try:
        lines = (base / "switch.log").read_text().splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def process(home: Path, verify, now: float | None = None, run=_run, sleep=time.sleep) -> dict:
    now = time.time() if now is None else now
    base = vpn_dir(home)
    inbox = base / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    os.chmod(base, 0o700)
    with open(base / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            previous = json.loads((base / "state.json").read_text())
        except (FileNotFoundError, ValueError):
            previous = {}
        seen = {e["id"] for e in _log_entries(base) if isinstance(e.get("id"), str)}
        last_request = previous.get("last_request")
        for stray in inbox.iterdir():
            if stray.suffix != ".json" or stray.is_symlink() or not stray.is_file():
                try:
                    stray.unlink()
                except OSError:
                    pass
        requests = sorted((p for p in inbox.iterdir() if p.suffix == ".json"), key=lambda p: p.lstat().st_mtime)
        for path in requests:
            entry = {"at": _iso(now), "event": "refused"}
            try:
                request = _read_request(path)
                request_id, action = request.get("id"), request.get("action")
                entry.update(id=request_id if isinstance(request_id, str) and REQUEST_ID.match(request_id) else None, action=action)
                requested_at = request.get("requested_at")
                if not entry["id"] or entry["id"] in seen:
                    raise ValueError("bad_or_repeated_id")
                if action not in ACTIONS:
                    raise ValueError("unknown_action")
                if isinstance(requested_at, bool) or not isinstance(requested_at, (int, float)) or not (now - MAX_REQUEST_AGE <= requested_at <= now + 5):
                    raise ValueError("stale_request")
                by = verify(request.get("token"))
                if not by:
                    raise ValueError("not_signed_in_owner")
                script = control_script(home)
                if not script.is_file():
                    raise ValueError("control_script_missing")
                result = run([str(script), action], 30)
                if result.returncode != 0:
                    raise ValueError("control_script_failed")
                # ru-proxy ends with echo, so its exit code says little: trust only what is true afterwards.
                # launchd unloads the services a few seconds after bootout returns: give it time to settle.
                for attempt in range(SETTLE_TRIES):
                    if observe(run, probe_exit=False)["state"] == action:
                        break
                    if attempt < SETTLE_TRIES - 1:
                        sleep(SETTLE_SECONDS)
                else:
                    raise ValueError("not_applied")
                entry.update(event="switched", by=by)
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                entry["reason"] = str(error) or type(error).__name__
            finally:
                path.unlink(missing_ok=True)
            _log(base, entry)
            if entry.get("id"):
                seen.add(entry["id"])
                last_request = {key: entry.get(key) for key in ("id", "event", "action", "reason", "at")}
        seen_now = observe(run)
        recent = list(reversed(_log_entries(base)[-RECENT:]))
        state = {
            "schema": SCHEMA,
            **seen_now,
            "own_info": own_info(home),
            "observed_at": _iso(now),
            "last_ok_at": _iso(now) if seen_now["exit"].get("ok") else previous.get("last_ok_at"),
            "last_request": last_request,
            "recent": recent,
        }
        _write_json_atomic(base / "state.json", state, 0o600)
        return state


def main() -> int:
    home = Path.home()
    process(home, _access_verifier(home))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
