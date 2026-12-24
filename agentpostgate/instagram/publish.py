"""Publishing the way the app does: upload to rupload (photo, video), then configure the post.

Flows:
- photo:    rupload_igphoto              -> media/configure/
- carousel: rupload_igphoto ×N (sidecar) -> media/configure_sidecar/
- reel:     rupload_igvideo (clips) + cover with the same upload_id -> media/configure_to_clips/
            (Instagram answers 202 until transcoding is done: retried with short pauses)

Not yet tested live against this app version.
"""

from __future__ import annotations

import io
import json
import random
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path


from .client import Client, InstagramError

TRANSCODE_TRIES = 8
TRANSCODE_WAIT = (6.0, 10.0)


# ---------------------------------------------------------------------- #
# Local files
# ---------------------------------------------------------------------- #

@dataclass
class Image:
    jpeg: bytes
    width: int
    height: int


@dataclass
class Video:
    data: bytes
    width: int
    height: int
    duration: float
    vcodec: str
    acodec: str | None


def load_image(path: Path, quality: int = 95) -> Image:
    """Open a PNG or JPEG and return it as JPEG (Instagram wants JPEG)."""
    from PIL import Image as PILImage

    with PILImage.open(path) as im:
        im.load()
        if path.suffix.lower() in (".jpg", ".jpeg") and im.mode == "RGB":
            return Image(path.read_bytes(), im.width, im.height)
        rgb = im.convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, "JPEG", quality=quality, optimize=True)
        return Image(buf.getvalue(), rgb.width, rgb.height)


def probe_video(path: Path) -> Video:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,codec_name,width,height:format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    info = json.loads(out)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v:
        raise InstagramError(f"{path.name}: no video stream")
    return Video(path.read_bytes(), int(v["width"]), int(v["height"]), float(info["format"]["duration"]),
                 v.get("codec_name", ""), a.get("codec_name") if a else None)


# ---------------------------------------------------------------------- #
# Upload
# ---------------------------------------------------------------------- #

def _upload_id() -> str:
    return str(int(time.time() * 1000))


def _entity_name(upload_id: str) -> str:
    return f"{upload_id}_0_{random.randint(1_000_000_000, 9_999_999_999)}"


def _retry_context() -> str:
    return json.dumps({"num_step_auto_retry": 0, "num_reupload": 0, "num_step_manual_retry": 0},
                      separators=(",", ":"))


def rupload_photo(c: Client, img: Image, upload_id: str | None = None, *, sidecar: bool = False,
                  for_video: bool = False) -> str:
    upload_id = upload_id or _upload_id()
    name = _entity_name(upload_id)
    params = {
        "retry_context": _retry_context(),
        "media_type": "2" if for_video else "1",
        "xsharing_user_ids": "[]",
        "upload_id": upload_id,
        "image_compression": json.dumps({"lib_name": "moz", "lib_version": "3.1.m", "quality": "95"}),
    }
    if sidecar:
        params["is_sidecar"] = "1"
    headers = {
        "X-Instagram-Rupload-Params": json.dumps(params, separators=(",", ":")),
        "X_FB_PHOTO_WATERFALL_ID": str(uuid.uuid4()),
        "X-Entity-Type": "image/jpeg",
        "Offset": "0",
        "X-Entity-Name": name,
        "X-Entity-Length": str(len(img.jpeg)),
        "Content-Type": "application/octet-stream",
        "Accept-Encoding": "gzip",
    }
    data = c.post_raw(f"/rupload_igphoto/{name}", img.jpeg, headers, "caricamento foto")
    return str(data.get("upload_id") or upload_id)


def rupload_video(c: Client, video: Video, upload_id: str | None = None, *, clips: bool = True) -> str:
    upload_id = upload_id or _upload_id()
    name = _entity_name(upload_id)
    params = {
        "retry_context": _retry_context(),
        "media_type": "2",
        "xsharing_user_ids": "[]",
        "upload_id": upload_id,
        "upload_media_duration_ms": str(int(video.duration * 1000)),
        "upload_media_width": str(video.width),
        "upload_media_height": str(video.height),
    }
    if clips:
        params["is_clips_video"] = "1"
    headers = {
        "X-Instagram-Rupload-Params": json.dumps(params, separators=(",", ":")),
        "X_FB_VIDEO_WATERFALL_ID": str(uuid.uuid4()),
        "X-Entity-Type": "video/mp4",
        "Offset": "0",
        "X-Entity-Name": name,
        "X-Entity-Length": str(len(video.data)),
        "Content-Type": "application/octet-stream",
        "Accept-Encoding": "gzip, deflate",
    }
    data = c.post_raw(f"/rupload_igvideo/{name}", video.data, headers, "caricamento video")
    return str(data.get("upload_id") or upload_id)


