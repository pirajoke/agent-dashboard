"""Private campaign drafts. No provider, network or schedule access."""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .media_factory import default_db_path


class Conflict(Exception):
    """The editor opened an earlier snapshot."""


def field(obj, key, size=240, optional=False):
    value = obj.get(key, "")
    if not isinstance(value, str) or len(value) > size or (not optional and not value.strip()):
        raise ValueError(key)
    value = value.strip()
    value.encode("utf-8")
    return value


def link(obj, key):
    value = field(obj, key, 1000, True)
    if value:
        url = urlsplit(value)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or "\\" in value or any(c.isspace() or ord(c) < 32 for c in value)):
            raise ValueError(key)
        _ = url.port
    return value


def script(obj):
    lines = obj.get("scenes")
    if not isinstance(lines, list) or len(lines) != 3:
        raise ValueError("scenes")
    return [field({"line": line}, "line", 400) for line in lines]


def change(item, body):
    action = body.get("action")
    now = datetime.now(timezone.utc).isoformat()
    if action == "create":
        if item is not None:
            raise Conflict()
        item = {key: field(body, key) for key in ("product", "audience", "goal", "title", "network")}
        item.update(reference=link(body, "reference"), landing=link(body, "landing"),
                    note=field(body, "note", 500, True), versions=[], pending="", approved=False)
    elif item is None:
        raise Conflict()
    if action == "replace":
        if item["pending"]:
            raise Conflict()
        scene = body.get("index")
        if type(scene) is not int or scene not in range(3):
            raise ValueError("index")
        lines = list(item["versions"][-1]["scenes"])
        lines[scene] = field(body, "replacement", 400)
        item["pending"] = field(body, "feedback", 800)
        body = {"scenes": lines}
    if action in ("create", "revise", "replace"):
        scenes = script(body)
        if item["versions"] and scenes == item["versions"][-1]["scenes"]:
            raise ValueError("unchanged")
        if len(item["versions"]) >= 100:
            raise ValueError("versions")
        item["versions"].append(dict(scenes=scenes, feedback=item["pending"], created=now, metrics={}))
        item.update(pending="", approved=False)
    elif action == "comment":
        if item["pending"]:
            raise Conflict()
        item.update(pending=field(body, "feedback", 800), approved=False)
    elif action == "approve":
        if item["pending"]:
            raise Conflict()
        item["approved"] = True
    elif action == "metrics":
        metrics = {}
        for key in ("views", "clicks", "leads", "sales"):
            value = body[key]
            if value is not None and (type(value) is not int or not 0 <= value <= 10**10):
                raise ValueError(key)
            metrics[key] = value
        item["versions"][-1]["metrics"] = metrics
    elif action == "brief":
        item.update(reference=link(body, "reference"), landing=link(body, "landing"),
                    note=field(body, "note", 500, True), approved=False)
    else:
        raise ValueError("action")
    item["updated"] = now
    return item


def studio(body=None):
    path = default_db_path().with_suffix(".studio.sqlite")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path, timeout=4)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS drafts (
            id TEXT PRIMARY KEY, rev INTEGER NOT NULL, data TEXT NOT NULL, updated TEXT NOT NULL)""")
        if body is None:
            return {"items": [dict(json.loads(row[2]), id=row[0], rev=row[1])
                              for row in db.execute("SELECT id,rev,data FROM drafts ORDER BY updated DESC")]}
        if not isinstance(body, dict):
            raise ValueError("body")
        key = str(uuid.UUID(field(body, "id", 36)))
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT rev,data FROM drafts WHERE id=?", (key,)).fetchone()
        rev = row[0] if row else 0
        if type(body.get("rev")) is not int or body["rev"] != rev:
            raise Conflict()
        item = change(json.loads(row[1]) if row else None, body)
        db.execute("INSERT OR REPLACE INTO drafts VALUES (?,?,?,?)",
                   (key, rev + 1, json.dumps(item, ensure_ascii=False), item["updated"]))
        return dict(item, id=key, rev=rev + 1)
