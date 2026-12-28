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
import unicodedata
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
DELIVERY_CLOCK_SKEW = timedelta(minutes=10)
DELIVERY_CREATION_MARGIN = timedelta(minutes=10)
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
_POST = ("query($id: PostId!) { post(input: {id: $id}) "
         "{ id status externalLink sentAt channelId text error { message rawError } } }")
_POST_ASSETS = ("query($id: PostId!) { post(input: {id: $id}) { id channelId assets "
                "{ id source status ... on VideoAsset { video { thumbnailOffset } } } } }")


_RECENT = ("query($input: PostsInput!) { posts(first: 50, input: $input) "
           "{ edges { node { id text channelId assets { id } } } } }")
_SENT = ("query($input: PostsInput!, $after: String) { posts(first: 50, input: $input, after: $after) "
         "{ edges { node { id status text channelId externalLink createdAt sentAt assets { id source } } } "
         "pageInfo { hasNextPage endCursor } } }")
# Instagram can flag a post as spam and publish it anyway. Buffer then syncs the network's own record
# of it into the channel (status sent, via network) a minute or more later.
_NETWORK = ("query($input: PostsInput!, $after: String) { posts(first: 50, input: $input, after: $after) "
            "{ edges { node { id status via text channelId externalLink createdAt sentAt } } "
            "pageInfo { hasNextPage endCursor } } }")
# Every post of a channel whatever its state: used to prove that a lost request created nothing.
_ANY = ("query($input: PostsInput!, $after: String) { posts(first: 50, input: $input, after: $after) "
        "{ edges { node { id text channelId createdAt assets { id } } } pageInfo { hasNextPage endCursor } } }")
UNSENT_AFTER = timedelta(hours=1)  # a lost request is not called unsent before this
NETWORK_WINDOW = timedelta(hours=25)  # how long after the attempt the network's record may appear
NETWORK_PAGES = 4
_TRANSIENT = re.compile(
    r"\b(?:unknown error|please retry|try again|temporar(?:y|ily)|transient|"
    r"time[ -]?outs?|timed out|connection reset|internal server error|bad gateway|"
    r"service unavailable|(?:http|status(?: code)?|error|code)[ _:=/-]*5(?:\d{2}|xx))\b",
    re.IGNORECASE,
)
_PERMANENT = re.compile(
    r"\b(?:aspect ratio|dimensions?|caption|too long|too (?:large|small)|rejected|"
    r"unsupported|not supported|invalid|permissions?|auth(?:entication|orization)?|unauthori[sz]ed|"
    r"forbidden|credentials?|tokens?|disconnect(?:ed|ion)?|reconnect|account locked|"
    r"policy|guidelines?|copyright|violat\w*|not allowed|access denied|"
    r"(?:http|status(?: code)?|error|code)[ _:=/-]*4\d{2})\b",
    re.IGNORECASE,
)
_RESTRICTION = re.compile(
    r"\b(?:flagged this post as potential spam|restrict certain activity|action (?:was )?blocked|"
    r"temporarily blocked|application request limit reached)\b", re.IGNORECASE,
)
_NETWORK_RATE_LIMIT = re.compile(
    r"\b(?:instagram(?:'s)?(?: api)?[\s:,-]+|(?:error broadcasting to|failed to publish(?: to)?|from|by)"
    r" instagram\b[^\n]*\b)rate[ -]limit(?:s|ed|ing)?\b",
    re.IGNORECASE,
)


class RetryDelivery(Rejected):
    """The first post failed and Buffer's sent history is clear."""


class ProviderRestricted(Rejected):
    def __init__(self):
        super().__init__("provider_restricted")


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


