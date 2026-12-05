"""The owner's own window on the Mac mini counts as the owner.

Max 2026-12-05: «Итоги недели» showed only «Сохранено недель: 4» in the Command Center
window on the Mac mini. That window (a Safari web app, start_url 127.0.0.1:8880 → localhost:7777)
carries neither the Cloudflare Access sign-in nor the owner key, so every owner-only tab stayed shut.

A request is the owner's window only when all of this holds:
- it came straight to the loopback listener, not through the Cloudflare tunnel (no Cf-*/forwarding headers);
- Host is localhost/127.0.0.1 on this server's port (no DNS rebinding);
- a browser did not send it from another site (Origin and Sec-Fetch-Site);
- the client socket belongs to a process of the user that runs this server, and that process is
  not cloudflared. Other accounts on the Mac mini (for example Vlad's) fail closed: lsof run as
  this user does not see their sockets, and `-u` pins the owner's uid anyway.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from typing import Callable, Mapping

LOCAL_HOSTS = {"localhost", "127.0.0.1"}
TUNNEL_HEADERS = (
    "Cf-Ray", "Cf-Connecting-Ip", "Cf-Access-Jwt-Assertion", "Cf-Ipcountry", "Cf-Visitor",
    "Cdn-Loop", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-Ip", "Forwarded",
)
SAME_SITE_FETCH = {"same-origin", "none"}
TUNNEL_COMMANDS = ("cloudflared",)
CACHE_SECONDS = 2.0

_cache: dict[tuple[int, int], tuple[float, bool]] = {}
_cache_lock = threading.Lock()


def _header(headers: Mapping[str, str], name: str) -> str:
    getter = getattr(headers, "get", None)
    value = getter(name) if getter else None
    if value is None and isinstance(headers, dict):
        lowered = {key.lower(): val for key, val in headers.items()}
        value = lowered.get(name.lower())
    return str(value or "").strip()


def request_is_local_page(headers: Mapping[str, str], port: int) -> bool:
    """Headers say: straight to the loopback port, from this page or a direct tool, not the tunnel."""
    if any(_header(headers, name) for name in TUNNEL_HEADERS):
        return False
    host = _header(headers, "Host").lower()
    name, _, host_port = host.rpartition(":")
    if name not in LOCAL_HOSTS or host_port != str(port):
        return False
    origin = _header(headers, "Origin")
    if origin and origin.lower() not in {f"http://{h}:{port}" for h in LOCAL_HOSTS}:
        return False
    fetch_site = _header(headers, "Sec-Fetch-Site").lower()
    if fetch_site and fetch_site not in SAME_SITE_FETCH:
        return False
    return True


def _lsof() -> str | None:
    for candidate in ("/usr/sbin/lsof", shutil.which("lsof")):
        if candidate and os.path.exists(candidate):
            return candidate
    return None


def peer_is_owner_process(
    client_address, port: int, *,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    uid: int | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """The client end of this loopback connection is a process of this user, and not the tunnel."""
    try:
        ip, client_port = client_address[0], int(client_address[1])
    except (TypeError, ValueError, IndexError):
        return False
    if ip != "127.0.0.1" or not 0 < client_port < 65536:
        return False
    key = (client_port, port)
    now = clock()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    lsof = _lsof() if run is subprocess.run else "lsof"
    result = False
    if lsof:
        owner_uid = os.getuid() if uid is None else uid
        try:
            out = run(
                [lsof, "-nP", "-a", "-u", str(owner_uid), f"-iTCP@127.0.0.1:{client_port}", "-Fpcn"],
                capture_output=True, text=True, timeout=3, check=False,
            ).stdout or ""
        except (OSError, subprocess.SubprocessError):
            out = ""
        wanted = f"127.0.0.1:{client_port}->127.0.0.1:{port}"
        command = ""
        for line in out.splitlines():
            if line.startswith("p"):
                command = ""
            elif line.startswith("c"):
                command = line[1:]
            elif line.startswith("n") and line[1:].split(" ", 1)[0] == wanted:
                result = not any(tunnel in command.lower() for tunnel in TUNNEL_COMMANDS)
                break
    with _cache_lock:
        _cache[key] = (now, result)
        if len(_cache) > 512:
            for stale in [k for k, (at, _) in _cache.items() if now - at >= CACHE_SECONDS]:
                _cache.pop(stale, None)
    return result


def is_owner_window(headers: Mapping[str, str], client_address, port: int, **kwargs) -> bool:
    return request_is_local_page(headers, port) and peer_is_owner_process(client_address, port, **kwargs)


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
