"""Operator API used by the web UI (``/api/admin``). Cookie session + CSRF header."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from .. import __version__, actions, post_changes, posts
from ..backends import BACKENDS, GRAPH_FLAVORS, backend_of, capabilities_for, label_for, tokens
from ..context import AppContext, get_runtime_settings, set_runtime_settings
from ..errors import ApiError
from ..fields import describe
from ..gdrive import StagingError
from ..instagram.device import DeviceProfile
from ..staging import stager_status
from ..models import (
    ActionRequest,
    ActionStatus,
    Agent,
    ApiKey,
    ChangeStatus,
    NotificationChannel,
    Operator,
    OperatorSession,
    PostAsset,
    PostChange,
    PostRequest,
    PostStatus,
    Profile,
    QuarantineItem,
    QuarantineStatus,
)
from ..notifiers import EVENT_TYPES
from ..notifiers import REGISTRY as NOTIFIERS
from ..schemas import (
    ActionEditIn,
    AgentIn,
    ApiKeyIn,
    ApproveIn,
    ChangeApproveIn,
    ChannelIn,
    DecisionIn,
    OperatorIn,
    OperatorChangeIn,
    OperatorPasswordIn,
    PostEditIn,
    ProfileIn,
    RequiredDecisionIn,
    SettingsIn,
    StagingCodeIn,
    StagingIn,
)
from ..security import hash_password
from ..serializers import (
    action_view,
    agent_view,
    api_key_view,
    calendar_item,
    change_view,
    channel_view,
    operator_view,
    post_detail,
    post_summary,
    profile_view,
    quarantine_view,
)
from ..services import (
    ACTION_TYPES,
    DEFAULT_POLICIES,
    create_api_key,
    create_operator,
    create_profile,
    delete_agent,
    delete_profile,
    save_agent,
    save_channel,
    update_profile,
)
from ..utils import parse_iso, utcnow
from .agent import instagram_errors
from .deps import OperatorAuth, get_ctx, get_db, require_operator

router = APIRouter(prefix="/api/admin", include_in_schema=False, dependencies=[Depends(require_operator)])


def _like(q: str) -> str:
    return "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _statuses(value: str | None, allowed: tuple[str, ...]) -> list[str] | None:
    if not value or value == "all":
        return None
    return [s for s in value.split(",") if s in allowed]


def _counts(db: Session, model, profile_id: int | None = None) -> dict[str, int]:
    query = select(model.status, func.count(model.id)).group_by(model.status)
    if profile_id:
        query = query.where(model.profile_id == profile_id)
    return dict(db.execute(query).all())


# =========================================================================== meta

@router.get("/meta")
def meta(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    backends = {"app": capabilities_for("app", None) | {"label": label_for("app", None)}}
    for flavor in GRAPH_FLAVORS:
        backends[f"graph:{flavor}"] = capabilities_for("graph", flavor) | {"label": label_for("graph", flavor)}
    return {
        "version": __version__,
        "post_statuses": list(PostStatus.ALL),
        "action_statuses": list(ActionStatus.ALL),
        "quarantine_statuses": list(QuarantineStatus.ALL),
        "change_statuses": list(ChangeStatus.ALL),
        "change_types": list(post_changes.CHANGE_TYPES),
        "action_types": list(ACTION_TYPES),
        "default_policies": DEFAULT_POLICIES,
        "device_defaults": DeviceProfile().to_dict(),
        "notifiers": [describe(cls) for cls in NOTIFIERS.values()],
        "events": [{"type": key, "label": label} for key, label in EVENT_TYPES.items()],
        "backend_default": ctx.config.ig_backend,
        "backends": backends,
        "backend_names": list(BACKENDS),
        "graph_api_version": ctx.config.graph_api_version,
    }


@router.get("/summary")
def summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    p, a, q = _counts(db, PostRequest), _counts(db, ActionRequest), _counts(db, QuarantineItem)
    c = _counts(db, PostChange)
    return {
        "posts": {s: p.get(s, 0) for s in (PostStatus.PENDING, PostStatus.APPROVED, PostStatus.FAILED,
                                            PostStatus.CHANGES_REQUESTED)},
        "actions": {s: a.get(s, 0) for s in (ActionStatus.PENDING, ActionStatus.FAILED)},
        "quarantine": {"held": q.get(QuarantineStatus.HELD, 0)},
        "post_changes": {s: c.get(s, 0) for s in (ChangeStatus.PENDING, ChangeStatus.FAILED)},
        "corrections": {"requested": db.scalar(select(func.count(PostRequest.id)).where(
            func.json_extract(PostRequest.correction, "$.status") == "requested")) or 0},
        "alerts": _alerts(db),
    }


def _alerts(db: Session) -> dict[str, Any]:
    """Setup problems that block the official API: shown on the Profiles and Settings navigation."""
    graph_states = db.scalars(select(Profile.graph_state).where(Profile.backend == "graph")).all()
    return {
        "staging_reauth": stager_status(db)["needs_reauth"],
        "profile_tokens": sum(1 for st in graph_states if st and (st.get("invalid") or st.get("last_error"))),
    }


@router.get("/stats")
def stats(db: Session = Depends(get_db)) -> dict[str, Any]:
    counts = _counts(db, PostRequest)
    return {
        "counts": {s: counts.get(s, 0) for s in PostStatus.ALL},
        "total": sum(counts.values()),
        "profiles": db.scalar(select(func.count(Profile.id))) or 0,
        "channels": db.scalar(select(func.count(NotificationChannel.id))) or 0,
    }


# =========================================================================== posts

def _get_post(db: Session, post_id: str) -> PostRequest:
    post = db.get(PostRequest, post_id)
    if post is None:
        raise ApiError(404, "Post not found.", code="not_found")
    return post


@router.get("/posts")
def list_posts(
    status: str = Query("pending"),
    profile_id: int | None = None,
    q: str | None = Query(None, max_length=200),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    query = select(PostRequest)
    if (statuses := _statuses(status, PostStatus.ALL)) is not None:
        query = query.where(PostRequest.status.in_(statuses))
    if profile_id:
        query = query.where(PostRequest.profile_id == profile_id)
    if q and q.strip():
        like = _like(q)
        query = query.where(or_(PostRequest.caption.ilike(like, escape="\\"),
                                PostRequest.agent_comment.ilike(like, escape="\\"),
                                PostRequest.profile_name.ilike(like, escape="\\"),
                                PostRequest.slot.ilike(like, escape="\\"), PostRequest.id == q.strip()))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    order = PostRequest.scheduled_at.asc() if statuses == [PostStatus.APPROVED] else PostRequest.created_at.desc()
    rows = db.scalars(query.options(selectinload(PostRequest.assets), selectinload(PostRequest.changes))
                      .order_by(order).limit(limit).offset(offset)).all()
    return {"items": [post_summary(p) for p in rows], "total": total, "limit": limit, "offset": offset,
            "counts": _counts(db, PostRequest, profile_id)}


@router.get("/posts/{post_id}")
def get_post(post_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return post_detail(db, _get_post(db, post_id))


@router.patch("/posts/{post_id}")
def edit_post(post_id: str, data: PostEditIn, auth: OperatorAuth = Depends(require_operator),
              db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    post = posts.edit_post(ctx, db, post_id, auth.operator.username, fields=set(data.model_fields_set),
                           caption=data.caption, alt_texts=data.alt_texts, scheduled_at=data.scheduled_at,
                           auto_captions=data.auto_captions)
    return post_detail(db, post)


@router.post("/posts/{post_id}/approve")
def approve_post(post_id: str, data: ApproveIn, auth: OperatorAuth = Depends(require_operator),
                 db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    post = posts.approve_post(ctx, db, post_id, auth.operator.username, data.scheduled_at, data.comment)
    ctx.worker.wake()
    return post_detail(db, post)


@router.post("/posts/{post_id}/request-changes")
def request_changes(post_id: str, data: RequiredDecisionIn, auth: OperatorAuth = Depends(require_operator),
                    db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return post_detail(db, posts.request_changes(ctx, db, post_id, auth.operator.username, data.comment))


@router.post("/posts/{post_id}/reject")
def reject_post(post_id: str, data: DecisionIn, auth: OperatorAuth = Depends(require_operator),
                db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return post_detail(db, posts.reject_post(ctx, db, post_id, auth.operator.username, data.comment))


@router.post("/posts/{post_id}/unschedule")
def unschedule_post(post_id: str, auth: OperatorAuth = Depends(require_operator), db: Session = Depends(get_db),
                    ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return post_detail(db, posts.unschedule_post(ctx, db, post_id, auth.operator.username))


@router.post("/posts/{post_id}/retry")
def retry_post(post_id: str, auth: OperatorAuth = Depends(require_operator), db: Session = Depends(get_db),
               ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    post = posts.retry_post(ctx, db, post_id, auth.operator.username)
    ctx.worker.wake()
    return post_detail(db, post)


@router.get("/posts/{post_id}/assets/{asset_id}")
def post_asset(post_id: str, asset_id: str, db: Session = Depends(get_db),
               ctx: AppContext = Depends(get_ctx)) -> FileResponse:
    asset = db.get(PostAsset, asset_id)
    if asset is None or asset.post_id != post_id:
        raise ApiError(404, "Asset not found.", code="not_found")
    path = posts.asset_path(ctx, post_id, asset)
    if not path.exists():
        raise ApiError(410, "The file is missing from storage.", code="gone")
    return FileResponse(path, media_type=asset.content_type,
                        headers={"Content-Security-Policy": "default-src 'none'",
                                 "Cache-Control": "private, max-age=3600"})


# =========================================================================== published posts: changes

@router.post("/posts/{post_id}/changes", status_code=201)
def add_post_change(post_id: str, data: OperatorChangeIn, auth: OperatorAuth = Depends(require_operator),
                    db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    post_changes.operator_change(ctx, db, post_id, auth.operator.username, data.type, data.text, data.reason,
                                 data.confirm)
    return post_detail(db, _get_post(db, post_id))


@router.post("/posts/{post_id}/request-correction")
def request_correction(post_id: str, data: RequiredDecisionIn, auth: OperatorAuth = Depends(require_operator),
                       db: Session = Depends(get_db)) -> dict[str, Any]:
    return post_detail(db, post_changes.request_correction(db, post_id, auth.operator.username, data.comment))


@router.post("/posts/{post_id}/withdraw-correction")
def withdraw_correction(post_id: str, auth: OperatorAuth = Depends(require_operator),
                        db: Session = Depends(get_db)) -> dict[str, Any]:
    return post_detail(db, post_changes.withdraw_correction(db, post_id, auth.operator.username))


@router.get("/post-changes")
def list_post_changes(status: str = Query("pending"), profile_id: int | None = None,
                      limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                      db: Session = Depends(get_db)) -> dict[str, Any]:
    query = select(PostChange)
    if (statuses := _statuses(status, ChangeStatus.ALL)) is not None:
        query = query.where(PostChange.status.in_(statuses))
    if profile_id:
        query = query.where(PostChange.profile_id == profile_id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.order_by(PostChange.created_at.desc()).limit(limit).offset(offset)).all()
    return {"items": [change_view(c) | {"post": post_summary(c.post)} for c in rows], "total": total,
            "counts": _counts(db, PostChange, profile_id)}


def _change_post(db: Session, change) -> dict[str, Any]:
    return post_detail(db, _get_post(db, change.post_id))


@router.patch("/post-changes/{change_id}")
def edit_post_change(change_id: str, data: ActionEditIn, auth: OperatorAuth = Depends(require_operator),
                     db: Session = Depends(get_db)) -> dict[str, Any]:
    return _change_post(db, post_changes.edit_change(db, change_id, auth.operator.username, data.text))


@router.post("/post-changes/{change_id}/approve")
def approve_post_change(change_id: str, data: ChangeApproveIn, auth: OperatorAuth = Depends(require_operator),
                        db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    change = post_changes.approve_change(ctx, db, change_id, auth.operator.username, data.comment, data.confirm)
    return _change_post(db, change)


@router.post("/post-changes/{change_id}/reject")
def reject_post_change(change_id: str, data: DecisionIn, auth: OperatorAuth = Depends(require_operator),
                       db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return _change_post(db, post_changes.reject_change(ctx, db, change_id, auth.operator.username, data.comment))


@router.post("/post-changes/{change_id}/retry")
def retry_post_change(change_id: str, auth: OperatorAuth = Depends(require_operator), db: Session = Depends(get_db),
                      ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return _change_post(db, post_changes.retry_change(ctx, db, change_id, auth.operator.username))


@router.get("/calendar")
def calendar(from_: str = Query(..., alias="from"), to: str = Query(...), profile_id: int | None = None,
             db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        start, end = parse_iso(from_), parse_iso(to)
    except ValueError:
        raise ApiError(422, "'from' and 'to' must be ISO 8601.", code="invalid_timestamp")
    when = func.coalesce(PostRequest.published_at, PostRequest.scheduled_at, PostRequest.suggested_at)
    query = select(PostRequest).where(when >= start, when < end,
                                      PostRequest.status.notin_((PostStatus.CANCELLED, PostStatus.REJECTED)))
    if profile_id:
        query = query.where(PostRequest.profile_id == profile_id)
    rows = db.scalars(query.options(selectinload(PostRequest.assets)).order_by(when)).all()
    return {"items": [calendar_item(p) for p in rows]}


# =========================================================================== actions

@router.get("/actions")
def list_actions(status: str = Query("pending"), profile_id: int | None = None,
                 limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                 db: Session = Depends(get_db)) -> dict[str, Any]:
    query = select(ActionRequest)
    if (statuses := _statuses(status, ActionStatus.ALL)) is not None:
        query = query.where(ActionRequest.status.in_(statuses))
    if profile_id:
        query = query.where(ActionRequest.profile_id == profile_id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.options(selectinload(ActionRequest.events)).order_by(ActionRequest.created_at.desc())
                      .limit(limit).offset(offset)).all()
    return {"items": [action_view(a, admin=True) for a in rows], "total": total,
            "counts": _counts(db, ActionRequest, profile_id)}


def _get_action(db: Session, action_id: str) -> ActionRequest:
    action = db.get(ActionRequest, action_id)
    if action is None:
        raise ApiError(404, "Interaction not found.", code="not_found")
    return action


@router.get("/actions/{action_id}")
def get_action(action_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return action_view(_get_action(db, action_id), admin=True)


@router.patch("/actions/{action_id}")
def edit_action(action_id: str, data: ActionEditIn, auth: OperatorAuth = Depends(require_operator),
                db: Session = Depends(get_db)) -> dict[str, Any]:
    return action_view(actions.edit_action(db, action_id, auth.operator.username, data.text), admin=True)


@router.post("/actions/{action_id}/approve")
def approve_action(action_id: str, data: DecisionIn, auth: OperatorAuth = Depends(require_operator),
                   db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return action_view(actions.approve_action(ctx, db, action_id, auth.operator.username, data.comment), admin=True)


@router.post("/actions/{action_id}/reject")
def reject_action(action_id: str, data: DecisionIn, auth: OperatorAuth = Depends(require_operator),
                  db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return action_view(actions.reject_action(ctx, db, action_id, auth.operator.username, data.comment), admin=True)


@router.post("/actions/{action_id}/retry")
def retry_action(action_id: str, auth: OperatorAuth = Depends(require_operator), db: Session = Depends(get_db),
                 ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return action_view(actions.retry_action(ctx, db, action_id, auth.operator.username), admin=True)


# =========================================================================== quarantine

@router.get("/quarantine")
def list_quarantine(status: str = Query("held"), profile_id: int | None = None,
                    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                    db: Session = Depends(get_db)) -> dict[str, Any]:
    query = select(QuarantineItem)
    if (statuses := _statuses(status, QuarantineStatus.ALL)) is not None:
        query = query.where(QuarantineItem.status.in_(statuses))
    if profile_id:
        query = query.where(QuarantineItem.profile_id == profile_id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.order_by(QuarantineItem.last_seen_at.desc()).limit(limit).offset(offset)).all()
    return {"items": [quarantine_view(i) for i in rows], "total": total,
            "counts": _counts(db, QuarantineItem, profile_id)}


def _decide_quarantine(db: Session, item_id: str, status: str, operator: str) -> dict[str, Any]:
    item = db.get(QuarantineItem, item_id)
    if item is None:
        raise ApiError(404, "Quarantine item not found.", code="not_found")
    item.status, item.decided_by, item.decided_at = status, operator, utcnow()
    db.commit()
    return quarantine_view(item)


@router.get("/quarantine/{item_id}")
def get_quarantine(item_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    item = db.get(QuarantineItem, item_id)
    if item is None:
        raise ApiError(404, "Quarantine item not found.", code="not_found")
    return quarantine_view(item)


@router.post("/quarantine/{item_id}/release")
def release_quarantine(item_id: str, auth: OperatorAuth = Depends(require_operator),
                       db: Session = Depends(get_db)) -> dict[str, Any]:
    return _decide_quarantine(db, item_id, QuarantineStatus.RELEASED, auth.operator.username)


@router.post("/quarantine/{item_id}/block")
def block_quarantine(item_id: str, auth: OperatorAuth = Depends(require_operator),
                     db: Session = Depends(get_db)) -> dict[str, Any]:
    return _decide_quarantine(db, item_id, QuarantineStatus.BLOCKED, auth.operator.username)


# =========================================================================== profiles

def _get_profile(db: Session, profile_id: int) -> Profile:
    profile = db.get(Profile, profile_id)
    if profile is None:
        raise ApiError(404, "Profile not found.", code="not_found")
    return profile


@router.get("/profiles")
def list_profiles(db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> list[dict[str, Any]]:
    profiles = db.scalars(select(Profile).order_by(func.lower(Profile.name))).all()
    return [profile_view(db, p, ctx.secrets) for p in profiles]


@router.post("/profiles", status_code=201)
def add_profile(data: ProfileIn, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return profile_view(db, create_profile(ctx, db, data), ctx.secrets)


@router.get("/profiles/{profile_id}")
def get_profile(profile_id: int, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return profile_view(db, _get_profile(db, profile_id), ctx.secrets)


@router.put("/profiles/{profile_id}")
def edit_profile(profile_id: int, data: ProfileIn, db: Session = Depends(get_db),
                 ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return profile_view(db, update_profile(ctx, db, _get_profile(db, profile_id), data), ctx.secrets)


@router.delete("/profiles/{profile_id}")
def remove_profile(profile_id: int, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    delete_profile(ctx, db, _get_profile(db, profile_id))
    return {"ok": True}


@router.post("/profiles/{profile_id}/test")
def test_profile(profile_id: int, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    profile = _get_profile(db, profile_id)
    try:
        account = instagram_errors(lambda: ctx.ig.check(profile))
    except ApiError as exc:
        return {"ok": False, "message": exc.message}
    return {"ok": True, "message": f"Connected as @{account.get('username')}.", "account": account}


@router.post("/profiles/{profile_id}/graph/verify")
def verify_graph_token(profile_id: int, db: Session = Depends(get_db),
                       ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """Official API: check the saved token (account, expected username, expiry) and store the account id."""
    profile = _get_profile(db, profile_id)
    result = tokens.verify(ctx, db, profile)
    db.refresh(profile)
    return result | {"profile": profile_view(db, profile, ctx.secrets)}


@router.post("/profiles/{profile_id}/graph/refresh")
def refresh_graph_token(profile_id: int, db: Session = Depends(get_db),
                        ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """Official API: refresh the saved token now (the worker also does it when due)."""
    profile = _get_profile(db, profile_id)
    if backend_of(profile) != "graph":
        raise ApiError(409, "This profile uses the Instagram app API, not the official API.", code="invalid_state")
    result = tokens.refresh(ctx, profile.id)
    db.refresh(profile)
    return result | {"profile": profile_view(db, profile, ctx.secrets)}


# =========================================================================== agents

def _get_agent(db: Session, agent_id: int) -> Agent:
    agent = db.get(Agent, agent_id)
    if agent is None:
        raise ApiError(404, "Agent not found.", code="not_found")
    return agent


@router.get("/agents")
def list_agents(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return [agent_view(a) for a in db.scalars(select(Agent).order_by(Agent.name)).all()]


@router.post("/agents", status_code=201)
def add_agent(data: AgentIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    return agent_view(save_agent(db, data))


@router.get("/agents/{agent_id}")
def get_agent(agent_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    return agent_view(_get_agent(db, agent_id))


@router.put("/agents/{agent_id}")
def edit_agent(agent_id: int, data: AgentIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    return agent_view(save_agent(db, data, _get_agent(db, agent_id)))


@router.delete("/agents/{agent_id}")
def remove_agent(agent_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    delete_agent(db, _get_agent(db, agent_id))
    return {"ok": True}


@router.post("/agents/{agent_id}/keys", status_code=201)
def add_key(agent_id: int, data: ApiKeyIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    key, full = create_api_key(db, _get_agent(db, agent_id), data.label)
    return {"key": full, "api_key": api_key_view(key)}


@router.delete("/agents/{agent_id}/keys/{key_id}")
def revoke_key(agent_id: int, key_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    key = db.get(ApiKey, key_id)
    if key is None or key.agent_id != agent_id:
        raise ApiError(404, "API key not found.", code="not_found")
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        db.commit()
    return api_key_view(key)


# =========================================================================== notification channels

def _get_channel(db: Session, channel_id: int) -> NotificationChannel:
    channel = db.get(NotificationChannel, channel_id)
    if channel is None:
        raise ApiError(404, "Channel not found.", code="not_found")
    return channel


@router.get("/channels")
def list_channels(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return [channel_view(c) for c in db.scalars(select(NotificationChannel).order_by(NotificationChannel.id)).all()]


@router.post("/channels", status_code=201)
def add_channel(data: ChannelIn, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return channel_view(save_channel(ctx, db, data))


@router.get("/channels/{channel_id}")
def get_channel(channel_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    return channel_view(_get_channel(db, channel_id))


@router.put("/channels/{channel_id}")
def edit_channel(channel_id: int, data: ChannelIn, db: Session = Depends(get_db),
                 ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return channel_view(save_channel(ctx, db, data, _get_channel(db, channel_id)))


@router.delete("/channels/{channel_id}")
def remove_channel(channel_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    db.delete(_get_channel(db, channel_id))
    db.commit()
    return {"ok": True}


@router.post("/channels/{channel_id}/test")
def test_channel(channel_id: int, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    channel = _get_channel(db, channel_id)
    try:
        ctx.notifications.send_test(db, channel)
    except Exception as exc:  # noqa: BLE001 - shown to the operator
        channel.last_status, channel.last_error, channel.last_sent_at = "error", str(exc)[:1000], utcnow()
        db.commit()
        return {"ok": False, "message": str(exc) or exc.__class__.__name__}
    channel.last_status, channel.last_error, channel.last_sent_at = "ok", None, utcnow()
    db.commit()
    return {"ok": True, "message": "Test notification delivered."}


# =========================================================================== settings

@router.get("/settings")
def get_settings(db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return {**get_runtime_settings(db), "public_url_env": ctx.config.public_url}


@router.put("/settings")
def put_settings(data: SettingsIn, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    url = data.dashboard_url.strip().rstrip("/")
    if url and not re.match(r"^https?://[^\s/$.?#].[^\s]*$", url, re.I):
        raise ApiError(422, "Dashboard URL must start with http:// or https://.", code="invalid_field",
                       field="dashboard_url")
    set_runtime_settings(db, {"dashboard_url": url})
    db.commit()
    return {**get_runtime_settings(db), "public_url_env": ctx.config.public_url}


# =========================================================================== media staging (Google Drive)

def _staging_errors(fn):
    try:
        return fn()
    except StagingError as exc:
        raise ApiError(409, str(exc), code="staging_error") from exc


@router.get("/staging")
def get_staging(db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return ctx.staging.public_view(db)


@router.put("/staging")
def put_staging(data: StagingIn, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.staging.update(db, client_id=data.client_id, client_secret=data.client_secret,
                       url_template=data.url_template)
    return ctx.staging.public_view(db)


@router.post("/staging/authorize")
def staging_authorize(db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """Start the Google consent (PKCE): open ``url``, then paste the redirected address into /complete."""
    return {"url": _staging_errors(lambda: ctx.staging.authorize_url(db))}


@router.post("/staging/authorize/complete")
def staging_complete(data: StagingCodeIn, db: Session = Depends(get_db),
                     ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    _staging_errors(lambda: ctx.staging.complete(db, data.code))
    return ctx.staging.public_view(db)


@router.post("/staging/disconnect")
def staging_disconnect(db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.staging.disconnect(db)
    return ctx.staging.public_view(db)


@router.post("/staging/test")
def staging_test(db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    """Stage a tiny JPEG, fetch its public URL, compare the bytes, unstage."""
    result = ctx.staging.test(db)
    return result | {"staging": ctx.staging.public_view(db)}


# =========================================================================== operators

@router.get("/operators")
def list_operators(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return [operator_view(o) for o in db.scalars(select(Operator).order_by(Operator.id)).all()]


@router.post("/operators", status_code=201)
def add_operator(data: OperatorIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    return operator_view(create_operator(db, data.username, data.password))


@router.delete("/operators/{operator_id}")
def remove_operator(operator_id: int, auth: OperatorAuth = Depends(require_operator),
                    db: Session = Depends(get_db)) -> dict[str, Any]:
    if operator_id == auth.operator.id:
        raise ApiError(409, "You cannot delete your own account.", code="invalid_state")
    operator = db.get(Operator, operator_id)
    if operator is None:
        raise ApiError(404, "Operator not found.", code="not_found")
    db.delete(operator)
    db.commit()
    return {"ok": True}


@router.post("/operators/{operator_id}/password")
def reset_operator_password(operator_id: int, data: OperatorPasswordIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    operator = db.get(Operator, operator_id)
    if operator is None:
        raise ApiError(404, "Operator not found.", code="not_found")
    operator.password_hash = hash_password(data.password)
    db.query(OperatorSession).filter(OperatorSession.operator_id == operator.id).delete()
    db.commit()
    return {"ok": True}
