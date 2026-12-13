#!/usr/bin/env python3
"""Connect the Art Euphoria calendar to Buffer. The API key comes from stdin or a hidden prompt.

Without --save this is a read-only check of the key and its channels. It never posts.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys

from dashboard_builder import media_buffer, media_schedule_runtime
from dashboard_builder.media_direct_publish import PublishError


ORGANIZATIONS = "query { account { organizations { id } } }"
CHANNELS = ("query($id: OrganizationId!) { channels(input: {organizationId: $id}) "
            "{ id name service type isDisconnected isLocked organizationId } }")


def discover(client) -> tuple[dict, dict]:
    """Find the two calendar accounts; returns (settings without the key, problems by platform)."""
    organizations = (client.graphql(ORGANIZATIONS, {}).get("account") or {}).get("organizations") or []
    channels = [channel for row in organizations
                for channel in client.graphql(CHANNELS, {"id": row["id"]}).get("channels") or []]
    found, problems, owners = {}, {}, set()
    for platform in media_buffer.SERVICES:
        schedule = media_schedule_runtime.config(platform)
        if schedule is None:
            problems[platform] = "schedule_unconfigured"
            continue
        results = [(media_buffer.channel_problem(channel, platform=platform, account=schedule["account"]), channel)
                   for channel in channels]
        match = next((channel for problem, channel in results if problem is None), None)
        if match is None:
            problems[platform] = next((problem for problem, _ in results if problem != "buffer_channel_mismatch"),
                                      "buffer_channel_not_connected")
            continue
        found[platform] = match["id"]
        owners.add(match["organizationId"])
    if len(owners) > 1:
        raise ValueError("buffer_channels_in_different_organizations")
    return {"organization_id": next(iter(owners), None), "channels": found}, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true", help="Store the checked key for the publishing worker.")
    args = parser.parse_args(argv)
    os.umask(0o077)
    key = (getpass.getpass("Buffer API key: ") if sys.stdin.isatty() else sys.stdin.readline()).strip()
    try:
        settings, problems = discover(media_buffer.Client(key))
        saved = False
        if args.save and settings["channels"]:
            media_schedule_runtime.save_buffer_settings({**settings, "api_key": key})
            saved = True
        print(json.dumps({"connected": sorted(settings["channels"]), "problems": problems, "saved": saved}))
        return 0 if settings["channels"] and not problems else 1
    except PublishError as error:
        print(json.dumps({"status": "blocked", "reason": str(error)}), file=sys.stderr)
    except (OSError, KeyError, TypeError, ValueError):
        print(json.dumps({"status": "blocked", "reason": "invalid_key_or_configuration"}), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
