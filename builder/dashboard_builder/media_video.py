"""Validate the MP4 and preview JPEG of an owner-approved video draft."""

import base64
from fractions import Fraction
import json
import shutil
import subprocess
import tempfile


MAX_BYTES = 16 * 1024 * 1024
MAX_COVER_BYTES = 512 * 1024
FIELDS = {"video", "cover", "thumbnailOffset"}
MP4_BRANDS = {b"isom", b"avc1", b"M4V ", b"dash", b"MSNV", b"mp41", b"mp42",
              *(f"iso{version}".encode() for version in range(2, 10))}


class VideoError(ValueError):
    """A fixed reason code safe to return to the owner."""


def encoded_size(size: int) -> int:
    return 4 * ((size + 2) // 3)


def _decode(value: object, limit: int, invalid: str, oversized: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise VideoError(invalid)
    if len(value) > encoded_size(limit):
        raise VideoError(oversized)
    try:
        data = base64.b64decode(value, validate=True)
    except ValueError:
        raise VideoError(invalid) from None
    if len(data) > limit:
        raise VideoError(oversized)
    if base64.b64encode(data).decode("ascii") != value:
        raise VideoError(invalid)
    return data


def file_bytes(video: object, offset: object) -> bytes:
    if type(offset) is not int or not 0 <= offset < 60_000:
        raise VideoError("invalid_thumbnail_offset")
    data = _decode(video, MAX_BYTES, "invalid_video", "video_too_large")
    # ffprobe reports a common demuxer name for MOV, MP4 and several other formats.
    # The file type box must identify an MP4 brand as well.
    end = int.from_bytes(data[:4], "big")
    if data[4:8] != b"ftyp" or not 16 <= end <= len(data) or end % 4:
        raise VideoError("invalid_video_container")
    major = data[8:12]
    compatible = (data[i:i + 4] for i in range(16, end, 4))
    if major == b"qt  " or (major not in MP4_BRANDS and MP4_BRANDS.isdisjoint(compatible)):
        raise VideoError("invalid_video_container")
    return data


def _probe(data: bytes) -> dict:
    executable = shutil.which("ffprobe") or shutil.which("/opt/homebrew/bin/ffprobe")
    if executable is None:
        raise VideoError("video_probe_unavailable")
    try:
        # A regular file lets ffprobe seek even when the MP4 index is at the end.
        with tempfile.NamedTemporaryFile(suffix=".mp4") as clip:
            clip.write(data)
            clip.flush()
            result = subprocess.run(
                [executable, "-v", "error", "-f", "mov", "-enable_drefs", "0", "-protocol_whitelist", "file",
                 "-show_entries", "format=format_name,duration:stream=codec_type,codec_name,duration,width,height,"
                 "avg_frame_rate,display_aspect_ratio:stream_disposition=attached_pic:stream_side_data=rotation",
                 "-of", "json", clip.name],
                capture_output=True, timeout=15, check=True,
            )
        return json.loads(result.stdout)
    except OSError:
        raise VideoError("video_probe_unavailable") from None
    except (subprocess.SubprocessError, ValueError):
        raise VideoError("invalid_video") from None


def validate(video: object, cover: object, offset: object, platform: str) -> bytes:
    data = file_bytes(video, offset)
    preview = _decode(cover, MAX_COVER_BYTES, "invalid_video_cover", "video_cover_too_large")
    if not preview.startswith(b"\xff\xd8\xff") or not preview.endswith(b"\xff\xd9"):
        raise VideoError("invalid_video_cover")

    info = _probe(data)
    try:
        streams = [stream for stream in info["streams"] if stream["codec_type"] == "video"
                   and not stream.get("disposition", {}).get("attached_pic")]
        container = info["format"]
        if "mp4" not in container["format_name"].split(","):
            raise VideoError("invalid_video_container")
        if len(streams) != 1 or streams[0]["codec_name"] != "h264":
            raise VideoError("invalid_video_codec")
        stream = streams[0]
        duration = Fraction(container["duration"])
        video_duration = Fraction(stream.get("duration", container["duration"]))
        fps = Fraction(stream["avg_frame_rate"])
        width, height = stream["width"], stream["height"]
        if not (width > 0 and height > 0):
            raise ValueError
        if platform == "instagram":
            aspect = stream.get("display_aspect_ratio", "N/A")
            ratio = Fraction(width, height) if aspect == "N/A" else Fraction(aspect.replace(":", "/"))
            rotation = next((entry["rotation"] for entry in stream.get("side_data_list", [])
                             if "rotation" in entry), 0)
            if rotation % 180 == 90:
                ratio, width = 1 / ratio, height
            if rotation % 90 or ratio != Fraction(9, 16) or width > 1920:
                raise VideoError("invalid_video_aspect")
    except VideoError:
        raise
    except (KeyError, TypeError, ValueError, ZeroDivisionError, AttributeError):
        raise VideoError("invalid_video") from None
    if not (3 <= video_duration <= 60 and 3 <= duration <= 60):
        raise VideoError("invalid_video_duration")
    if not 23 <= fps <= 60:
        raise VideoError("invalid_video_fps")
    if offset >= min(duration, video_duration) * 1000:
        raise VideoError("invalid_thumbnail_offset")
    return preview