def _create(manifest: dict, files: list[bytes], settings: dict, journal, client, guard, *,
            replay_assets: list | None = None, retrying: bool = False, ai_generated: bool = False) -> None:
    platform = manifest["platform"]
    video = "video" in manifest
    channel_id = settings["channels"][platform]
    try:
        channel = client.graphql(_CHANNEL, {"id": channel_id}).get("channel")
        problem = channel_problem(channel, platform=platform, account=manifest["account"])
        if problem:
            raise NotSent(problem)
        if replay_assets is not None:
            assets = replay_assets
        elif files:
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
        if ai_generated:
            # Instagram's own label for AI-generated content, such as a synthetic voice.
            body["metadata"]["instagram"]["isAiGenerated"] = True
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
    clear_pending = {"pending": None, "retry_failed": True} if retrying else {"pending": None}
    if refused or kind in REFUSED_TYPES:
        journal.save(**clear_pending)
        raise NotSent("provider_refused")
    if kind == "InvalidInputError":
        # Buffer will never accept this text or media, so another slot cannot help.
        journal.save(**clear_pending)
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
            post_id = _created_id({"post": node})
            if post_id != (journal.state.get("previous_buffer_post") or {}).get("id") or post_id is None:
                matches.add(post_id)
    if len(matches) != 1 or None in matches:
        raise AwaitingDelivery("awaiting_confirmation")
    journal.save(pending=None, buffer_post=matches.pop())


def _receipt_details(manifest: dict, post: dict) -> dict | None:
    platform = manifest["platform"]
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


def _error_fields(error: object) -> list[str]:
    return [re.sub(r'[_"]+', " ", value).strip() for key in ("message", "rawError")
            if isinstance(value := error.get(key), str)] if isinstance(error, dict) else []


def is_restriction(error: object, platform: str) -> bool:
    if platform != "instagram":
        return False
    fields = _error_fields(error)
    return any(_RESTRICTION.search(value) or _NETWORK_RATE_LIMIT.search(value) for value in fields)


def _retryable(error: object, platform: str = "instagram") -> bool:
    if is_restriction(error, platform):
        return False
    fields = _error_fields(error)
    return not any(_PERMANENT.search(value) or re.fullmatch(r"4\d{2}", value) for value in fields) and any(
        _TRANSIENT.search(value) or re.fullmatch(r"5\d{2}", value) for value in fields)


def _post(client, post_id: str, channel_id: str, query: str = _POST) -> dict:
    post = _read(client, query, {"id": post_id}).get("post")
    if not isinstance(post, dict) or post.get("id") != post_id or post.get("channelId") != channel_id:
        return {}
    return post


def check_restriction(journal_path: Path, platform: str, settings: dict, client) -> bool:
    """Inspect an existing delivery only. The journal and the Buffer post are left alone."""
    try:
        state = media_direct_publish._Journal(journal_path, None).state
    except (OSError, PublishError):
        return False
    post_id = state.get("buffer_post")
    if state.get("transport") != "buffer" or not isinstance(post_id, str) or not _ID.fullmatch(post_id):
        return False
    post = _post(client, post_id, settings["channels"][platform])
    return post.get("status") == "error" and is_restriction(post.get("error"), platform)


def _delivery_assets(manifest, journal, client, post_id, channel_id, compacted) -> list:
    if not compacted:
        if "video" in manifest or journal.state.get("buffer_assets"):
            kind = "video" if "video" in manifest else "image"
            assets = [{kind: {"id": asset}} for asset in journal.state["buffer_assets"]]
            if kind == "video" and manifest["platform"] == "instagram":
                assets[0][kind]["metadata"] = {"thumbnailOffset": manifest["thumbnailOffset"]}
            return assets
        return [{"image": {"url": url}} for url in manifest["images"]]

    # Older workers compacted failed drafts. Recover their exact attachments from Buffer.
    attachments = _post(client, post_id, channel_id, _POST_ASSETS).get("assets")
    kind = "video" if "video" in manifest else "image"
    if (not isinstance(attachments, list) or not attachments
            or (kind == "video" and len(attachments) != 1)):
        raise Rejected("delivery_failed")
    uploaded = journal.state.get("buffer_assets")
    assets = []
    for asset in attachments:
        if not isinstance(asset, dict) or asset.get("status") != "ready":
            raise Rejected("delivery_failed")
        asset_id = asset.get("id")
        if uploaded and isinstance(asset_id, str) and _ID.fullmatch(asset_id):
            attachment = {"id": asset_id}
        elif not uploaded and kind == "image" and media_direct_publish._https_url(asset.get("source")):
            attachment = {"url": asset["source"]}
        else:
            raise Rejected("delivery_failed")
        if kind == "video" and manifest["platform"] == "instagram":
            offset = (asset.get("video") or {}).get("thumbnailOffset")
            if type(offset) is int and offset >= 0:
                attachment["metadata"] = {"thumbnailOffset": offset}
        assets.append({kind: attachment})
    if uploaded:
        if [asset[kind]["id"] for asset in assets] != uploaded:
            raise Rejected("delivery_failed")
    else:
        linked = {**manifest, "images": [asset["image"]["url"] for asset in assets]}
        try:
            digest, _ = media_direct_publish._digest(linked)
        except PublishError:
            raise Rejected("delivery_failed") from None
        if digest != journal.state["digest"]:
            raise Rejected("delivery_failed")
    return assets


