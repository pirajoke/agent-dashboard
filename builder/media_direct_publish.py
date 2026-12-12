#!/usr/bin/env python3
"""Publish one approved edition from an owner-controlled Mac mini."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from urllib import error, request

from dashboard_builder import media_direct_publish, media_factory


ORIGINS = {"instagram": "https://graph.instagram.com/v27.0", "x": "https://api.x.com"}
TOKEN_NAMES = {"instagram": "MEDIA_INSTAGRAM_ACCESS_TOKEN", "x": "MEDIA_X_ACCESS_TOKEN"}
MAX_MANIFEST_SIZE = 64 * 1024


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, message, headers, new_url):
        return None


def api_request(platform: str, token: str):
    origin = ORIGINS[platform]
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect())

    def call(method: str, path: str, payload: dict | None) -> dict:
        if not path.startswith("/") or path.startswith("//") or "\\" in path:
            raise media_direct_publish.PublishError("invalid_provider_path")
        body = json.dumps(payload).encode() if payload is not None else None
        req = request.Request(
            origin + path,
            data=body,
            method=method,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        try:
            with opener.open(req, timeout=30) as reply:
                data = json.loads(reply.read(1024 * 1024 + 1))
        except error.HTTPError as exc:
            raise media_direct_publish.PublishError(f"provider_http_{exc.code}") from None
        except (OSError, ValueError):
            raise media_direct_publish.PublishError("provider_response_unavailable") from None
        if not isinstance(data, dict):
            raise media_direct_publish.PublishError("invalid_provider_response")
        return data

    return call


def read_manifest(path: Path) -> dict:
    with path.open("rb") as source:
        data = source.read(MAX_MANIFEST_SIZE + 1)
    if len(data) > MAX_MANIFEST_SIZE:
        raise ValueError("manifest_too_large")
    manifest = json.loads(data)
    if not isinstance(manifest, dict):
        raise ValueError("invalid_manifest")
    job = manifest.get("id")
    if not isinstance(job, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", job):
        raise ValueError("invalid_manifest_id")
    platform = manifest.get("platform")
    if not isinstance(platform, str) or platform not in ORIGINS:
        raise ValueError("unsupported_platform")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--execute", action="store_true", help="Send this approved edition to its account.")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        manifest = read_manifest(args.manifest)
        platform, job = manifest["platform"], manifest["id"]
        details = {"id": job, "platform": platform, "account": manifest.get("account")}
        token = os.environ.get(TOKEN_NAMES[platform], "").strip()
        if not args.execute:
            print(json.dumps({**details, "status": "preview", "provider_configured": bool(token)}))
            return 0
        due = manifest.get("publish_at")
        if due is not None:
            if not isinstance(due, str):
                raise ValueError("invalid_publish_at")
            when = media_direct_publish.parse_timestamp(due)
            if when.tzinfo is None:
                raise ValueError("publish_at_requires_timezone")
            if when > datetime.now(timezone.utc):
                print(json.dumps({**details, "status": "not_due"}))
                return 0
        if not token:
            raise media_direct_publish.PublishError(f"missing_configuration:{TOKEN_NAMES[platform]}")
        db = media_factory.default_db_path()
        journal = db.parent / "direct-publisher" / f"{job}.json"
        result = media_direct_publish.publish(
            manifest,
            journal,
            api_request(platform, token),
            lambda record: media_factory.create_publication(record, db_path=db),
        )
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except media_direct_publish.PublishError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}), file=sys.stderr)
    except (OSError, TypeError, ValueError):
        print(json.dumps({"status": "blocked", "reason": "invalid_input_or_configuration"}), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
