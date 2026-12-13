"""Faster answers from the Command Center server (Max 2026-12-09: «очень долго открываются странички»).

- `ShortCache`: one answer for a few seconds, and one request at a time per key. The page asks the same
  slow local services (health list, task bridge) several times while it starts; now they are asked once.
- `StaticFile`: the 1.6 MB page from memory, gzip-compressed once per version, with an ETag, so an
  unchanged page costs a 304 instead of the whole download. The browser still asks every time, so a new
  deploy shows up on the next load as before.
- `gzip_body`: compress a reply when the browser accepts it and it is worth it.
"""
from __future__ import annotations

import gzip
import hashlib
import threading
import time
from pathlib import Path

GZIP_MIN_BYTES = 1024


def accepts_gzip(header: str | None) -> bool:
    for part in (header or "").split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() in {"gzip", "*"}:
            q = 1.0
            for param in params.split(";"):
                key, _, value = param.strip().partition("=")
                if key.strip().lower() == "q":
                    try:
                        q = float(value)
                    except ValueError:
                        q = 0.0
            return q > 0
    return False


def gzip_body(body: bytes, accept_encoding: str | None) -> tuple[bytes, bool]:
    """(body to send, whether it is gzip). Small bodies are sent as they are."""
    if len(body) < GZIP_MIN_BYTES or not accepts_gzip(accept_encoding):
        return body, False
    return gzip.compress(body, compresslevel=5), True


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Weak comparison: Cloudflare turns a strong ETag into W/"…" when it recompresses."""
    if not if_none_match:
        return False
    bare = etag.removeprefix("W/")
    for candidate in if_none_match.split(","):
        candidate = candidate.strip()
        if candidate == "*" or candidate.removeprefix("W/") == bare:
            return True
    return False


class ShortCache:
    """Keep each answer for `ttl` seconds; concurrent callers for one key wait for a single load."""

    def __init__(self, ttl: float, *, clock=time.monotonic):
        self.ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._values: dict[str, tuple[float, object]] = {}
        self._key_locks: dict[str, threading.Lock] = {}

    def get(self, key: str, load):
        with self._lock:
            hit = self._values.get(key)
            if hit and self._clock() - hit[0] < self.ttl:
                return hit[1]
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        with key_lock:
            with self._lock:
                hit = self._values.get(key)
                if hit and self._clock() - hit[0] < self.ttl:
                    return hit[1]
            value = load()  # an error is not kept: the next caller tries again
            with self._lock:
                self._values[key] = (self._clock(), value)
            return value

    def clear(self) -> None:
        with self._lock:
            self._values.clear()


class StaticFile:
    """One file kept in memory with its gzip copy and ETag; reloaded when its size or mtime changes."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._stamp: tuple[int, int] | None = None
        self._body = b""
        self._gzip = b""
        self.etag = ""

    def load(self) -> "StaticFile":
        info = self.path.stat()
        stamp = (info.st_mtime_ns, info.st_size)
        with self._lock:
            if stamp != self._stamp:
                body = self.path.read_bytes()
                self._body = body
                self._gzip = gzip.compress(body, compresslevel=6)
                self.etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
                self._stamp = stamp
        return self

    def body(self, accept_encoding: str | None) -> tuple[bytes, bool]:
        with self._lock:
            if accepts_gzip(accept_encoding) and len(self._gzip) < len(self._body):
                return self._gzip, True
            return self._body, False