def _matching_assets(expected: list, attached: object):
    """True or False when the attachments can be compared, None when Buffer did not return them readably."""
    if not isinstance(attached, list) or not all(isinstance(asset, dict) for asset in attached):
        return None
    if len(expected) != len(attached):
        return False
    for asset, actual in zip(expected, attached):
        expected_asset = next(iter(asset.values()))
        key, field = ("id", "id") if "id" in expected_asset else ("url", "source")
        value = actual.get(field)
        if not isinstance(value, str) or not value:
            return None
        if expected_asset[key] != value:
            return False
    return True


def _find_sent(manifest, settings, client, channel_id, since, assets) -> dict | None:
    text = _lines(manifest.get("text", manifest.get("caption")))
    variables = {"input": {"organizationId": settings["organization_id"],
                           "filter": {"channelIds": [channel_id], "status": ["sent"]},
                           "sort": [{"field": "createdAt", "direction": "desc"}]}}
    cursors = set()
    # These are immediate sends. Search by sentAt within pages, allowing creation to
    # precede the attempt, and use Buffer's creation order to stop paging older history.
    cutoff = since - DELIVERY_CREATION_MARGIN
    # A sent post with our text whose attachments Buffer did not return readably may be ours:
    # it makes the answer unknown, never "not sent", so it can't lead to a second post.
    uncertain = False
    while True:
        found = _read(client, _SENT, variables).get("posts")
        edges = found.get("edges") if isinstance(found, dict) else None
        page = found.get("pageInfo") if isinstance(found, dict) else None
        if not isinstance(edges, list) or not isinstance(page, dict):
            raise CheckLater("buffer_check_failed", RATE_LIMIT_WAIT)
        older_history, newest_first, previous = False, True, None
        for edge in edges:
            node = edge.get("node") if isinstance(edge, dict) else None
            if not isinstance(node, dict):
                continue
            try:
                created = media_direct_publish.parse_timestamp(node.get("createdAt"))
            except ValueError:
                pass  # Only a valid provider timestamp can bound pagination.
            else:
                if created.tzinfo is not None:
                    # Stopping early is only safe while Buffer really returns the newest posts first.
                    newest_first = newest_first and (previous is None or created <= previous)
                    previous = created
                    if created < cutoff:
                        older_history = True
            if (node.get("channelId") != channel_id or node.get("status") != "sent"
                    or not isinstance(node.get("text"), str) or _lines(node["text"]) != text):
                continue
            matched = _matching_assets(assets, node.get("assets"))
            if matched is False:
                continue
            try:
                when = media_direct_publish.parse_timestamp(node.get("sentAt"))
                if when.tzinfo is None:
                    raise ValueError
            except ValueError:
                raise CheckLater("buffer_check_failed", RATE_LIMIT_WAIT) from None
            if when >= since and matched is None:
                uncertain = True
            elif when >= since:
                published = _receipt_details(manifest, node)
                if published is None:
                    raise CheckLater("buffer_check_failed", RATE_LIMIT_WAIT)
                return published
        cursor = page.get("endCursor")
        if page.get("hasNextPage") is not False and (
                page.get("hasNextPage") is not True or not isinstance(cursor, str) or not cursor or cursor in cursors):
            raise CheckLater("buffer_check_failed", RATE_LIMIT_WAIT)
        if page.get("hasNextPage") is False or (older_history and newest_first):
            if uncertain:
                raise CheckLater("buffer_check_failed", RATE_LIMIT_WAIT)
            return None
        cursors.add(cursor)
        variables["after"] = cursor


def _same_words(text: object) -> str:
    return " ".join(unicodedata.normalize("NFC", str(text or "")).split())


