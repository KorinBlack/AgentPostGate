"""Posts: submission by the agent, review by operators, publication by the worker."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import IO, Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .context import AppContext
from .errors import ApiError
from .instagram import compact, publish
from .media import IMAGE_TYPES, VIDEO_TYPES, MediaInfo, extract_cover, probe_image, probe_video
from .models import PostAsset, PostEvent, PostRequest, PostStatus, Profile
from .schemas import PostSubmit
from .services import POST_DAILY_CAP, agent_actor, bump_usage, transition, usage_today
from .utils import iso, new_id, parse_iso, utcnow

log = logging.getLogger("agentpostgate")

CAPTION_MAX = 2200
HASHTAG_MAX = 30
MENTION_MAX = 20
CAROUSEL_MIN, CAROUSEL_MAX = 2, 20
REEL_MIN_S, REEL_MAX_S = 3.0, 180.0
RATIO_MIN, RATIO_MAX = 0.79, 1.92
_HASHTAG_RE = re.compile(r"(?<![\w&])#\w+", re.UNICODE)
_MENTION_RE = re.compile(r"(?<![\w.])@[\w.]+", re.UNICODE)


@dataclass
class Upload:
    filename: str
    content_type: str | None
    stream: IO[bytes]


def _event(post_id: str, type_: str, actor: str, message: str | None = None) -> PostEvent:
    return PostEvent(post_id=post_id, type=type_, actor=actor, message=message)


def asset_path(ctx: AppContext, post_id: str, asset: PostAsset) -> Path:
    return ctx.config.media_dir / post_id / asset.id


def check_caption(caption: str, disclosure: str) -> str:
    caption = (caption or "").replace("\r\n", "\n").strip()
    if len(caption) > CAPTION_MAX:
        raise ApiError(422, f"The caption has {len(caption)} characters; Instagram allows {CAPTION_MAX}.",
                       code="caption_too_long", field="caption")
    tags = len(_HASHTAG_RE.findall(caption))
    if tags > HASHTAG_MAX:
        raise ApiError(422, f"{tags} hashtags; Instagram allows {HASHTAG_MAX}.", code="too_many_hashtags",
                       field="caption")
    mentions = len(_MENTION_RE.findall(caption))
    if mentions > MENTION_MAX:
        raise ApiError(422, f"{mentions} mentions; Instagram allows {MENTION_MAX}.", code="too_many_mentions",
                       field="caption")
    if disclosure and disclosure.lower() not in caption.lower():
        raise ApiError(422, f"The caption must contain the disclosure «{disclosure}».", code="missing_disclosure",
                       field="caption")
    return caption


def _sanitize_filename(name: str) -> str:
    name = re.split(r"[\\/]", name or "")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip().strip(".")
    return name[:200] or "file"


def _store(folder: Path, upload: Upload, limit_bytes: int) -> tuple[str, Path, int, str]:
    asset_id = new_id()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / asset_id
    digest = hashlib.sha256()
    size = 0
    with open(path, "wb") as out:
        while chunk := upload.stream.read(1 << 20):
            size += len(chunk)
            if size > limit_bytes:
                raise ApiError(413, f"{upload.filename!r} is larger than {limit_bytes // 1048576} MB.",
                               code="media_too_large")
            digest.update(chunk)
            out.write(chunk)
    if not size:
        raise ApiError(422, f"{upload.filename!r} is empty.", code="invalid_media")
    return asset_id, path, size, digest.hexdigest()


def _asset(asset_id: str, role: str, position: int, filename: str, info: MediaInfo, size: int, sha: str,
           generated: bool = False) -> PostAsset:
    return PostAsset(id=asset_id, role=role, position=position, filename=filename, content_type=info.content_type,
                     size=size, sha256=sha, width=info.width, height=info.height, duration=info.duration,
                     generated=generated)


def create_post(ctx: AppContext, db: Session, profile: Profile, api_key_id: int | None, data: PostSubmit,
                media: list[Upload], cover: Upload | None, *, agent=None) -> tuple[PostRequest, bool]:
    """Validate and store a post. Returns ``(post, created)``."""
    actor = agent_actor(agent, profile)
    if data.idempotency_key:
        existing = db.scalar(select(PostRequest).where(PostRequest.profile_id == profile.id,
                                                       PostRequest.idempotency_key == data.idempotency_key))
        if existing:
            return existing, False
    caption = check_caption(data.caption, profile.required_disclosure)
    suggested = None
    if data.suggested_at:
        try:
            suggested = parse_iso(data.suggested_at)
        except ValueError:
            raise ApiError(422, "suggested_at must be ISO 8601.", code="invalid_field", field="suggested_at")
    supersedes = None
    if data.supersedes:
        supersedes = db.get(PostRequest, data.supersedes)
        if supersedes is None or supersedes.profile_id != profile.id:
            raise ApiError(404, "The post in 'supersedes' does not exist.", code="not_found", field="supersedes")

    kind = data.kind
    if kind == "reel" and len(media) != 1:
        raise ApiError(422, "A reel is exactly one video file.", code="invalid_media", field="media")
    if kind == "photo" and len(media) != 1:
        raise ApiError(422, "A photo post is exactly one image.", code="invalid_media", field="media")
    if kind == "carousel" and not CAROUSEL_MIN <= len(media) <= CAROUSEL_MAX:
        raise ApiError(422, f"A carousel needs {CAROUSEL_MIN} to {CAROUSEL_MAX} images, got {len(media)}.",
                       code="invalid_media", field="media")
    if cover is not None and kind != "reel":
        raise ApiError(422, "Only reels take a separate cover.", code="invalid_field", field="cover")
    if data.alt_texts and len(data.alt_texts) != len(media):
        raise ApiError(422, "Give one alt text per media file (one for a reel's video).", code="invalid_field",
                       field="alt_texts")

    post_id = new_id()
    folder = ctx.config.media_dir / post_id
    limit = ctx.config.max_body_mb * 1024 * 1024
    warnings: list[str] = []
    assets: list[PostAsset] = []
    try:
        for position, upload in enumerate(media):
            name = _sanitize_filename(upload.filename)
            asset_id, path, size, sha = _store(folder, upload, limit)
            if kind == "reel":
                info = probe_video(path, name)
                if info.vcodec not in ("h264", "hevc"):
                    raise ApiError(422, f"Video codec {info.vcodec}: use H.264 (or HEVC).", code="invalid_media")
                if info.acodec not in (None, "aac"):
                    raise ApiError(422, f"Audio codec {info.acodec}: use AAC.", code="invalid_media")
                if not REEL_MIN_S <= (info.duration or 0) <= REEL_MAX_S:
                    raise ApiError(422, f"Reel duration {info.duration:.1f} s: allowed {REEL_MIN_S:.0f}–"
                                        f"{REEL_MAX_S:.0f} s.", code="invalid_media")
                if abs(info.ratio - 9 / 16) > 0.02:
                    warnings.append(f"The video is {info.width}×{info.height}, not 9:16: Instagram will crop it.")
                if info.width < 720:
                    warnings.append(f"The video is only {info.width} px wide; 1080 is recommended.")
            else:
                info = probe_image(path, name)
            assets.append(_asset(asset_id, "media", position, name, info, size, sha))
        if kind == "carousel":
            ratios = {round(a.width / a.height, 2) for a in assets}
            if len(ratios) > 1:
                raise ApiError(422, f"Carousel images have different aspect ratios {sorted(ratios)}: Instagram "
                                    "crops them all like the first one.", code="invalid_media")
        if kind in ("carousel", "photo"):
            ratio = assets[0].width / assets[0].height
            if not RATIO_MIN <= ratio <= RATIO_MAX:
                warnings.append(f"Aspect ratio {ratio:.2f}: Instagram accepts 4:5 (0.80) to 1.91:1.")
        if kind == "reel":
            video = assets[0]
            if cover is not None:
                name = _sanitize_filename(cover.filename)
                asset_id, path, size, sha = _store(folder, cover, limit)
                info = probe_image(path, name)
                if abs(info.ratio - video.width / video.height) > 0.02:
                    warnings.append("The cover does not have the video's aspect ratio.")
                assets.append(_asset(asset_id, "cover", 0, name, info, size, sha))
            else:
                asset_id = new_id()
                path = folder / asset_id
                extract_cover(folder / video.id, path)
                info = probe_image(path, "cover.jpg")
                data_bytes = path.read_bytes()
                assets.append(_asset(asset_id, "cover", 0, "cover.jpg", info, len(data_bytes),
                                     hashlib.sha256(data_bytes).hexdigest(), generated=True))
                warnings.append("No cover was sent: the first frame of the video is used.")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise

    if supersedes is not None and supersedes.caption != supersedes.caption_original and caption != supersedes.caption:
        warnings.append(f"The previous version had caption edits by {supersedes.decided_by or 'an operator'} "
                        "that this revision does not keep: compare with the previous version.")
    now = utcnow()
    post = PostRequest(
        id=post_id, profile_id=profile.id, profile_name=profile.name, api_key_id=api_key_id,
        agent_id=getattr(agent, "id", None), agent_name=getattr(agent, "name", None),
        status=PostStatus.PENDING, kind=kind, caption=caption, caption_original=caption,
        alt_texts=list(data.alt_texts or []), share_to_feed=data.share_to_feed, warnings=warnings,
        auto_captions=data.auto_captions if kind == "reel" else None,
        agent_comment=data.comment.strip(), request_metadata=data.metadata, slot=data.slot,
        idempotency_key=data.idempotency_key, supersedes_id=supersedes.id if supersedes else None,
        suggested_at=suggested, created_at=now, updated_at=now,
    )
    post.assets = assets
    post.events.append(_event(post_id, "created", actor,
                              f"{kind} with {len(media)} file(s)" + (f", revising {supersedes.id}" if supersedes else "")))
    db.add(post)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        shutil.rmtree(folder, ignore_errors=True)
        existing = db.scalar(select(PostRequest).where(PostRequest.profile_id == profile.id,
                                                       PostRequest.idempotency_key == data.idempotency_key))
        if existing:
            return existing, False
        raise
    superseded = None
    if supersedes is not None:
        supersedes.superseded_by_id = post.id
        if supersedes.status == PostStatus.PUBLISHED:
            from .post_changes import answer_with_post  # noqa: PLC0415 - import cycle

            answer_with_post(db, supersedes, post.id)
            db.add(_event(supersedes.id, "replacement_submitted", actor,
                          f"Replacement post {post.id} submitted."))
        if supersedes.status in (PostStatus.PENDING, PostStatus.CHANGES_REQUESTED):
            supersedes.status = PostStatus.CANCELLED
            supersedes.updated_at = now
            db.add(_event(supersedes.id, "cancelled", actor, f"Superseded by post {post.id}."))
            superseded = supersedes
    db.commit()
    ctx.notifications.emit(db, "post.created", post)
    if superseded is not None:
        ctx.notifications.emit(db, "post.cancelled", superseded)
    return post, True


# =========================================================================== operator decisions

def _parse_schedule(value: str | None, field: str = "scheduled_at"):
    if value in (None, ""):
        return None
    try:
        when = parse_iso(value)
    except ValueError:
        raise ApiError(422, f"{field} must be ISO 8601.", code="invalid_field", field=field)
    if when < utcnow() - timedelta(minutes=5):
        raise ApiError(422, "That time is in the past.", code="invalid_field", field=field)
    return when


def _profile_ready(db: Session, post: PostRequest) -> Profile:
    profile = db.get(Profile, post.profile_id) if post.profile_id else None
    if profile is None:
        raise ApiError(409, "The profile of this post no longer exists.", code="profile_missing")
    if not profile.enabled:
        raise ApiError(409, f"Profile {profile.name!r} is disabled.", code="profile_disabled")
    if not profile.ig_session and not profile.dry_run:
        raise ApiError(409, f"Profile {profile.name!r} has no Instagram session yet.", code="profile_not_ready")
    return profile


def edit_post(ctx: AppContext, db: Session, post_id: str, operator: str, *, fields: set[str],
              caption: str | None, alt_texts: list | None, scheduled_at: str | None,
              auto_captions: bool | None = None) -> PostRequest:
    post = db.get(PostRequest, post_id)
    if post is None:
        raise ApiError(404, "Post not found.", code="not_found")
    if post.status not in PostStatus.EDITABLE:
        raise ApiError(409, f"A post that is {post.status} cannot be edited.", code="invalid_state",
                       current_status=post.status)
    profile = db.get(Profile, post.profile_id) if post.profile_id else None
    changes: list[str] = []
    if "caption" in fields and caption is not None:
        new = check_caption(caption, profile.required_disclosure if profile else "")
        if new != post.caption:
            changes.append(f"caption edited ({len(post.caption)} → {len(new)} characters)")
            post.caption = new
    if "alt_texts" in fields and alt_texts is not None:
        if len(alt_texts) != len(post.media_assets):
            raise ApiError(422, "Give one alt text per media file.", code="invalid_field", field="alt_texts")
        if alt_texts != post.alt_texts:
            post.alt_texts = list(alt_texts)
            changes.append("alt texts edited")
    if "auto_captions" in fields and auto_captions != post.auto_captions:
        if post.kind != "reel":
            raise ApiError(422, "Auto captions apply to reels only.", code="invalid_field", field="auto_captions")
        post.auto_captions = auto_captions
        changes.append("auto captions: " + {None: "profile default", True: "on", False: "off"}[auto_captions])
    if "scheduled_at" in fields:
        when = _parse_schedule(scheduled_at)
        if when != post.scheduled_at:
            post.scheduled_at = when
            changes.append(f"scheduled for {iso(when)}" if when else "schedule cleared")
            if post.status == PostStatus.APPROVED and when is None:
                post.scheduled_at = utcnow()
    if changes:
        post.updated_at = utcnow()
        db.add(_event(post.id, "edited", f"operator:{operator}", "; ".join(changes)))
        db.commit()
    return post


def approve_post(ctx: AppContext, db: Session, post_id: str, operator: str, scheduled_at: str | None,
                 comment: str | None) -> PostRequest:
    post = db.get(PostRequest, post_id)
    if post is None:
        raise ApiError(404, "Post not found.", code="not_found")
    _profile_ready(db, post)
    when = _parse_schedule(scheduled_at) or utcnow()
    post = transition(db, PostRequest, post_id, (PostStatus.PENDING,), {
        "status": PostStatus.APPROVED, "scheduled_at": when, "decided_at": utcnow(), "decided_by": operator,
        "decision_comment": (comment or "").strip() or None}, "approve", "post")
    db.add(_event(post.id, "approved", f"operator:{operator}",
                  f"Scheduled for {iso(when)}." + (f" {post.decision_comment}" if post.decision_comment else "")))
    db.commit()
    return post


def request_changes(ctx: AppContext, db: Session, post_id: str, operator: str, comment: str) -> PostRequest:
    post = transition(db, PostRequest, post_id, (PostStatus.PENDING, PostStatus.APPROVED), {
        "status": PostStatus.CHANGES_REQUESTED, "decided_at": utcnow(), "decided_by": operator,
        "decision_comment": comment.strip()}, "request changes on", "post")
    db.add(_event(post.id, "changes_requested", f"operator:{operator}", post.decision_comment))
    db.commit()
    ctx.notifications.emit(db, "post.changes_requested", post)
    return post


def reject_post(ctx: AppContext, db: Session, post_id: str, operator: str, comment: str | None) -> PostRequest:
    post = transition(db, PostRequest, post_id, (PostStatus.PENDING, PostStatus.APPROVED,
                                                 PostStatus.CHANGES_REQUESTED, PostStatus.FAILED), {
        "status": PostStatus.REJECTED, "decided_at": utcnow(), "decided_by": operator,
        "decision_comment": (comment or "").strip() or None}, "reject", "post")
    db.add(_event(post.id, "rejected", f"operator:{operator}", post.decision_comment))
    db.commit()
    ctx.notifications.emit(db, "post.rejected", post)
    return post


def unschedule_post(ctx: AppContext, db: Session, post_id: str, operator: str) -> PostRequest:
    post = transition(db, PostRequest, post_id, (PostStatus.APPROVED,), {"status": PostStatus.PENDING},
                      "unschedule", "post")
    db.add(_event(post.id, "unscheduled", f"operator:{operator}"))
    db.commit()
    return post


def retry_post(ctx: AppContext, db: Session, post_id: str, operator: str) -> PostRequest:
    post = db.get(PostRequest, post_id)
    if post is None:
        raise ApiError(404, "Post not found.", code="not_found")
    _profile_ready(db, post)
    post = transition(db, PostRequest, post_id, (PostStatus.FAILED,), {
        "status": PostStatus.APPROVED, "scheduled_at": utcnow()}, "retry", "post")
    db.add(_event(post.id, "retried", f"operator:{operator}"))
    db.commit()
    return post


def cancel_post(ctx: AppContext, db: Session, post_id: str, profile_ids: set[int], agent=None) -> PostRequest:
    post = db.get(PostRequest, post_id)
    if post is None or post.profile_id not in profile_ids:
        raise ApiError(404, "Post not found.", code="not_found")
    post = transition(db, PostRequest, post_id, (PostStatus.PENDING, PostStatus.CHANGES_REQUESTED),
                      {"status": PostStatus.CANCELLED}, "cancel", "post")
    profile = db.get(Profile, post.profile_id)
    db.add(_event(post.id, "cancelled", agent_actor(agent, profile), "Withdrawn by the agent."))
    db.commit()
    ctx.notifications.emit(db, "post.cancelled", post)
    return post


# =========================================================================== publication (worker)

def due_posts(db: Session) -> list[PostRequest]:
    return list(db.scalars(select(PostRequest).where(PostRequest.status == PostStatus.APPROVED,
                                                     PostRequest.scheduled_at <= utcnow())
                           .order_by(PostRequest.scheduled_at)))


def published_today(db: Session, profile_id: int) -> int:
    return usage_today(db, profile_id).get("post", 0)


def publish_post(ctx: AppContext, db: Session, post_id: str) -> PostRequest:
    """Publish one due post. Called by the worker (one at a time per profile)."""
    post = db.get(PostRequest, post_id)
    if post is None:
        raise ApiError(404, "Post not found.", code="not_found")
    profile = db.get(Profile, post.profile_id) if post.profile_id else None
    if profile is not None and published_today(db, profile.id) >= POST_DAILY_CAP:
        return post  # stays approved; published tomorrow at the earliest
    post = transition(db, PostRequest, post_id, (PostStatus.APPROVED,), {"status": PostStatus.PUBLISHING},
                      "publish", "post")
    db.add(_event(post.id, "publishing", "system"))
    db.commit()
    try:
        if profile is None:
            raise publish.InstagramError("The profile of this post no longer exists.")
        if not profile.enabled:
            raise publish.InstagramError(f"Profile {profile.name!r} is disabled.")
        if profile.dry_run:
            result: dict[str, Any] = {"media_id": None, "code": None, "url": None, "dry_run": True}
        else:
            result = _upload(ctx, profile, post)
    except Exception as exc:  # noqa: BLE001 - every failure is reported to the operator
        log.warning("Publishing post %s failed: %s", post.id, exc)
        post.status = PostStatus.FAILED
        post.last_error = str(exc) or exc.__class__.__name__
        post.attempts += 1
        post.updated_at = utcnow()
        db.add(_event(post.id, "failed", "system", post.last_error))
        db.commit()
        ctx.notifications.emit(db, "post.failed", post)
        return post
    now = utcnow()
    post.status = PostStatus.PUBLISHED
    post.published_at = now
    post.instagram = result
    post.visibility = "live"
    post.attempts += 1
    post.last_error = None
    post.updated_at = now
    bump_usage(db, profile.id, "post")
    db.add(_event(post.id, "published", "system",
                  "Dry run: nothing was sent to Instagram." if result.get("dry_run") else result.get("url")))
    from .post_changes import queue_archive_of_replaced  # noqa: PLC0415 - import cycle

    queue_archive_of_replaced(db, post)
    db.commit()
    ctx.notifications.emit(db, "post.published", post)
    return post


def _upload(ctx: AppContext, profile: Profile, post: PostRequest) -> dict[str, Any]:
    media_paths = [asset_path(ctx, post.id, a) for a in post.media_assets]
    with ctx.ig.use(profile) as client:
        if post.kind == "reel":
            cover = post.cover_asset
            video = publish.probe_video(media_paths[0])
            image = publish.load_image(asset_path(ctx, post.id, cover))
            captions = profile.auto_captions if post.auto_captions is None else post.auto_captions
            raw = publish.publish_reel(client, video, image, post.caption, share_to_feed=post.share_to_feed,
                                       alt=(post.alt_texts or [None])[0], auto_captions=bool(captions))
        elif post.kind == "photo":
            alts = post.alt_texts or [None]
            raw = publish.publish_photo(client, publish.load_image(media_paths[0]), post.caption, alts[0])
        else:
            images = [publish.load_image(p) for p in media_paths]
            raw = publish.publish_carousel(client, images, post.caption, post.alt_texts or None)
    m = compact.media(raw)
    if not m.get("id"):
        raise publish.InstagramError("Instagram answered without a media id: check the profile in the app.")
    return {"media_id": m.get("id"), "code": m.get("code"), "url": m.get("url")}


# =========================================================================== queries

def counts_by_status(db: Session, profile_id: int | None = None) -> dict[str, int]:
    q = select(PostRequest.status, func.count()).group_by(PostRequest.status)
    if profile_id:
        q = q.where(PostRequest.profile_id == profile_id)
    return {s: n for s, n in db.execute(q)}


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)
