"""Agent-facing API (``/api/v1``), authenticated with a per-profile API key."""

from __future__ import annotations

import json
from typing import Any, Callable

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import actions, post_changes, posts, reads
from ..backends import Unsupported, backend_of
from ..context import AppContext
from ..errors import ApiError
from ..igpool import WrongAccount
from ..instagram.client import InstagramError, RetryLater, SessionInvalid
from ..models import ActionRequest, ActionStatus, PostRequest, PostStatus
from ..schemas import ActionSubmit, ChangeSubmit, PostSubmit
from ..serializers import action_view, post_for_agent, profile_for_agent
from ..utils import parse_iso
from .deps import AgentAuth, get_ctx, get_db, require_agent

router = APIRouter(prefix="/api/v1", tags=["Agent API"])


def instagram_errors(fn: Callable[[], Any]) -> Any:
    """Translate Instagram failures into API errors the agent can act on."""
    try:
        return fn()
    except WrongAccount as exc:
        raise ApiError(409, str(exc), code="wrong_account") from exc
    except Unsupported as exc:
        raise ApiError(409, str(exc), code="unsupported_by_backend", backend=exc.backend or None) from exc
    except SessionInvalid as exc:
        raise ApiError(503, f"Instagram session problem: {exc} An operator must fix it.",
                       code="instagram_session") from exc
    except RetryLater as exc:
        raise ApiError(429, str(exc), code="instagram_rate_limited") from exc
    except InstagramError as exc:
        raise ApiError(502, str(exc), code="instagram_error") from exc


def _statuses(value: str | None, allowed: tuple[str, ...]) -> list[str] | None:
    if not value or value == "all":
        return None
    statuses = [s.strip() for s in value.split(",") if s.strip()]
    unknown = [s for s in statuses if s not in allowed]
    if unknown:
        raise ApiError(422, f"Unknown status: {', '.join(unknown)}.", code="invalid_status")
    return statuses


def _since(value: str | None):
    if not value:
        return None
    try:
        return parse_iso(value)
    except ValueError:
        raise ApiError(422, "'updated_since' must be an ISO-8601 timestamp.", code="invalid_timestamp")