def _network_copies(manifest, settings, client, channel_id, since, own_ids) -> list[dict]:
    """The network's records of a post with this text, created after the attempt and within a day of it."""
    text = _same_words(manifest["text"] if manifest["platform"] == "x" else manifest["caption"])
    variables = {"input": {"organizationId": settings["organization_id"],
                           "filter": {"channelIds": [channel_id], "status": ["sent"]},
                           "sort": [{"field": "createdAt", "direction": "desc"}]}}
    found, cursors = {}, set()
    for _ in range(NETWORK_PAGES):
        page = _read(client, _NETWORK, variables).get("posts")
        edges = page.get("edges") if isinstance(page, dict) else None
        info = page.get("pageInfo") if isinstance(page, dict) else None
        if not isinstance(edges, list) or not isinstance(info, dict):
            raise CheckLater("buffer_check_failed", RATE_LIMIT_WAIT)
        older = False
        for edge in edges:
            node = edge.get("node") if isinstance(edge, dict) else None
            if not isinstance(node, dict):
                continue
            try:
                created = media_direct_publish.parse_timestamp(node.get("createdAt"))
                if created.tzinfo is None:
                    raise ValueError
            except ValueError:
                continue  # Without its creation time a record can't be placed after the attempt.
            if created < since:
                older = True
                continue
            if (created > since + NETWORK_WINDOW or node.get("channelId") != channel_id
                    or node.get("status") != "sent" or str(node.get("via") or "").lower() != "network"
                    or node.get("id") in own_ids or _same_words(node.get("text")) != text):
                continue
            published = _receipt_details(manifest, node)
            if published is not None:
                found[published["url"]] = published
        cursor = info.get("endCursor")
        if older or info.get("hasNextPage") is not True:
            return list(found.values())
        if not isinstance(cursor, str) or not cursor or cursor in cursors:
            raise CheckLater("buffer_check_failed", RATE_LIMIT_WAIT)
        cursors.add(cursor)
        variables["after"] = cursor
    raise CheckLater("buffer_check_failed", RATE_LIMIT_WAIT)


def find_network_copy(manifest: dict, journal_path: Path, settings: dict, client, record: Callable[[dict], dict], *,
                      since: datetime, dry_run: bool = False) -> dict | None:
    """After a restriction refusal, look whether the post went out after all. Never sends anything.

    Returns the receipt when exactly one record of the network has this text, None when there is
    none or more than one, and raises CheckLater when Buffer could not be read. With dry_run the
    journal and «Медиа» stay untouched and the receipt only carries the link.
    """
    try:
        with media_direct_publish._locked_journal(journal_path):
            journal = media_direct_publish._Journal(journal_path, None)
            if journal.state.get("receipt") is not None:
                return journal.state["receipt"]
            if journal.state.get("media_record") is None:
                previous = journal.state.get("previous_buffer_post") or {}
                own = [post_id for post_id in (journal.state.get("buffer_post"), previous.get("id"))
                       if isinstance(post_id, str) and _ID.fullmatch(post_id)]
                if journal.state.get("transport") != "buffer" or not own:
                    return None
                channel_id = settings["channels"][manifest["platform"]]
                # Buffer may also have turned its own post into a sent one.
                published = _receipt_details(manifest, _post(client, own[0], channel_id))
                if published is None:
                    copies = _network_copies(manifest, settings, client, channel_id, since, set(own))
                    published = copies[0] if len(copies) == 1 else None
                if published is None:
                    return None
                if dry_run:
                    return {"status": "published", "url": published["url"], "dry_run": True}
                journal.save(media_record={
                    **published, "platform": manifest["platform"], "title": manifest["title"],
                    "status": "published", "source_kind": "buffer",
                })
            elif dry_run:
                return {"status": "published", "url": journal.state["media_record"]["url"], "dry_run": True}
            return media_direct_publish.finish(manifest, journal, record)
    except Rejected:
        return None  # No journal: nothing of ours reached Buffer.
    except CheckLater:
        raise
    except PublishError as exc:
        raise CheckLater(str(exc), RATE_LIMIT_WAIT) from None


def _plain_words(text: object) -> str:
    # X rewrites links in its own records, so a link cannot tell two posts apart here.
    return _same_words(re.sub(r"https?://\S+", " ", str(text or "")))


