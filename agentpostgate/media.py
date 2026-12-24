"""Inspecting uploaded media: images with Pillow, videos with ffprobe, cover frames with ffmpeg."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .errors import ApiError

IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
VIDEO_TYPES = {"video/mp4": ".mp4", "video/quicktime": ".mov"}


@dataclass
class MediaInfo:
    content_type: str
    width: int
    height: int
    duration: float | None = None
    vcodec: str | None = None
    acodec: str | None = None

    @property
    def ratio(self) -> float:
        return self.width / self.height if self.height else 0.0


def probe_image(path: Path, filename: str) -> MediaInfo:
    from PIL import Image, UnidentifiedImageError  # noqa: PLC0415

    try:
        with Image.open(path) as im:
            fmt = (im.format or "").upper()
            width, height = im.size
            im.verify()
    except (UnidentifiedImageError, OSError) as exc:
        raise ApiError(422, f"{filename!r} is not a readable image.", code="invalid_media") from exc
    types = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
    if fmt not in types:
        raise ApiError(422, f"{filename!r}: image format {fmt or 'unknown'} is not supported (JPEG, PNG, WebP).",
                       code="invalid_media")
    return MediaInfo(types[fmt], width, height)


def _tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise ApiError(503, f"{name} is not installed on the gate: install ffmpeg to handle videos.",
                       code="ffmpeg_missing")
    return path


def probe_video(path: Path, filename: str) -> MediaInfo:
    try:
        out = subprocess.run(
            [_tool("ffprobe"), "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height:"
             "format=duration,format_name", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60, check=True).stdout
        info = json.loads(out)
    except (subprocess.SubprocessError, ValueError) as exc:
        raise ApiError(422, f"{filename!r} is not a readable video.", code="invalid_media") from exc
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not video:
        raise ApiError(422, f"{filename!r} has no video stream.", code="invalid_media")
    fmt = (info.get("format") or {}).get("format_name", "")
    ctype = "video/quicktime" if "mov" in fmt and not filename.lower().endswith(".mp4") else "video/mp4"
    return MediaInfo(ctype, int(video.get("width") or 0), int(video.get("height") or 0),
                     float((info.get("format") or {}).get("duration") or 0), video.get("codec_name"),
                     audio.get("codec_name") if audio else None)


def extract_cover(video: Path, out: Path) -> None:
    """First frame of the video as a JPEG (used when the agent sends no cover)."""
    try:
        subprocess.run([_tool("ffmpeg"), "-v", "error", "-y", "-ss", "0", "-i", str(video), "-frames:v", "1",
                        "-q:v", "2", "-c:v", "mjpeg", "-f", "image2", str(out)],
                       capture_output=True, timeout=60, check=True)
    except subprocess.SubprocessError as exc:
        raise ApiError(422, "Could not extract a cover frame from the video; send a cover image.",
                       code="invalid_media") from exc
