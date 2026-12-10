#!/usr/bin/env python3
"""Scheduled Content Factory collector for Command Center «Медиа».

Runs on the Mac mini via launchd (com.pirajoke.media-factory-collect) every 30 minutes
and at load so metrics history grows without manual button clicks.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from dashboard_builder import media_factory  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect Content Factory snapshots.")
    parser.add_argument("--pages", type=int, default=2, help="Telegram pages to fetch (1..10)")
    parser.add_argument("--db", default=None, help="Optional SQLite DB path")
    parser.add_argument("--corp-media", default=None, help="Optional corp-media folder path")
    args = parser.parse_args(argv)

    try:
        result = media_factory.collect(
            pages=args.pages,
            db_path=args.db,
            corp_media_dir=args.corp_media,
        )
    except media_factory.FactoryError as exc:
        if exc.status == 409:
            print(json.dumps({"status": "skipped", "reason": exc.message}, ensure_ascii=False))
            return 0
        print(json.dumps({"status": "error", "error": exc.message, "code": exc.status}, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as exc:  # pragma: no cover - defensive CLI barrier
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False))
    return 1 if result.get("status") == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