def confirm_unsent(manifest: dict, journal_path: Path, settings: dict, client, *,
                   now: datetime, dry_run: bool = False) -> None:
    """Prove that a post with a lost Buffer reply was never created, then let it be sent once more.

    Never sends. Any post of the channel made since the attempt with this text, or with any file
    uploaded for it, stops this, and so does an answer that cannot be read completely. Only the
    closed request leaves the journal; its uploaded files stay. With dry_run nothing is written.
    """
    with media_direct_publish._locked_journal(journal_path):
        journal = media_direct_publish._Journal(journal_path, None)
        state = journal.state
        if state.get("transport") != "buffer" or state.get("retry_failed") or any(
                state.get(key) is not None for key in ("receipt", "media_record", "buffer_post", "previous_buffer_post")):
            raise Rejected("possibly_published")
        if state.get("pending") is None:
            return  # The request was never made, or an earlier run already closed it.
        if state["pending"] != "buffer_post":
            raise Rejected("possibly_published")
        attempted = media_direct_publish.parse_timestamp(state.get("pending_at"))
        if now - attempted < UNSENT_AFTER:
            raise CheckLater("attempt_too_recent", int(UNSENT_AFTER.total_seconds()))
        channel_id = settings["channels"][manifest["platform"]]
        text = _plain_words(manifest["text"] if manifest["platform"] == "x" else manifest["caption"])
        uploaded = set(state.get("buffer_assets") or [])
        variables = {"input": {
            "organizationId": settings["organization_id"],
            "filter": {"channelIds": [channel_id],
                       "createdAt": {"start": (attempted - DELIVERY_CLOCK_SKEW).isoformat()}},
            "sort": [{"field": "createdAt", "direction": "asc"}],
        }}
        unread, cursors = CheckLater("buffer_check_failed", RATE_LIMIT_WAIT), set()
        while True:
            page = _read(client, _ANY, variables).get("posts")
            edges = page.get("edges") if isinstance(page, dict) else None
            info = page.get("pageInfo") if isinstance(page, dict) else None
            if not isinstance(edges, list) or not isinstance(info, dict):
                raise unread
            for edge in edges:
                node = edge.get("node") if isinstance(edge, dict) else None
                assets = node.get("assets") if isinstance(node, dict) else None
                if (not isinstance(assets, list) or not all(isinstance(asset, dict) for asset in assets)
                        or not isinstance(node.get("text"), str) or node.get("channelId") != channel_id):
                    raise unread
                if _plain_words(node["text"]) == text or uploaded & {asset.get("id") for asset in assets}:
                    raise Rejected("possibly_published")
            if info.get("hasNextPage") is False:
                break
            cursor = info.get("endCursor")
            if info.get("hasNextPage") is not True or not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise unread
            cursors.add(cursor)
            variables["after"] = cursor
        if not dry_run:
            journal.save(pending=None, pending_at=None, unsent_attempt_at=state["pending_at"],
                         unsent_confirmed_at=now.isoformat())


def _recover_delivery(manifest, settings, journal, client, post, channel_id, compacted) -> dict | None:
    previous = journal.state.get("previous_buffer_post")
    error, platform = post.get("error"), manifest["platform"]
    if is_restriction(error, platform):
        raise ProviderRestricted()
    if not _retryable(error, platform):
        raise Rejected("delivery_failed")
    if compacted and _lines(post.get("text")) != _lines(manifest.get("text", manifest.get("caption"))):
        raise Rejected("delivery_failed")
    attempt = previous or {"id": post["id"], "at": journal.state.get("pending_at"),
                           "assets": _delivery_assets(manifest, journal, client, post["id"], channel_id, compacted)}
    try:
        since = media_direct_publish.parse_timestamp(attempt["at"]).replace(microsecond=0)
        if since.tzinfo is None:
            raise ValueError
    except ValueError:
        raise Rejected("delivery_failed") from None
    published = _find_sent(manifest, settings, client, channel_id, since - DELIVERY_CLOCK_SKEW, attempt["assets"])
    if published is None and previous is None:
        # If the queue transaction is interrupted, the original claim still cannot send again.
        journal.save(previous_buffer_post=attempt, buffer_post=None, pending=None, pending_at=None)
    return published