# ---------------------------------------------------------------------- #
# Configure
# ---------------------------------------------------------------------- #

def _edits(w: int, h: int) -> dict:
    return {"crop_original_size": [float(w), float(h)], "crop_center": [0.0, -0.0], "crop_zoom": 1.0}


def _common(c: Client) -> dict:
    return {"timezone_offset": str(-time.timezone), "source_type": "4", "device": c.device.configure_block(),
            "creation_logger_session_id": str(uuid.uuid4()), **c.defaults()}


def publish_photo(c: Client, img: Image, caption: str, alt: str | None = None) -> dict:
    upload_id = rupload_photo(c, img)
    data = {**_common(c), "caption": caption, "upload_id": upload_id, "media_folder": "Camera",
            "scene_capture_type": "standard", "edits": _edits(img.width, img.height),
            "extra": {"source_width": img.width, "source_height": img.height}}
    if alt:
        data["custom_accessibility_caption"] = alt
    return c.post("/api/v1/media/configure/", data).get("media") or {}


def publish_carousel(c: Client, images: list[Image], caption: str, alts: list[str | None] | None = None) -> dict:
    if not 2 <= len(images) <= 20:
        raise InstagramError(f"a carousel needs 2 to 20 images, got {len(images)}")
    alts = alts or [None] * len(images)
    children = []
    for img, alt in zip(images, alts):
        child_id = rupload_photo(c, img, sidecar=True)
        child = {"upload_id": child_id, "edits": _edits(img.width, img.height),
                 "extra": {"source_width": img.width, "source_height": img.height},
                 "scene_capture_type": "", "timezone_offset": str(-time.timezone), "source_type": "4",
                 "device": c.device.configure_block()}
        if alt:
            child["custom_accessibility_caption"] = alt
        children.append(child)
    data = {**_common(c), "caption": caption, "client_sidecar_id": _upload_id(), "children_metadata": children}
    return c.post("/api/v1/media/configure_sidecar/", data).get("media") or {}


def publish_reel(c: Client, video: Video, cover: Image, caption: str, *, share_to_feed: bool = True,
                 alt: str | None = None, auto_captions: bool = False) -> dict:
    upload_id = rupload_video(c, video, clips=True)
    rupload_photo(c, cover, upload_id, for_video=True)
    duration_ms = int(video.duration * 1000)
    data = {
        **_common(c),
        "client_timestamp": str(int(time.time())),
        "caption": caption,
        "upload_id": upload_id,
        "clips_share_preview_to_feed": "1" if share_to_feed else "0",
        "clips_uses_original_audio": "1",
        "clips_creation_entry_point": "clips",
        "capture_type": "clips_v2",
        "camera_position": "back",
        "audio_muted": False,
        "disable_comments": "0",
        "filter_type": "0",
        "effect_ids": [],
        "is_shared_to_fb": "0",
        "length": round(video.duration, 3),
        "poster_frame_index": 0,
        "video_result": "",
        "additional_audio_info": {"has_voiceover_attribution": "0"},
        "clips_audio_metadata": {"original": {"volume_level": 1.0}},
        "clips_segments_metadata": {"num_segments": 1, "clips_segments": [{
            "index": 0, "face_effect_id": None, "speed": 100, "source": "library", "duration_ms": duration_ms,
            "audio_type": "original", "from_draft": "0", "camera_position": -1, "media_folder": None,
            "media_type": "video", "original_media_type": "video"}]},
        "extra": {"source_width": video.width, "source_height": video.height},
    }
    if alt:  # the app sends it top level for reels too (configure_to_clips, app 460)
        data["custom_accessibility_caption"] = alt
    # Auto-generated captions, as the app does: the flag only when on, translations always as "1"/"0".
    if auto_captions:
        data["video_subtitles_enabled"] = "1"
    data["video_subtitles_translations_enabled"] = "1" if auto_captions else "0"
    for attempt in range(TRANSCODE_TRIES):
        c.wait(random.uniform(*TRANSCODE_WAIT))
        status, result = c.post_status("/api/v1/media/configure_to_clips/?video=1", data)
        if status == 200:
            return result.get("media") or {}
    raise InstagramError("Instagram did not finish processing the video: the upload is done but the reel is not "
                         "published. Check the profile in the app before retrying.")
