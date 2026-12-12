"""Owner-only links for the Media directory."""

import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit, urlunsplit

from . import media_factory

FILENAME = "channel-directory.json"
PRIVATE_PREFIX = ".channel-directory-"
EDIT_LIMIT = 4096
MAX_BYTES = 64 * 1024
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
GROUPS = {"singularity", "mars", "personal"}
HOSTS = {
    "t.me": "telegram",
    "www.t.me": "telegram",
    "x.com": "x",
    "www.x.com": "x",
    "twitter.com": "x",
    "www.twitter.com": "x",
    "instagram.com": "instagram",
    "www.instagram.com": "instagram",
    "linkedin.com": "linkedin",
    "www.linkedin.com": "linkedin",
}
PLATFORMS = {*HOSTS.values(), ""}


class DirectoryError(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def directory_path() -> Path:
    return media_factory.default_db_path().parent / FILENAME


def _url_parts(value: str):
    if not isinstance(value, str) or len(value) > 1024:
        raise ValueError("invalid_url")
    value = value.strip()
    if not value:
        return None
    if "\\" in value or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("invalid_url")
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.path.strip("/"):
        raise ValueError("invalid_url")
    return parts._replace(netloc=parts.netloc.lower())


def _profile_url(value: str, platform: str) -> str:
    parts = _url_parts(value)
    if parts is None:
        return ""
    target = HOSTS.get(parts.netloc)
    if target is None or (platform and target != platform):
        raise ValueError("invalid_url")
    return urlunsplit(parts)


def _buffer_url(value: str) -> str:
    parts = _url_parts(value)
    if parts is None:
        return ""
    if parts.netloc != "publish.buffer.com" or not re.fullmatch(r"/channels/[a-f0-9]{24}/schedule", parts.path):
        raise ValueError("invalid_url")
    return urlunsplit(parts._replace(query="", fragment=""))


def _project(record: dict) -> dict:
    key, group, name, platform = (record[field] for field in ("id", "group", "name", "platform"))
    if (not all(isinstance(value, str) for value in (key, group, name, platform))
            or not ID.fullmatch(key) or group not in GROUPS
            or not 1 <= len(name.strip()) <= 120 or platform not in PLATFORMS):
        raise ValueError("invalid_channel")
    profile = _profile_url(record.get("url", ""), platform)
    return {
        "id": key, "group": group, "name": name.strip(), "platform": platform,
        "url": profile, "manage_url": _buffer_url(record.get("manage_url", "")) if profile else "",
    }


def _load(path: Path) -> tuple[dict, list[dict]]:
    try:
        # Keep ownership with the configured file so a later save cannot leave
        # a private manifest behind an unprotected static alias.
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("invalid_file")
        with path.open("rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("invalid_size")
        document = json.loads(raw)
        channels = document["channels"]
        if not isinstance(channels, list) or len(channels) > 64:
            raise ValueError("invalid_channels")
        rows = [_project(record) for record in channels]
        if len({row["id"] for row in rows}) != len(rows):
            raise ValueError("duplicate_channel")
        return document, rows
    except FileNotFoundError:
        return {"channels": []}, []
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise DirectoryError(503, "channel_directory_unavailable") from error


def overview() -> dict:
    _, rows = _load(directory_path())
    return {"channels": rows}


def _save(path: Path, document: dict) -> None:
    raw = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise DirectoryError(400, "channel_directory_too_large")
    fd, temporary = tempfile.mkstemp(prefix=PRIVATE_PREFIX, dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def edit(body: dict) -> dict:
    if not isinstance(body, dict) or set(body) != {"id", "url"} or not isinstance(body["id"], str):
        raise DirectoryError(400, "invalid_request")
    key = body["id"]
    if not ID.fullmatch(key):
        raise DirectoryError(400, "invalid_request")
    path = directory_path()
    if not path.parent.is_dir():
        raise DirectoryError(404, "channel_not_found")
    try:
        lock_path = path.with_name(PRIVATE_PREFIX + "lock")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            document, rows = _load(path)
            for record, row in zip(document["channels"], rows):
                if row["id"] == key:
                    try:
                        url = _profile_url(body["url"], row["platform"])
                    except ValueError as error:
                        raise DirectoryError(400, "invalid_url") from error
                    if url != row["url"]:
                        record.update(url=url, manage_url="")
                        row.update(url=url, manage_url="")
                        _save(path, document)
                    return {"channels": rows}
    except OSError as error:
        raise DirectoryError(503, "channel_directory_unavailable") from error
    raise DirectoryError(404, "channel_not_found")
