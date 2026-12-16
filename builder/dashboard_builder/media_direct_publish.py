"""Publish approved Instagram carousels and X posts, with durable receipts."""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Optional
from urllib.parse import urlsplit

from . import media_video


Request = Callable[[str, str, Optional[dict]], dict]
Record = Callable[[dict], dict]
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_JOURNAL_BYTES = 256 * 1024
X_POST_TEXT_LIMIT = 25_000
X_POST_IMAGE_LIMIT = 4
X_POST_IMAGE_BYTES = 1024 * 1024
CAROUSEL_FILE_LIMIT = 10
CAROUSEL_FILE_BYTES = 2 * 1024 * 1024
IMAGE_SIGNATURES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")


class PublishError(ValueError):
    """A redacted failure safe to display in the owner console."""


class NotSent(PublishError):
    """Nothing reached the social network, so the post can take a later slot."""


class AwaitingDelivery(PublishError):
    """The provider accepted the post; only its public link is missing."""


class CheckLater(AwaitingDelivery):
    """The check itself could not run; repeat it after `seconds`."""

    def __init__(self, reason: str, seconds: int = 60):
        super().__init__(reason)
        self.seconds = seconds


class Rejected(PublishError):
    """The provider refused this post, and sending it again cannot help."""


def parse_timestamp(value: object) -> datetime:
    """Parse provider or scheduling timestamps on the Mac mini's system Python."""
    if not isinstance(value, str):
        raise ValueError("invalid_timestamp")
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    else:
        value = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", value)
    return datetime.fromisoformat(value)


