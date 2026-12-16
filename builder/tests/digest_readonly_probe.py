"""Probe for test_assistant_digest_readonly: builds the real «Спросить» prompt with every real digest source in a
throwaway HOME and reports every write attempt. Run only as a subprocess with HOME pointing at an empty temp dir.

Guards (all threads): open/io.open/os.open for writing, sqlite3.connect without ``mode=ro``, mkdir/rename/replace/
remove/unlink, subprocesses and sockets. A guarded call is recorded and refused. The HOME tree is compared before
and after, after every late reader has finished.
"""
from __future__ import annotations

import builtins
import importlib.util
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import urllib.request
from pathlib import Path

BUILDER = Path(__file__).resolve().parents[1]
HOME = Path(os.environ["HOME"]).resolve()
assert HOME.name.startswith("cc-digest-home"), "run only with a temporary HOME"

events: list[str] = []   # write attempts: the test fails on any
outside: list[str] = []  # network and subprocesses: refused to keep the probe hermetic, not failures
_open, _io_open, _os_open, _connect = builtins.open, io.open, os.open, sqlite3.connect
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


def _refuse(kind: str, target: object) -> None:
    events.append(f"{kind}: {target}")
    raise PermissionError(f"digest must not {kind}")


def _outside(kind: str, target: object) -> None:
    outside.append(f"{kind}: {str(target)[:80]}")
    raise OSError(f"probe is offline: {kind}")


def tree() -> dict[str, tuple[int, int]]:
    out = {}
    for root, dirs, files in os.walk(HOME):
        for name in dirs + files:
            path = Path(root) / name
            stat = path.lstat()
            out[str(path.relative_to(HOME))] = (stat.st_size, stat.st_mtime_ns)
    return out


def guarded_open(file, mode="r", *args, **kwargs):
    if any(flag in mode for flag in "wax+"):
        _refuse("open for writing", file)
    return _open(file, mode, *args, **kwargs)


def guarded_io_open(file, mode="r", *args, **kwargs):
    if any(flag in mode for flag in "wax+"):
        _refuse("open for writing", file)
    return _io_open(file, mode, *args, **kwargs)


def guarded_os_open(path, flags, *args, **kwargs):
    if flags & _WRITE_FLAGS:
        _refuse("os.open for writing", path)
    return _os_open(path, flags, *args, **kwargs)


def guarded_connect(database, *args, **kwargs):
    if not (kwargs.get("uri") and "mode=ro" in str(database)):
        _refuse("sqlite connect read-write", database)
    return _connect(database, *args, **kwargs)


def guard() -> None:
    builtins.open = guarded_open
    io.open = guarded_io_open
    os.open = guarded_os_open
    sqlite3.connect = guarded_connect
    for name in ("mkdir", "makedirs", "rename", "replace", "remove", "unlink", "rmdir", "symlink", "link", "truncate"):
        setattr(os, name, lambda *a, _n=name, **k: _refuse(_n, a[0] if a else "?"))
    for name in ("run", "Popen", "call", "check_call", "check_output"):
        setattr(subprocess, name, lambda *a, _n=name, **k: _outside(f"subprocess.{_n}", a[0] if a else "?"))
    socket.socket.connect = lambda self, address: _outside("socket connect", address)  # type: ignore[method-assign]
    urllib.request.urlopen = lambda *a, **k: _outside("urlopen", getattr(a[0], "full_url", a[0]) if a else "?")


def main() -> None:
    if "--with-media-db" in sys.argv:
        sys.path.insert(0, str(BUILDER))
        from dashboard_builder import media_factory
        db = media_factory.default_db_path()
        media_factory.open_db(db).close()  # a synthetic, empty, closed WAL database, as after a collector run
    spec = importlib.util.spec_from_file_location("dashboard_readonly_probe", BUILDER / "dashboard-server-m4.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    if "--old-media-reader" in sys.argv:  # self-check: the media tab's own reader writes and must be caught
        real = server._assistant_digest_sources
        server._assistant_digest_sources = lambda: real() + [server.cc_digest.Source(
            "media-factory", "Контент-завод", server.media_factory.overview, server.cc_digest.render_media)]
        server.CC_DIGEST = server.cc_digest.Digest(server._assistant_digest_sources,
                                                   extras={"architecture": server._architecture_payload})
    before = tree()
    guard()
    request = server.cc_assistant.parse_request({"question": "Что сейчас важно?", "page": "work", "page_text": "x"})
    server.CC_DIGEST.refresh()
    server.CC_DIGEST.join(15)  # late readers must not write either
    prompt = server._assistant_prompt(request, "2025-01-01 10:00")
    after = tree()
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    print(json.dumps({"events": events, "outside": outside, "changed": changed, "prompt_chars": len(prompt),
                      "sections": prompt.count("### ")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
