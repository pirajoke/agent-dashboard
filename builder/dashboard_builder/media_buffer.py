"""Publish one Art Euphoria post through Buffer and wait for its public link.

Buffer holds the social network access, so this path needs neither a Meta app nor paid X API
credits. Every attempt ends in one of three states, and only the first may be sent again:
nothing was sent (NotSent), Buffer has the post (AwaitingDelivery), or the outcome is unknown.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import json
from pathlib import Path
import re
import time
from urllib import error, request
from urllib.parse import urlsplit

from . import media_direct_publish
from .media_direct_publish import AwaitingDelivery, CheckLater, NotSent, PublishError, Rejected


API_URL = "https://api.buffer.com"
UPLOAD_URL = "https://uploads.buffer.com/uploads"
SERVICES = {"instagram": "instagram", "x": "twitter"}
# Buffer answered without running the request, so nothing can have been created.
REFUSED = re.compile(r"provider_http_(?:401|403|429)")
# The file is too large, of a wrong type or unreadable; another slot will not change that.
BAD_FILE = re.compile(r"provider_http_(?:413|415|422)")
REFUSED_CODES = {"UNAUTHORIZED", "FORBIDDEN", "RATE_LIMIT_EXCEEDED"}
RATE_LIMIT_WAIT = 15 * 60  # Buffer's shortest window, used when it names no time or fails
REFUSED_TYPES = {"UnauthorizedError", "NotFoundError", "LimitReachedError"}
MAX_REPLY = 1024 * 1024
ASSET_LIFE = timedelta(days=6)  # Buffer deletes files that no post uses after seven days
# One check right after the send. The queue spaces out the later ones (media_schedule.CHECKS),
# so a post costs at most five requests: 12 posts a day stay under the Free 2,000 in 30 days.
FIRST_CHECK = 30

_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
_CHANNEL = ("query($id: ChannelId!) { channel(input: {id: $id}) "
            "{ id name service type isDisconnected isLocked organizationId } }")
_CREATE = ("mutation($input: CreatePostInput!) { createPost(input: $input) { __typename "
           "... on PostActionSuccess { post { id } } ... on MutationError { message } } }")
_POST = "query($id: PostId!) { post(input: {id: $id}) { id status externalLink sentAt channelId } }"


_RECENT = ("query($input: PostsInput!) { posts(first: 50, input: $input) "
           "{ edges { node { id text channelId assets { id } } } } }")


class RateLimited(PublishError):
    def __init__(self, retry_after: object):
        super().__init__("provider_http_429")
        value = str(retry_after or "").strip()
        self.retry_after = int(value) if re.fullmatch(r"[0-9]{1,8}", value) else RATE_LIMIT_WAIT


class GraphQLFailure(PublishError):
    """Buffer reported errors; `data` may still prove what happened."""

    def __init__(self, errors: object, data: object):
        super().__init__("provider_graphql_error")
        rows = errors if isinstance(errors, list) else [errors]
        rows = [row if isinstance(row, dict) else {} for row in rows]
        self.codes = {(row.get("extensions") or {}).get("code") for row in rows}
        # An error below the mutation (for example at createPost.post.id) means that it did run.
        self.before_execution = all(row.get("path") in (None, [], ["createPost"]) for row in rows)
        self.data = data if isinstance(data, dict) else {}


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, message, headers, new_url):
        return None


class Client:
    """Minimal Buffer client: GraphQL calls and one-request file uploads."""

    def __init__(self, api_key: str):
        self._key = api_key
        self._opener = request.build_opener(request.ProxyHandler({}), _NoRedirect())

    def _send(self, url: str, data: bytes, headers: dict) -> dict:
        req = request.Request(url, data=data, method="POST",
                              headers={"Authorization": f"Bearer {self._key}", **headers})
        try:
            with self._opener.open(req, timeout=60) as reply:
                result = json.loads(reply.read(MAX_REPLY + 1))
        except error.HTTPError as exc:
            if exc.code == 429:
                raise RateLimited(exc.headers.get("Retry-After")) from None
            raise PublishError(f"provider_http_{exc.code}") from None
        except (OSError, ValueError, HTTPException):
            raise PublishError("provider_response_unavailable") from None
        if not isinstance(result, dict):
            raise PublishError("invalid_provider_response")
        return result

    def graphql(self, query: str, variables: dict) -> dict:
        result = self._send(API_URL, json.dumps({"query": query, "variables": variables}).encode(),
                            {"Content-Type": "application/json"})
        if result.get("errors") or not isinstance(result.get("data"), dict):
            raise GraphQLFailure(result.get("errors"), result.get("data"))
        return result["data"]

    def upload(self, name: str, data: bytes, organization_id: str) -> dict:
        def encoded(value: str) -> str:
            return base64.b64encode(value.encode()).decode("ascii")

        return self._send(UPLOAD_URL, data, {
            "Tus-Resumable": "1.0.0",
            "Content-Type": "application/offset+octet-stream",
            "Upload-Length": str(len(data)),
            "Upload-Metadata": f"filename {encoded(name)},organizationId {encoded(organization_id)}",
        })


def validate_config(raw: object) -> dict:
    """Return the private Buffer settings, or raise ValueError without echoing any of them."""
    if not isinstance(raw, dict):
        raise ValueError("invalid_buffer_config")
    key, organization, channels = raw.get("api_key"), raw.get("organization_id"), raw.get("channels")
    if not isinstance(key, str) or not re.fullmatch(r"[\x21-\x7e]{16,4096}", key):
        raise ValueError("invalid_buffer_key")
    if not isinstance(organization, str) or not _ID.fullmatch(organization):
        raise ValueError("invalid_buffer_organization")
    if (not isinstance(channels, dict) or not channels or not set(channels) <= set(SERVICES)
            or not all(isinstance(value, str) and _ID.fullmatch(value) for value in channels.values())):
        raise ValueError("invalid_buffer_channels")
    return {"api_key": key, "organization_id": organization, "channels": dict(channels)}


# Every answer of channel_problem: Buffer's channel itself cannot take this post.
CHANNEL_PROBLEMS = ("buffer_channel_mismatch", "buffer_channel_disconnected",
                    "buffer_instagram_needs_professional_account")


def channel_problem(channel: object, *, platform: str, account: str) -> str | None:
    """Explain why a Buffer channel cannot publish for this account on its own."""
    if not isinstance(channel, dict) or channel.get("service") != SERVICES[platform]:
        return "buffer_channel_mismatch"
    if str(channel.get("name") or "").lstrip("@").casefold() != account.casefold():
        return "buffer_channel_mismatch"
    if channel.get("isDisconnected") is not False or channel.get("isLocked") is not False:
        return "buffer_channel_disconnected"
    if platform == "instagram" and channel.get("type") == "profile":
        # Personal profiles only get a phone reminder; nothing would be published.
        return "buffer_instagram_needs_professional_account"
    return None


def _public_link(platform: str, account: str, link: object) -> tuple[str, str] | None:
    if not media_direct_publish._https_url(link):
        return None
    parts = urlsplit(link)
    host = (parts.hostname or "").removeprefix("www.")
    if platform == "x":
        match = re.fullmatch(r"/[A-Za-z0-9_]+/status/([1-9][0-9]{0,31})/?", parts.path)
        if host in ("x.com", "twitter.com") and match:
            return match[1], f"https://x.com/{account}/status/{match[1]}"
        return None
    match = re.fullmatch(r"(?:/[A-Za-z0-9_.]+)?/(p|reel)/([A-Za-z0-9_-]+)/?", parts.path)
    if host == "instagram.com" and match:
        kind, external_id = match.groups()
        return external_id, f"https://www.instagram.com/{kind}/{external_id}/"
    return None


def _upload_all(files: list[bytes], settings: dict, journal, client, *, video: bool) -> list[str]:
    now = datetime.now(timezone.utc)
    started = journal.state.get("buffer_assets_at")
    if started is None or now - media_direct_publish.parse_timestamp(started) > ASSET_LIFE:
        journal.save(buffer_assets=[], buffer_assets_at=now.isoformat())
    assets = journal.state["buffer_assets"]
    for number, data in enumerate(files[len(assets):], len(assets) + 1):
        extension = "png" if data.startswith(b"\x89PNG") else "jpg"
        name = "video.mp4" if video else f"slide-{number:02d}.{extension}"
        try:
            asset = client.upload(name, data, settings["organization_id"])
        except PublishError as exc:
            if BAD_FILE.fullmatch(str(exc)):
                raise Rejected("provider_rejected") from None
            raise
        asset_id = asset.get("id")
        if asset.get("status") != "ready" or not isinstance(asset_id, str) or not _ID.fullmatch(asset_id):
            raise PublishError("buffer_asset_not_ready")
        assets = [*assets, asset_id]
        journal.save(buffer_assets=assets)
    return assets


def _created_id(result: object) -> str | None:
    post = result.get("post") if isinstance(result, dict) else None
    post_id = post.get("id") if isinstance(post, dict) else None
    return post_id if isinstance(post_id, str) and _ID.fullmatch(post_id) else None


def _create(manifest: dict, files: list[bytes], settings: dict, journal, client, guard) -> None:
    platform = manifest["platform"]
    video = "video" in manifest
    channel_id = settings["channels"][platform]
    try:
        channel = client.graphql(_CHANNEL, {"id": channel_id}).get("channel")
        problem = channel_problem(channel, platform=platform, account=manifest["account"])
        if problem:
            raise NotSent(problem)
        if files:
            ids = _upload_all(files, settings, journal, client, video=video)
            assets = [{"video" if video else "image": {"id": asset}} for asset in ids]
            if video and platform == "instagram":
                # Buffer supports choosing the thumbnail frame on Instagram.
                assets[0]["video"]["metadata"] = {"thumbnailOffset": manifest["thumbnailOffset"]}
        else:
            # Slides added by link are fetched by Buffer itself.
            assets = [{"image": {"url": url}} for url in manifest["images"]]
        guard()
    except (NotSent, Rejected):
        raise
    except GraphQLFailure as exc:
        # Buffer turned the request down (no access, a limit): the same as a refused create.
        raise NotSent("provider_refused" if exc.codes and exc.codes <= REFUSED_CODES else str(exc)) from None
    except PublishError as exc:
        raise NotSent(str(exc)) from None

    body = {
        "text": manifest["text"] if platform == "x" else manifest["caption"],
        "channelId": channel_id,
        "schedulingType": "automatic",
        "mode": "shareNow",
        "assets": assets,
    }
    if platform == "instagram":
        body["metadata"] = {"instagram": {"type": "reel" if video else "post", "shouldShareToFeed": True}}
    journal.save(pending="buffer_post", pending_at=datetime.now(timezone.utc).isoformat())
    refused = False
    try:
        result = client.graphql(_CREATE, {"input": body}).get("createPost")
    except GraphQLFailure as exc:
        result = exc.data.get("createPost")
        refused = result is None and exc.before_execution and exc.codes <= REFUSED_CODES
    except PublishError as exc:
        result, refused = None, REFUSED.fullmatch(str(exc)) is not None

    post_id = _created_id(result)
    if post_id:
        journal.save(pending=None, buffer_post=post_id)
        return
    kind = result.get("__typename") if isinstance(result, dict) else None
    if refused or kind in REFUSED_TYPES:
        journal.save(pending=None)
        raise NotSent("provider_refused")
    if kind == "InvalidInputError":
        # Buffer will never accept this text or media, so another slot cannot help.
        journal.save(pending=None)
        raise Rejected("provider_rejected")
    # A lost, partial or unexpected reply does not prove that Buffer did not take the post.
    # The entry stays pending, and the next checks look for the post instead of sending again.
    raise AwaitingDelivery("awaiting_confirmation")


def _read(client, query: str, variables: dict) -> dict:
    """Look something up. A failed look-up says nothing about the post, so it is repeated later."""
    try:
        return client.graphql(query, variables)
    except RateLimited as exc:
        raise CheckLater("buffer_rate_limited", exc.retry_after) from None
    except GraphQLFailure as exc:
        if exc.codes == {"NOT_FOUND"}:
            return {}
        if "RATE_LIMIT_EXCEEDED" in exc.codes:
            raise CheckLater("buffer_rate_limited", RATE_LIMIT_WAIT) from None
        raise CheckLater("buffer_check_failed", RATE_LIMIT_WAIT) from None
    except PublishError:
        raise CheckLater("buffer_check_failed", RATE_LIMIT_WAIT) from None


def _lines(text: object) -> str:
    return str(text or "").replace("\r\n", "\n").strip()


def _find_created(manifest: dict, settings: dict, journal, client) -> None:
    """After a lost reply, find the one post with this text and exactly the media uploaded for it."""
    assets = journal.state.get("buffer_assets")
    if not assets:
        # Slides added by link have no identity of their own, and the same text proves nothing.
        raise AwaitingDelivery("awaiting_confirmation")
    channel_id = settings["channels"][manifest["platform"]]
    text = manifest["text"] if manifest["platform"] == "x" else manifest["caption"]
    since = media_direct_publish.parse_timestamp(journal.state["pending_at"]) - timedelta(minutes=2)
    found = _read(client, _RECENT, {"input": {
        "organizationId": settings["organization_id"],
        "filter": {"channelIds": [channel_id], "createdAt": {"start": since.isoformat()}},
        "sort": [{"field": "createdAt", "direction": "asc"}],
    }}).get("posts")
    matches = set()
    for edge in found.get("edges") or [] if isinstance(found, dict) else []:
        node = edge.get("node") if isinstance(edge, dict) else None
        if not isinstance(node, dict) or node.get("channelId") != channel_id:
            continue
        attached = [asset.get("id") for asset in node.get("assets") or [] if isinstance(asset, dict)]
        if attached == assets and _lines(node.get("text")) == _lines(text):
            matches.add(_created_id({"post": node}))
    if len(matches) != 1 or None in matches:
        raise AwaitingDelivery("awaiting_confirmation")
    journal.save(pending=None, buffer_post=matches.pop())


def _delivered(manifest: dict, settings: dict, journal, client) -> dict | None:
    platform = manifest["platform"]
    post = _read(client, _POST, {"id": journal.state["buffer_post"]}).get("post")
    if (not isinstance(post, dict) or post.get("id") != journal.state["buffer_post"]
            or post.get("channelId") != settings["channels"][platform]):
        return None
    if post.get("status") == "error":
        raise Rejected("delivery_failed")
    link = _public_link(platform, manifest["account"], post.get("externalLink"))
    if post.get("status") != "sent" or link is None:
        return None
    try:
        when = media_direct_publish.parse_timestamp(post.get("sentAt"))
        if when.tzinfo is None:
            raise ValueError
    except (TypeError, ValueError):
        when = datetime.now(timezone.utc)
    return {
        "external_id": link[0], "url": link[1], "published_at": when.isoformat(),
        "format": "video" if "video" in manifest else ("пост" if platform == "x" else "карусель"),
        "excerpt": manifest["text"] if platform == "x" else manifest["caption"],
    }


def publish(manifest: dict, journal_path: Path, settings: dict, client, record: Callable[[dict], dict], *,
            guard: Callable[[], None] = lambda: None, sleep: Callable[[float], None] = time.sleep) -> dict:
    """Send once, then return a verified receipt; safe to call again for the same queue row."""
    # The slot may move after a NotSent, so it is not part of the post identity.
    manifest = {key: value for key, value in manifest.items() if key != "publish_at"}
    digest, files = media_direct_publish._digest(manifest, allow_video=True)
    if "posts" in manifest:
        raise Rejected("buffer_threads_unsupported")
    try:
        with media_direct_publish._locked_journal(journal_path):
            return _publish_locked(manifest, digest, files, journal_path, settings, client, record, guard, sleep)
    except PublishError as exc:
        if str(exc) == "publication_in_progress":
            # Another run holds this post; its journal will answer the next check.
            raise CheckLater(str(exc)) from None
        raise


def _publish_locked(manifest, digest, files, journal_path, settings, client, record, guard, sleep) -> dict:
    journal = media_direct_publish._Journal(journal_path, digest)
    transport = journal.state.get("transport")
    if transport != "buffer" and set(journal.state) != {"digest"}:
        raise PublishError("publication_requires_reconciliation")
    if journal.state.get("receipt") is not None:
        return journal.state["receipt"]
    if journal.state.get("media_record") is None:
        if transport is None:
            # From here on the direct Meta and X path refuses this post.
            journal.save(transport="buffer", format="video" if "video" in manifest else "images")
        if journal.state.get("pending"):
            _find_created(manifest, settings, journal, client)
        elif journal.state.get("buffer_post") is None:
            _create(manifest, files, settings, journal, client, guard)
            sleep(FIRST_CHECK)
        published = _delivered(manifest, settings, journal, client)
        if published is None:
            raise AwaitingDelivery("awaiting_confirmation")
        journal.save(media_record={
            **published, "platform": manifest["platform"], "title": manifest["title"],
            "status": "published", "source_kind": "buffer",
        })
    try:
        return media_direct_publish.finish(manifest, journal, record)
    except PublishError as exc:
        # The post is public; only the local record is missing, and its data is in the journal.
        raise CheckLater(str(exc)) from None