def _read_image(raw_path: object) -> bytes:
    if not isinstance(raw_path, str) or not Path(raw_path).is_absolute():
        raise PublishError("invalid_image_path")
    try:
        fd = os.open(raw_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_IMAGE_BYTES:
                raise PublishError("invalid_image_file")
            data = source.read(MAX_IMAGE_BYTES + 1)
    except OSError:
        raise PublishError("image_unavailable") from None
    if len(data) > MAX_IMAGE_BYTES or not data.startswith(IMAGE_SIGNATURES):
        raise PublishError("unsupported_image")
    return data


def validate_x_text(text: object) -> None:
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= X_POST_TEXT_LIMIT:
        raise PublishError("invalid_x_post_text")


def validate_x_post(text: object, images: object) -> list[bytes]:
    validate_x_text(text)
    if not isinstance(images, list) or not 1 <= len(images) <= X_POST_IMAGE_LIMIT:
        raise PublishError("invalid_x_post_images")
    return _decode_images(images, X_POST_IMAGE_BYTES, "invalid_x_post_images")


def _decode_images(images: list, max_bytes: int, reason: str) -> list[bytes]:
    max_encoded_bytes = 4 * ((max_bytes + 2) // 3)
    files = []
    for image in images:
        if not isinstance(image, str) or len(image) > max_encoded_bytes:
            raise PublishError(reason)
        try:
            data = base64.b64decode(image, validate=True)
        except ValueError:
            raise PublishError(reason) from None
        if (len(data) > max_bytes or not data.startswith(IMAGE_SIGNATURES)
                or base64.b64encode(data).decode("ascii") != image):
            raise PublishError(reason)
        files.append(data)
    return files


def validate_carousel(images: object) -> list[bytes]:
    """Accept public HTTPS slides (Meta) or uploaded files (Buffer), never a mix of the two."""
    if not isinstance(images, list) or not 2 <= len(images) <= 20:
        raise PublishError("invalid_carousel_images")
    if all(map(_https_url, images)):
        return []
    if len(images) > CAROUSEL_FILE_LIMIT:
        raise PublishError("invalid_carousel_images")
    return _decode_images(images, CAROUSEL_FILE_BYTES, "invalid_carousel_images")


def _https_url(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 4096 or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return False
    try:
        url = urlsplit(value)
        host = url.hostname
        if (
            url.scheme != "https" or not host or url.username is not None
            or url.password is not None or url.port not in (443, None) or url.fragment
            or not url.path.strip("/") or "." not in host or host.endswith((".localhost", ".local"))
        ):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return True
    except ValueError:
        return False


def _digest(manifest: dict, *, allow_video: bool = False) -> tuple[str, list[bytes]]:
    if not isinstance(manifest, dict):
        raise PublishError("invalid_manifest")
    job = manifest.get("id")
    if not isinstance(job, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", job):
        raise PublishError("invalid_manifest_id")
    platform = manifest.get("platform")
    if platform not in ("instagram", "x"):
        raise PublishError("unsupported_platform")
    account = manifest.get("account")
    pattern = r"[A-Za-z0-9_.]{1,30}" if platform == "instagram" else r"[A-Za-z0-9_]{1,15}"
    if not isinstance(account, str) or not re.fullmatch(pattern, account):
        raise PublishError("invalid_account")
    title = manifest.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 300:
        raise PublishError("invalid_title")
    files = []
    if "video" in manifest:
        if not allow_video or "images" in manifest or "posts" in manifest:
            raise PublishError("video_requires_buffer" if not allow_video else "invalid_video_draft")
        if platform == "x":
            validate_x_text(manifest.get("text"))
        elif not isinstance(manifest.get("caption"), str):
            raise PublishError("invalid_caption")
        try:
            files = [media_video.file_bytes(manifest["video"], manifest.get("thumbnailOffset"))]
        except media_video.VideoError as error:
            raise PublishError(str(error)) from None
    elif platform == "instagram":
        caption, images = manifest.get("caption"), manifest.get("images")
        if not isinstance(caption, str):
            raise PublishError("invalid_caption")
        files = validate_carousel(images)
    elif "posts" in manifest:
        posts = manifest.get("posts")
        if not isinstance(posts, list) or not posts:
            raise PublishError("invalid_thread")
        for post in posts:
            text = post.get("text") if isinstance(post, dict) else None
            if not isinstance(text, str) or not text.strip():
                raise PublishError("invalid_thread_post")
            files.append(_read_image(post.get("image")))
    else:
        files = validate_x_post(manifest.get("text"), manifest.get("images"))
    try:
        encoded = json.dumps(manifest, sort_keys=True, allow_nan=False).encode()
    except (TypeError, ValueError):
        raise PublishError("invalid_manifest") from None
    digest = hashlib.sha256(encoded)
    for data in files:
        digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest(), files


def _private_file(fd: int) -> bool:
    info = os.fstat(fd)
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and (info.st_mode & 0o077) == 0


@contextmanager
def _locked_journal(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PublishError("journal_directory_not_private")
    lock = path.with_name(path.name + ".lock")
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not _private_file(fd):
            raise PublishError("journal_lock_not_private")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PublishError("publication_in_progress") from None
        yield
    finally:
        os.close(fd)


class _Journal:
    def __init__(self, path: Path, digest: str | None):
        self.path = path
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            if digest is None:
                raise Rejected("delivery_failed") from None
            self.state = {"digest": digest}
            return
        with os.fdopen(fd, "rb") as source:
            if not _private_file(source.fileno()):
                raise PublishError("journal_not_private")
            data = source.read(MAX_JOURNAL_BYTES + 1)
        try:
            if len(data) > MAX_JOURNAL_BYTES:
                raise ValueError
            saved = json.loads(data)
        except ValueError:
            raise PublishError("invalid_journal") from None
        if not isinstance(saved, dict) or not isinstance(saved.get("digest"), str):
            raise PublishError("invalid_journal")
        if digest is not None and saved["digest"] != digest:
            raise PublishError("manifest_changed")
        self.state = saved

    def save(self, **fields: object) -> None:
        self.state.update(fields)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".publish-", delete=False) as target:
            temp = Path(target.name)
            try:
                target.write(json.dumps(self.state, ensure_ascii=False).encode())
                target.flush()
                os.fsync(target.fileno())
                os.replace(temp, self.path)
                directory_fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                temp.unlink(missing_ok=True)


def _request(request: Request, method: str, path: str, body: dict | None = None) -> dict:
    try:
        data = request(method, path, body)
    except Exception as exc:
        if isinstance(exc, PublishError) and re.fullmatch(r"provider_http_[45]\d{2}", str(exc)):
            raise PublishError(str(exc)) from None
        raise PublishError("provider_request_failed") from None
    if not isinstance(data, dict):
        raise PublishError("invalid_provider_response")
    return data


def _id(data: object, field: str = "id") -> str:
    value = data.get(field) if isinstance(data, dict) else None
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", value):
        raise PublishError("invalid_provider_id")
    return value


def _account_id(manifest: dict, journal: _Journal, request: Request) -> str:
    if manifest["platform"] == "instagram":
        info = _request(request, "GET", "/me?fields=user_id,username")
        if "data" in info:
            accounts = info["data"]
            if not isinstance(accounts, list) or len(accounts) != 1:
                raise PublishError("invalid_provider_account_response")
            info = accounts[0]
        key = "user_id"
    else:
        info = _request(request, "GET", "/2/users/me").get("data")
        key = "id"
    username = info.get("username") if isinstance(info, dict) else None
    if not isinstance(username, str) or username.casefold() != manifest["account"].casefold():
        raise PublishError("unexpected_provider_account")
    account_id = _id(info, key)
    saved = journal.state.get("account_id")
    if saved is not None and saved != account_id:
        raise PublishError("provider_account_changed")
    if saved is None:
        journal.save(account_id=account_id)
    return account_id


def _public_post(request: Request, path: str, body: dict, *, x_post: bool = False) -> str:
    try:
        data = _request(request, "POST", path, body)
        return _id(data.get("data") if x_post else data)
    except PublishError:
        # A lost or malformed receipt does not prove that the provider did not publish.
        raise PublishError("publication_requires_reconciliation") from None


def _instagram_payload(manifest: dict, account_id: str, journal: _Journal, request: Request) -> dict:
    post_id = journal.state.get("instagram_post")
    if post_id is None:
        media_endpoint = f"/{account_id}/media"
        children = journal.state.get("children", [])
        for image in manifest["images"][len(children):]:
            child = _id(_request(request, "POST", media_endpoint, {
                "image_url": image,
                "is_carousel_item": True,
            }))
            children = [*children, child]
            journal.save(children=children)
        carousel = journal.state.get("carousel")
        if carousel is None:
            carousel = _id(_request(request, "POST", media_endpoint, {
                "media_type": "CAROUSEL",
                "children": ",".join(children),
                "caption": manifest["caption"],
            }))
            journal.save(carousel=carousel)
        status = _request(request, "GET", f"/{carousel}?fields=status_code").get("status_code")
        if status == "IN_PROGRESS":
            raise PublishError("instagram_carousel_not_ready")
        if status != "FINISHED":
            raise PublishError("instagram_carousel_unavailable")
        journal.save(pending="instagram_publish")
        post_id = _public_post(request, f"/{account_id}/media_publish", {"creation_id": carousel})
        journal.save(pending=None, instagram_post=post_id)
    details = _request(request, "GET", f"/{post_id}?fields=permalink,timestamp")
    url = details.get("permalink")
    if not _https_url(url):
        raise PublishError("invalid_instagram_permalink")
    parts = urlsplit(url)
    if parts.hostname not in ("www.instagram.com", "instagram.com") or not re.fullmatch(
        r"/p/[A-Za-z0-9_-]+/?", parts.path
    ):
        raise PublishError("invalid_instagram_permalink")
    timestamp = details.get("timestamp")
    try:
        when = parse_timestamp(timestamp)
        if when.tzinfo is None:
            raise ValueError
    except (TypeError, ValueError):
        raise PublishError("invalid_instagram_timestamp") from None
    return {
        "external_id": post_id, "url": f"https://www.instagram.com{parts.path.rstrip('/')}/",
        "published_at": when.isoformat(), "format": "карусель", "excerpt": manifest["caption"],
    }


def _upload_x_image(data: bytes, request: Request) -> str:
    uploaded = _request(request, "POST", "/2/media/upload", {
        "media": base64.b64encode(data).decode("ascii"),
        "media_category": "tweet_image",
    })
    return _id(uploaded.get("data"))


def _x_post_payload(manifest: dict, files: list[bytes], journal: _Journal, request: Request) -> dict:
    post_id = journal.state.get("x_post")
    if post_id is None:
        media_ids = [_upload_x_image(data, request) for data in files]
        body = {"text": manifest["text"], "media": {"media_ids": media_ids}}
        journal.save(pending="x_post")
        post_id = _public_post(request, "/2/tweets", body, x_post=True)
        journal.save(pending=None, x_post=post_id, x_published_at=datetime.now(timezone.utc).isoformat())
    return {
        "external_id": post_id, "url": f"https://x.com/{manifest['account']}/status/{post_id}",
        "published_at": journal.state["x_published_at"], "format": "пост", "excerpt": manifest["text"],
    }


def _x_thread_payload(manifest: dict, files: list[bytes], journal: _Journal, request: Request) -> dict:
    ids = journal.state.get("x_posts", [])
    for post, data in zip(manifest["posts"][len(ids):], files[len(ids):]):
        body = {"text": post["text"], "media": {"media_ids": [_upload_x_image(data, request)]}}
        if ids:
            body["reply"] = {"in_reply_to_tweet_id": ids[-1]}
        journal.save(pending=f"x_post_{len(ids) + 1}")
        post_id = _public_post(request, "/2/tweets", body, x_post=True)
        first_at = journal.state.get("x_published_at") or datetime.now(timezone.utc).isoformat()
        ids = [*ids, post_id]
        journal.save(pending=None, x_posts=ids, x_published_at=first_at)
    prefix = f"https://x.com/{manifest['account']}/status/"
    return {
        "external_id": ids[0], "url": prefix + ids[0], "links": [prefix + row for row in ids[1:]],
        "published_at": journal.state["x_published_at"], "format": "тред",
        "excerpt": "\n\n".join(post["text"] for post in manifest["posts"]),
    }


def publish(manifest: dict, journal_path: Path, request: Request, record: Record) -> dict:
    """Return a verified receipt, resuming only steps that cannot duplicate a post."""
    digest, files = _digest(manifest)
    if manifest["platform"] == "instagram" and files:
        # Meta downloads slides from public links; uploaded files wait in the queue for Buffer.
        raise NotSent("invalid_carousel_images")
    with _locked_journal(journal_path):
        journal = _Journal(journal_path, digest)
        if journal.state.get("pending") or journal.state.get("transport") is not None:
            raise PublishError("publication_requires_reconciliation")
        if journal.state.get("receipt") is not None:
            return journal.state["receipt"]
        row = journal.state.get("media_record")
        if row is None:
            platform = manifest["platform"]
            account_id = _account_id(manifest, journal, request)
            if platform == "instagram":
                published = _instagram_payload(manifest, account_id, journal, request)
            elif "posts" in manifest:
                published = _x_thread_payload(manifest, files, journal, request)
            else:
                published = _x_post_payload(manifest, files, journal, request)
            row = {
                **published, "platform": platform, "title": manifest["title"],
                "status": "published", "source_kind": "direct-publisher",
            }
            if "posts" not in manifest:
                journal.save(media_record=row, format="images")
            else:
                journal.save(media_record=row)
        return finish(manifest, journal, record)


def finish(manifest: dict, journal: _Journal, record: Record) -> dict:
    """Write the published post to «Медиа» and keep the receipt in its journal."""
    row = journal.state["media_record"]
    try:
        result = record(row)
    except Exception:
        raise PublishError("media_record_unavailable") from None
    record_id = result.get("id") if isinstance(result, dict) else None
    if type(record_id) is not int or record_id <= 0:
        raise PublishError("invalid_media_receipt")
    receipt = {
        "id": manifest["id"], "platform": row["platform"], "status": "published",
        "external_id": row["external_id"], "url": row["url"], "publication_id": record_id,
    }
    journal.save(receipt=receipt)
    return receipt
