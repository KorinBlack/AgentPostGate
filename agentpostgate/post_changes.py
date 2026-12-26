"""Changes to published posts (edit caption, archive, unarchive, delete, pinned comment) and corrections."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .actions import mark_write
from .backends import available_changes, backend_label
from .context import AppContext
from .errors import ApiError
from .instagram.client import InstagramError
from .models import ChangeStatus, PostChange, PostEvent, PostRequest, PostStatus, Profile, Visibility
from .posts import check_caption
from .services import agent_actor, bump_usage, transition, usage_today
from .utils import iso, utcnow

log = logging.getLogger("agentpostgate")

CHANGE_TYPES = ("edit_caption", "archive", "unarchive", "delete", "pin_comment")
TEXT_TYPES = {"edit_caption", "pin_comment"}
CHANGE_DAILY_CAP = 10
PENDING_PER_POST = 3
COMMENT_MAX = 2200
_MEDIA_TYPE = {"photo": 1, "reel": 2, "carousel": 8}


def _event(post_id: str, type_: str, actor: str, message: str | None = None) -> PostEvent:
    return PostEvent(post_id=post_id, type=type_, actor=actor, message=message)


def _log(db: Session, event: PostEvent) -> None:
    """Record a change/correction event and bump the post, so `updated_since` polling sees it."""
    db.add(event)
    post = db.get(PostRequest, event.post_id)
    if post is not None:
        post.updated_at = utcnow()


def _published(db: Session, post_id: str, profile_id: int | None = None) -> PostRequest:
    post = db.get(PostRequest, post_id)
    if post is None or (profile_id is not None and post.profile_id != profile_id):
        raise ApiError(404, "Post not found.", code="not_found")
    if post.status != PostStatus.PUBLISHED:
        raise ApiError(409, f"Only published posts can be changed; this one is {post.status}.", code="invalid_state",
                       current_status=post.status)
    if post.visibility == Visibility.DELETED:
        raise ApiError(409, "This post has been deleted.", code="deleted")
    return post


def _profile(db: Session, post: PostRequest) -> Profile:
    profile = db.get(Profile, post.profile_id) if post.profile_id else None
    if profile is None:
        raise ApiError(409, "The profile of this post no longer exists.", code="profile_missing")
    return profile


def _check(post: PostRequest, profile: Profile, type_: str, text: str | None) -> str | None:
    if type_ not in CHANGE_TYPES:
        raise ApiError(422, f"Unknown change type {type_!r}.", code="invalid_field", field="type")
    if type_ not in available_changes(profile):
        allowed = ", ".join(available_changes(profile)) or "none"
        raise ApiError(409, f"{type_} is not available with the {backend_label(profile)} that profile "
                            f"{profile.name!r} uses. Available changes: {allowed}.", code="unsupported_by_backend")
    visibility = post.visibility or Visibility.LIVE
    if type_ == "archive" and visibility != Visibility.LIVE:
        raise ApiError(409, "Only a live post can be archived.", code="invalid_state")
    if type_ == "unarchive" and visibility != Visibility.ARCHIVED:
        raise ApiError(409, "Only an archived post can be unarchived.", code="invalid_state")
    if type_ in TEXT_TYPES:
        text = (text or "").replace("\r\n", "\n").strip()
        if not text:
            raise ApiError(422, f"{type_} needs a text.", code="invalid_field", field="text")
        if type_ == "edit_caption":
            text = check_caption(text, profile.required_disclosure)
            if text == post.caption:
                raise ApiError(422, "The new caption is identical to the live one.", code="unchanged", field="text")
        elif len(text) > COMMENT_MAX:
            raise ApiError(422, f"A comment is at most {COMMENT_MAX} characters.", code="invalid_field", field="text")
        return text
    return None


def _confirm(type_: str, confirm: str | None) -> None:
    if type_ == "delete" and (confirm or "").strip().lower() != "delete":
        raise ApiError(422, "Deleting needs confirm: \"delete\".", code="confirmation_required", field="confirm")


def _answer_correction(post: PostRequest, kind: str, answer_id: str) -> None:
    corr = dict(post.correction or {})
    if corr.get("status") == "requested":
        corr |= {"status": "answered", "answered_at": iso(utcnow()), "answer": {"kind": kind, "id": answer_id}}
        post.correction = corr


def _new_change(post: PostRequest, profile: Profile, type_: str, text: str | None, reason: str, origin: str,
                requested_by: str, status: str) -> PostChange:
    now = utcnow()
    return PostChange(post_id=post.id, profile_id=profile.id, type=type_, status=status, origin=origin,
                      requested_by=requested_by, text=text, text_original=text,
                      current_caption=post.caption if type_ == "edit_caption" else None,
                      reason=(reason or "").strip(), created_at=now, updated_at=now)


# =========================================================================== creation

def operator_change(ctx: AppContext, db: Session, post_id: str, operator: str, type_: str, text: str | None,
                    reason: str | None, confirm: str | None) -> PostChange:
    post = _published(db, post_id)
    profile = _profile(db, post)
    text = _check(post, profile, type_, text)
    _confirm(type_, confirm)
    change = _new_change(post, profile, type_, text, reason or "", "operator", f"operator:{operator}",
                         ChangeStatus.APPROVED)
    change.decided_by, change.decided_at = operator, utcnow()
    db.add(change)
    db.flush()
    _log(db, _event(post.id, "change_requested", f"operator:{operator}", f"{type_} queued."))
    db.commit()
    ctx.worker.wake()
    return change


def agent_change(ctx: AppContext, db: Session, post_id: str, profile_ids: set[int], agent, type_: str,
                 text: str | None,
                 reason: str) -> PostChange:
    post = db.get(PostRequest, post_id)
    if post is None or post.profile_id not in profile_ids:
        raise ApiError(404, "Post not found.", code="not_found")
    post = _published(db, post_id)
    profile = _profile(db, post)
    text = _check(post, profile, type_, text)
    if not (reason or "").strip():
        raise ApiError(422, "Explain the change in 'reason' (for the reviewer).", code="invalid_field", field="reason")
    open_count = db.scalar(select(func.count(PostChange.id)).where(
        PostChange.post_id == post.id, PostChange.status == ChangeStatus.PENDING)) or 0
    if open_count >= PENDING_PER_POST:
        raise ApiError(429, f"This post already has {open_count} proposals waiting for review.", code="too_many_pending")
    change = _new_change(post, profile, type_, text, reason, "agent", agent_actor(agent, profile),
                         ChangeStatus.PENDING)
    change.agent_id, change.agent_name = getattr(agent, "id", None), getattr(agent, "name", None)
    db.add(change)
    db.flush()
    _answer_correction(post, "change", change.id)
    _log(db, _event(post.id, "change_proposed", agent_actor(agent, profile), f"{type_}: {change.reason}"))
    db.commit()
    ctx.notifications.emit(db, "post_change.created", change)
    return change


# =========================================================================== operator decisions

def _get(db: Session, change_id: str) -> PostChange:
    change = db.get(PostChange, change_id)
    if change is None:
        raise ApiError(404, "Change not found.", code="not_found")
    return change


def edit_change(db: Session, change_id: str, operator: str, text: str) -> PostChange:
    change = _get(db, change_id)
    if change.status != ChangeStatus.PENDING or change.type not in TEXT_TYPES:
        raise ApiError(409, "Only the text of a pending caption edit or comment can be changed.", code="invalid_state")
    post = db.get(PostRequest, change.post_id)
    text = _check(post, _profile(db, post), change.type, text)
    if text != change.text:
        change.text = text
        change.updated_at = utcnow()
        _log(db, _event(post.id, "change_edited", f"operator:{operator}", f"{change.type} text edited."))
        db.commit()
    return change


def approve_change(ctx: AppContext, db: Session, change_id: str, operator: str, comment: str | None,
                   confirm: str | None) -> PostChange:
    change = _get(db, change_id)
    _confirm(change.type, confirm)
    post = _published(db, change.post_id)
    _check(post, _profile(db, post), change.type, change.text if change.type in TEXT_TYPES else None)
    change = transition(db, PostChange, change_id, (ChangeStatus.PENDING,), {
        "status": ChangeStatus.APPROVED, "decided_at": utcnow(), "decided_by": operator,
        "decision_comment": (comment or "").strip() or None}, "approve", "change")
    _log(db, _event(change.post_id, "change_approved", f"operator:{operator}", change.type))
    db.commit()
    ctx.worker.wake()
    return change


def reject_change(ctx: AppContext, db: Session, change_id: str, operator: str, comment: str | None) -> PostChange:
    change = transition(db, PostChange, change_id, (ChangeStatus.PENDING, ChangeStatus.FAILED), {
        "status": ChangeStatus.REJECTED, "decided_at": utcnow(), "decided_by": operator,
        "decision_comment": (comment or "").strip() or None}, "reject", "change")
    _log(db, _event(change.post_id, "change_rejected", f"operator:{operator}",
                  f"{change.type}" + (f": {change.decision_comment}" if change.decision_comment else "")))
    db.commit()
    return change


def retry_change(ctx: AppContext, db: Session, change_id: str, operator: str) -> PostChange:
    change = _get(db, change_id)
    _published(db, change.post_id)
    change = transition(db, PostChange, change_id, (ChangeStatus.FAILED,), {"status": ChangeStatus.APPROVED},
                        "retry", "change")
    _log(db, _event(change.post_id, "change_retried", f"operator:{operator}", change.type))
    db.commit()
    ctx.worker.wake()
    return change


def cancel_change(ctx: AppContext, db: Session, post_id: str, change_id: str, profile_ids: set[int],
                  agent=None) -> PostChange:
    change = db.get(PostChange, change_id)
    if change is None or change.post_id != post_id or change.profile_id not in profile_ids:
        raise ApiError(404, "Change not found.", code="not_found")
    change = transition(db, PostChange, change_id, (ChangeStatus.PENDING,), {"status": ChangeStatus.CANCELLED},
                        "cancel", "change")
    profile = db.get(Profile, change.profile_id)
    _log(db, _event(post_id, "change_cancelled", agent_actor(agent, profile), change.type))
    db.commit()
    return change


# =========================================================================== corrections

def request_correction(db: Session, post_id: str, operator: str, comment: str) -> PostRequest:
    post = _published(db, post_id)
    if (post.correction or {}).get("status") == "requested":
        raise ApiError(409, "A correction is already requested on this post.", code="invalid_state")
    post.correction = {"status": "requested", "comment": comment.strip(), "requested_by": operator,
                       "requested_at": iso(utcnow()), "answered_at": None, "answer": None}
    post.updated_at = utcnow()
    _log(db, _event(post.id, "correction_requested", f"operator:{operator}", comment.strip()))
    db.commit()
    return post


def withdraw_correction(db: Session, post_id: str, operator: str) -> PostRequest:
    post = db.get(PostRequest, post_id)
    if post is None:
        raise ApiError(404, "Post not found.", code="not_found")
    if (post.correction or {}).get("status") != "requested":
        raise ApiError(409, "There is no open correction request on this post.", code="invalid_state")
    post.correction = dict(post.correction) | {"status": "withdrawn"}
    post.updated_at = utcnow()
    _log(db, _event(post.id, "correction_withdrawn", f"operator:{operator}"))
    db.commit()
    return post


def answer_with_post(db: Session, old: PostRequest, new_post_id: str) -> None:
    """A replacement post was submitted for a published post."""
    _answer_correction(old, "post", new_post_id)


def queue_archive_of_replaced(db: Session, new_post: PostRequest) -> PostChange | None:
    """After a replacement is published, hide the post it replaces (reversible)."""
    if not new_post.supersedes_id:
        return None
    old = db.get(PostRequest, new_post.supersedes_id)
    if old is None or old.status != PostStatus.PUBLISHED or (old.visibility or Visibility.LIVE) != Visibility.LIVE:
        return None
    profile = db.get(Profile, old.profile_id) if old.profile_id else None
    if profile is None:
        return None
    if "archive" not in available_changes(profile):
        _log(db, _event(old.id, "replacement_published", "system",
                        f"Replaced by post {new_post.id}. The {backend_label(profile)} cannot archive posts: hide or "
                        "delete this one from the Instagram app if it should no longer be visible."))
        return None
    change = _new_change(old, profile, "archive", None, f"Replaced by post {new_post.id}.", "system", "system",
                         ChangeStatus.APPROVED)
    db.add(change)
    _log(db, _event(old.id, "change_requested", "system", f"archive queued: replaced by {new_post.id}."))
    return change


# =========================================================================== execution (worker)

def next_change(db: Session, profile_id: int) -> PostChange | None:
    return db.scalar(select(PostChange).where(PostChange.profile_id == profile_id,
                                              PostChange.status == ChangeStatus.APPROVED)
                     .order_by(PostChange.created_at).limit(1))


def _run(client, post: PostRequest, change: PostChange) -> dict[str, Any]:
    media_id = (post.instagram or {}).get("media_id")
    if not media_id:
        raise InstagramError("This post has no Instagram media id.")
    if change.type == "edit_caption":
        client.edit_caption(media_id, change.text or "")
        return {"caption": change.text}
    if change.type in ("archive", "unarchive"):
        return client.archive(media_id, change.type == "archive")
    if change.type == "delete":
        return client.delete_media(media_id, _MEDIA_TYPE.get(post.kind, 1))
    if change.type == "pin_comment":
        return client.errata_comment(media_id, change.text or "")
    raise InstagramError(f"Unknown change type {change.type}")


def execute_change(ctx: AppContext, db: Session, change_id: str) -> PostChange:
    change = _get(db, change_id)
    post = db.get(PostRequest, change.post_id)
    profile = db.get(Profile, change.profile_id) if change.profile_id else None
    if profile is None or post is None:
        change.status, change.last_error = ChangeStatus.FAILED, "The profile or the post no longer exists."
        db.commit()
        return change
    if usage_today(db, profile.id).get("post_change", 0) >= CHANGE_DAILY_CAP:
        return change  # stays queued until tomorrow
    change = transition(db, PostChange, change_id, (ChangeStatus.APPROVED,), {"status": ChangeStatus.EXECUTING},
                        "execute", "change")
    db.commit()
    try:
        if post.status != PostStatus.PUBLISHED or post.visibility == Visibility.DELETED:
            raise InstagramError("The post is no longer live on Instagram.")
        if not profile.enabled:
            raise InstagramError(f"Profile {profile.name!r} is disabled.")
        if profile.dry_run or (post.instagram or {}).get("dry_run"):
            result: dict[str, Any] = {"dry_run": True}
        else:
            with ctx.ig.use(profile) as client:
                result = _run(client, post, change)
    except Exception as exc:  # noqa: BLE001 - reported to the operator
        log.warning("Post change %s failed: %s", change.id, exc)
        change.status = ChangeStatus.FAILED
        change.last_error = str(exc) or exc.__class__.__name__
        change.attempts += 1
        change.updated_at = utcnow()
        mark_write(profile)
        _log(db, _event(post.id, "change_failed", "system", f"{change.type}: {change.last_error}"))
        db.commit()
        ctx.notifications.emit(db, "post_change.failed", change)
        return change
    now = utcnow()
    change.status, change.result, change.executed_at = ChangeStatus.DONE, result, now
    change.attempts += 1
    change.updated_at = now
    if change.type == "edit_caption":
        post.caption = change.text or post.caption
    elif change.type == "archive":
        post.visibility = Visibility.ARCHIVED
    elif change.type == "unarchive":
        post.visibility = Visibility.LIVE
    elif change.type == "delete":
        post.visibility = Visibility.DELETED
    post.updated_at = now
    mark_write(profile)
    bump_usage(db, profile.id, "post_change")
    _log(db, _event(post.id, "change_done", "system",
                  f"{change.type}" + (" (dry run: nothing was sent)" if result.get("dry_run") else "")))
    db.commit()
    return change