@router.get("/profile", summary="Describe the profile bound to this API key")
def get_profile(auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Instagram account, action policies with daily caps and today's usage, disclosure, filter.
    With several profiles, choose one with the `X-APG-Profile` header."""
    return profile_for_agent(db, auth.profile) | {"agent": {"name": auth.agent.name}}


@router.get("/profiles", summary="The profiles this agent can work on")
def list_profiles(auth: AgentAuth = Depends(require_agent)) -> list[dict[str, Any]]:
    """Names to use in the `X-APG-Profile` header. Policies and caps of each one: `GET /profile`."""
    return [{"name": p.name, "instagram_username": (p.account or {}).get("username") or p.expected_username or None,
             "dry_run": p.dry_run, "enabled": p.enabled, "backend": backend_of(p)} for p in auth.profiles]


# =========================================================================== posts

@router.post("/posts", status_code=202, summary="Submit a reel, carousel or photo for review")
def submit_post(
    response: Response,
    meta: str = Form(..., description="JSON: kind, caption, comment, alt_texts, suggested_at, slot, metadata, "
                                      "idempotency_key, supersedes, share_to_feed."),
    media: list[UploadFile] = File(..., description="The video (reel) or images, in order."),
    cover: UploadFile | None = File(None, description="Reel cover (optional: first frame otherwise)."),
    auth: AgentAuth = Depends(require_agent),
    db: Session = Depends(get_db),
    ctx: AppContext = Depends(get_ctx),
) -> dict[str, Any]:
    """Queue a post. It is published only after an operator approves it, at the time they choose.

    Returns **202** with the new post (status `pending`); **200** with the earlier one when the
    `idempotency_key` was already used.
    """
    try:
        data = PostSubmit.model_validate(json.loads(meta))
    except (ValueError, ValidationError) as exc:
        raise ApiError(422, f"Invalid 'meta': {exc}", code="validation_error", field="meta") from exc
    uploads = [posts.Upload(f.filename or "file", f.content_type, f.file) for f in media]
    cover_upload = posts.Upload(cover.filename or "cover", cover.content_type, cover.file) if cover else None
    post, created = posts.create_post(ctx, db, auth.profile, auth.key.id, data, uploads, cover_upload,
                                      agent=auth.agent)
    if not created:
        response.status_code = 200
    return post_for_agent(post)


@router.get("/posts", summary="List this profile's posts (feedback on earlier submissions)")
def list_posts(
    status: str | None = Query(None, description="Comma-separated statuses, e.g. 'changes_requested,rejected'."),
    updated_since: str | None = Query(None, description="ISO-8601; only posts changed after it."),
    correction: str | None = Query(None, description="'requested': published posts the operator asked you to fix."),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    auth: AgentAuth = Depends(require_agent),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    query = select(PostRequest).where(PostRequest.profile_id.in_(auth.scope()))
    if (statuses := _statuses(status, PostStatus.ALL)) is not None:
        query = query.where(PostRequest.status.in_(statuses))
    if (since := _since(updated_since)) is not None:
        query = query.where(PostRequest.updated_at > since)
    if correction:
        if correction not in ("requested", "answered", "withdrawn"):
            raise ApiError(422, "correction must be requested, answered or withdrawn.", code="invalid_status")
        query = query.where(func.json_extract(PostRequest.correction, "$.status") == correction)
    rows = db.scalars(query.order_by(PostRequest.updated_at.desc()).limit(limit + 1).offset(offset)).all()
    return {"items": [post_for_agent(p) for p in rows[:limit]], "has_more": len(rows) > limit}


def _own_post(db: Session, auth: AgentAuth, post_id: str) -> PostRequest:
    post = db.get(PostRequest, post_id)
    if post is None or not auth.can(post.profile_id):
        raise ApiError(404, "Post not found.", code="not_found")
    return post


@router.get("/posts/{post_id}", summary="One post: status, operator feedback, publication")
def get_post(post_id: str, auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db)):
    return post_for_agent(_own_post(db, auth, post_id))


@router.post("/posts/{post_id}/cancel", summary="Withdraw a post that is pending or awaiting changes")
def cancel_post(post_id: str, auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db),
                ctx: AppContext = Depends(get_ctx)):
    return post_for_agent(posts.cancel_post(ctx, db, post_id, auth.profile_ids, auth.agent))


@router.post("/posts/{post_id}/changes", status_code=202,
             summary="Propose a change to one of your published posts (always reviewed)")
def propose_change(post_id: str, data: ChangeSubmit, auth: AgentAuth = Depends(require_agent),
                   db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """`edit_caption` (text = the full new caption), `pin_comment` (text = the errata comment), `archive`,
    `unarchive` or `delete`. An operator approves, edits or rejects it; the gate then applies it."""
    post_changes.agent_change(ctx, db, post_id, auth.profile_ids, auth.agent, data.type, data.text, data.reason)
    return post_for_agent(_own_post(db, auth, post_id))


@router.post("/posts/{post_id}/changes/{change_id}/cancel", summary="Withdraw a pending change proposal")
def cancel_change(post_id: str, change_id: str, auth: AgentAuth = Depends(require_agent),
                  db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    post_changes.cancel_change(ctx, db, post_id, change_id, auth.profile_ids, auth.agent)
    return post_for_agent(_own_post(db, auth, post_id))


# =========================================================================== actions

@router.post("/actions", status_code=202, summary="Like, follow, comment, reply, DM, delete a comment")
def submit_action(data: ActionSubmit, response: Response, auth: AgentAuth = Depends(require_agent),
                  db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """Direct actions are executed by the gate within the daily caps (the call waits a little and returns
    `done` or still `approved`); reviewed ones return **202** `pending` until an operator decides."""
    action = actions.create_action(ctx, db, auth.profile, auth.key.id, data, agent=auth.agent)
    if action.policy == "direct" and ctx.config.direct_wait > 0:
        action = actions.wait_for(ctx, db, action, ctx.config.direct_wait)
    if action.status in ActionStatus.FINAL or action.status == ActionStatus.FAILED:
        response.status_code = 200
    return action_view(action, admin=False)


@router.get("/actions", summary="List this profile's interactions")
def list_actions(
    status: str | None = Query(None),
    updated_since: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    auth: AgentAuth = Depends(require_agent),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    query = select(ActionRequest).where(ActionRequest.profile_id.in_(auth.scope()))
    if (statuses := _statuses(status, ActionStatus.ALL)) is not None:
        query = query.where(ActionRequest.status.in_(statuses))
    if (since := _since(updated_since)) is not None:
        query = query.where(ActionRequest.updated_at > since)
    rows = db.scalars(query.order_by(ActionRequest.updated_at.desc()).limit(limit + 1).offset(offset)).all()
    return {"items": [action_view(a, admin=False) for a in rows[:limit]], "has_more": len(rows) > limit}


@router.get("/actions/{action_id}", summary="One interaction")
def get_action(action_id: str, auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db)):
    action = db.get(ActionRequest, action_id)
    if action is None or not auth.can(action.profile_id):
        raise ApiError(404, "Interaction not found.", code="not_found")
    return action_view(action, admin=False)


@router.post("/actions/{action_id}/cancel", summary="Withdraw a pending interaction")
def cancel_action(action_id: str, auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db),
                  ctx: AppContext = Depends(get_ctx)):
    return action_view(actions.cancel_action(ctx, db, action_id, auth.profile_ids, auth.agent), admin=False)


# =========================================================================== reads

def _r(fn, *args):
    def run(auth: AgentAuth, db: Session, ctx: AppContext):
        return instagram_errors(lambda: fn(ctx, db, auth.profile, *args))
    return run


@router.get("/ig/me", summary="The connected Instagram account", tags=["Instagram reads"])
def ig_me(auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    return _r(reads.me)(auth, db, ctx)


@router.get("/ig/users/by-username/{username}", tags=["Instagram reads"])
def ig_user_by_username(username: str, auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db),
                        ctx: AppContext = Depends(get_ctx)):
    return _r(reads.user_by_username, username)(auth, db, ctx)


@router.get("/ig/users/{pk}", tags=["Instagram reads"])
def ig_user(pk: str, auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db),
            ctx: AppContext = Depends(get_ctx)):
    return _r(reads.user, pk)(auth, db, ctx)


@router.get("/ig/users/{pk}/feed", tags=["Instagram reads"])
def ig_user_feed(pk: str, max_id: str | None = None, auth: AgentAuth = Depends(require_agent),
                 db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    return _r(reads.user_feed, pk, max_id)(auth, db, ctx)


@router.get("/ig/users/{pk}/reels", tags=["Instagram reads"])
def ig_user_reels(pk: str, max_id: str | None = None, auth: AgentAuth = Depends(require_agent),
                  db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    return _r(reads.user_reels, pk, max_id)(auth, db, ctx)


@router.get("/ig/users/{pk}/followers", tags=["Instagram reads"])
def ig_followers(pk: str, max_id: str | None = None, auth: AgentAuth = Depends(require_agent),
                 db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    return _r(reads.followers, pk, max_id)(auth, db, ctx)


@router.get("/ig/users/{pk}/following", tags=["Instagram reads"])
def ig_following(pk: str, max_id: str | None = None, auth: AgentAuth = Depends(require_agent),
                 db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    return _r(reads.following, pk, max_id)(auth, db, ctx)


@router.get("/ig/friendship/{pk}", tags=["Instagram reads"])
def ig_friendship(pk: str, auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db),
                  ctx: AppContext = Depends(get_ctx)):
    return _r(reads.friendship, pk)(auth, db, ctx)


@router.get("/ig/media/{media_id}", tags=["Instagram reads"])
def ig_media(media_id: str, auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db),
             ctx: AppContext = Depends(get_ctx)):
    return _r(reads.media, media_id)(auth, db, ctx)


@router.get("/ig/media/{media_id}/comments", tags=["Instagram reads"])
def ig_media_comments(media_id: str, min_id: str | None = None, auth: AgentAuth = Depends(require_agent),
                      db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    return _r(reads.media_comments, media_id, min_id)(auth, db, ctx)


@router.get("/ig/timeline", tags=["Instagram reads"])
def ig_timeline(max_id: str | None = None, auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db),
                ctx: AppContext = Depends(get_ctx)):
    return _r(reads.timeline, max_id)(auth, db, ctx)


@router.get("/ig/notifications", tags=["Instagram reads"])
def ig_notifications(auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db),
                     ctx: AppContext = Depends(get_ctx)):
    return _r(reads.notifications)(auth, db, ctx)


@router.get("/ig/inbox", tags=["Instagram reads"])
def ig_inbox(auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db),
             ctx: AppContext = Depends(get_ctx)):
    return _r(reads.inbox)(auth, db, ctx)


@router.get("/ig/threads/{thread_id}", tags=["Instagram reads"])
def ig_thread(thread_id: str, auth: AgentAuth = Depends(require_agent), db: Session = Depends(get_db),
              ctx: AppContext = Depends(get_ctx)):
    return _r(reads.thread, thread_id)(auth, db, ctx)


@router.get("/ig/search/users", tags=["Instagram reads"])
def ig_search_users(q: str = Query(..., min_length=1, max_length=100), auth: AgentAuth = Depends(require_agent),
                    db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    return _r(reads.search_users, q)(auth, db, ctx)


@router.get("/ig/search/hashtags", tags=["Instagram reads"])
def ig_search_hashtags(q: str = Query(..., min_length=1, max_length=100), auth: AgentAuth = Depends(require_agent),
                       db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)):
    return _r(reads.search_hashtags, q)(auth, db, ctx)