def publish(manifest: dict, journal_path: Path, settings: dict, client, record: Callable[[dict], dict], *,
            guard: Callable[[], None] = lambda: None, sleep: Callable[[float], None] = time.sleep,
            delivery_retry: str | None = None, compacted: bool = False, check_only: bool = False) -> dict:
    """Send once, then return a verified receipt; safe to call again for the same queue row."""
    # The slot may move after a NotSent, so it is not part of the post identity. Neither is the AI
    # label: it is only set before any send, and journals written without it stay valid.
    ai_generated = manifest.get("ai_generated") is True and manifest.get("platform") == "instagram"
    manifest = {key: value for key, value in manifest.items() if key not in ("publish_at", "ai_generated")}
    digest, files = (None, []) if compacted else media_direct_publish._digest(manifest, allow_video=True)
    if "posts" in manifest:
        raise Rejected("buffer_threads_unsupported")
    try:
        with media_direct_publish._locked_journal(journal_path):
            return _publish_locked(manifest, digest, files, journal_path, settings, client, record, guard, sleep,
                                   delivery_retry, compacted, check_only, ai_generated)
    except PublishError as exc:
        if str(exc) == "publication_in_progress":
            # Another run holds this post; its journal will answer the next check.
            raise CheckLater(str(exc)) from None
        raise


def _publish_locked(manifest, digest, files, journal_path, settings, client, record, guard, sleep,
                    delivery_retry, compacted, check_only, ai_generated=False) -> dict:
    journal = media_direct_publish._Journal(journal_path, digest)
    transport = journal.state.get("transport")
    if delivery_retry == "sweep" and transport != "buffer":
        raise Rejected("delivery_failed")
    if transport != "buffer" and set(journal.state) != {"digest"}:
        raise PublishError("publication_requires_reconciliation")
    expected_format = "video" if "video" in manifest else "images"
    recorded_format = journal.state.get("format")
    if recorded_format is None and transport == "buffer" and journal.state.get("buffer_assets"):
        # Workers before the retry feature didn't record the format. Their journal still holds the
        # uploaded assets of this row, so the queue row's own format is the one that was sent.
        recorded_format = expected_format
    if compacted and (transport != "buffer" or recorded_format != expected_format):
        raise Rejected("delivery_failed")
    if journal.state.get("receipt") is not None:
        return journal.state["receipt"]
    if journal.state.get("retry_failed"):
        raise Rejected("delivery_failed")
    if journal.state.get("media_record") is None:
        if transport is None:
            # From here on the direct Meta and X path refuses this post.
            journal.save(transport="buffer", format="video" if "video" in manifest else "images")
        previous = journal.state.get("previous_buffer_post")
        channel_id = settings["channels"][manifest["platform"]]
        published = None
        if journal.state.get("pending"):
            _find_created(manifest, settings, journal, client)
        elif journal.state.get("buffer_post") is None:
            replay_assets = None
            if previous:
                original = _post(client, previous["id"], channel_id)
                published = _receipt_details(manifest, original)
                if published is None:
                    if original.get("status") != "error":
                        raise CheckLater("buffer_check_failed", RATE_LIMIT_WAIT)
                    published = _recover_delivery(manifest, settings, journal, client, original, channel_id, compacted)
                if published is None and delivery_retry != "retry":
                    raise RetryDelivery("delivery_retry")
                if compacted:
                    replay_assets = previous["assets"]
            elif compacted or delivery_retry in ("sweep", "retry"):
                # Only a staged retry can send without an active post on these paths.
                raise Rejected("delivery_failed")
            if published is None:
                if check_only:
                    raise NotSent("paused_restriction")
                _create(manifest, files, settings, journal, client, guard, replay_assets=replay_assets,
                        retrying=previous is not None, ai_generated=ai_generated)
                sleep(FIRST_CHECK)
        if published is None:
            post = _post(client, journal.state["buffer_post"], channel_id)
            if post.get("status") == "error":
                if is_restriction(post.get("error"), manifest["platform"]):
                    raise ProviderRestricted()
                if previous or delivery_retry not in ("eligible", "sweep"):
                    raise Rejected("delivery_failed")
                published = _recover_delivery(manifest, settings, journal, client, post, channel_id, compacted)
                if published is None:
                    raise RetryDelivery("delivery_retry")
            else:
                published = _receipt_details(manifest, post)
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
