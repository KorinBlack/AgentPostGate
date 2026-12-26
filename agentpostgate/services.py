"""Shared business logic: atomic transitions, profiles, API keys, notification channels, operators."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .context import AppContext
from .errors import ApiError
from .fields import validate_config
from .instagram.device import DeviceProfile
from .models import (
    ActionRequest,
    ActionStatus,
    Agent,
    ApiKey,
    NotificationChannel,
    Operator,
    PostRequest,
    PostStatus,
    Profile,
    UsageCounter,
)
from .notifiers import EVENT_TYPES
from .notifiers import REGISTRY as NOTIFIERS
from .schemas import AgentIn, ChannelIn, ProfileIn
from .security import generate_api_key, hash_password
from .utils import iso, utcnow

log = logging.getLogger("agentpostgate")

ACTION_TYPES = ("like", "unlike", "follow", "unfollow", "comment", "reply", "dm", "delete_comment")
DEFAULT_POLICIES: dict[str, dict[str, Any]] = {
    "like": {"mode": "direct", "daily_cap": 40},
    "unlike": {"mode": "direct", "daily_cap": 40},
    "follow": {"mode": "direct", "daily_cap": 15},
    "unfollow": {"mode": "direct", "daily_cap": 15},
    "comment": {"mode": "review", "daily_cap": 20},
    "reply": {"mode": "review", "daily_cap": 30},
    "dm": {"mode": "review", "daily_cap": 15},
    "delete_comment": {"mode": "review", "daily_cap": 10},
}
# Posts count against this cap too (scheduled publications per UTC day and profile).
POST_DAILY_CAP = 3


def agent_actor(agent, profile) -> str:
    """History actor for an agent working on a profile: ``agent:atlas@nova``."""
    name = getattr(agent, "name", None)
    return f"agent:{name}@{profile.name}" if name else f"agent:{profile.name}"


def policies_of(profile: Profile) -> dict[str, dict[str, Any]]:
    stored = profile.policies or {}
    return {t: dict(DEFAULT_POLICIES[t]) | dict(stored.get(t) or {}) for t in ACTION_TYPES}


def today() -> str:
    return date.today().isoformat()


def usage_today(db: Session, profile_id: int) -> dict[str, int]:
    rows = db.scalars(select(UsageCounter).where(UsageCounter.profile_id == profile_id,
                                                 UsageCounter.day == today())).all()
    return {r.type: r.count for r in rows}


def bump_usage(db: Session, profile_id: int, type_: str) -> None:
    row = db.scalar(select(UsageCounter).where(UsageCounter.profile_id == profile_id, UsageCounter.day == today(),
                                               UsageCounter.type == type_))
    if row is None:
        db.add(UsageCounter(profile_id=profile_id, day=today(), type=type_, count=1))
    else:
        row.count += 1


def transition(db: Session, model, obj_id: str, from_states: tuple[str, ...], values: dict[str, Any],
               action: str, noun: str):
    """Atomic status change: two operators (or the worker) can never both act on the same item."""
    result = db.execute(
        update(model)
        .where(model.id == obj_id, model.status.in_(from_states))
        .values(**values, updated_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    obj = db.get(model, obj_id)
    if obj is None:
        raise ApiError(404, f"{noun.capitalize()} not found.", code="not_found")
    if result.rowcount == 0:
        db.refresh(obj)
        raise ApiError(409, f"Cannot {action} a {noun} that is {obj.status}.", code="invalid_state",
                       current_status=obj.status)
    db.refresh(obj)
    return obj


# =========================================================================== profiles

def _clean_username(value: str) -> str:
    return (value or "").strip().lstrip("@").lower()


def _validate_profile(ctx: AppContext, db: Session, data: ProfileIn, existing: Profile | None) -> dict[str, Any]:
    name = data.name.strip()
    if not name:
        raise ApiError(422, "Name is required.", code="invalid_field", field="name")
    clash = db.scalar(select(Profile).where(func.lower(Profile.name) == name.lower()))
    if clash is not None and (existing is None or clash.id != existing.id):
        raise ApiError(409, f"A profile named {name!r} already exists.", code="duplicate", field="name")

    ig = data.instagram
    values: dict[str, Any] = {
        "name": name,
        "description": data.description.strip(),
        "enabled": data.enabled,
        "expected_username": _clean_username(ig.expected_username),
        "dry_run": ig.dry_run,
        "required_disclosure": data.required_disclosure.strip(),
        "notify_mode": data.notify_mode,
        "auto_captions": data.auto_captions,
    }
    if ig.device:
        try:
            values["device"] = DeviceProfile.from_dict(ig.device).to_dict()
        except (TypeError, ValueError) as exc:
            raise ApiError(422, f"Invalid device profile: {exc}", code="invalid_field", field="instagram.device")
    else:
        values["device"] = None

    if ig.session is None:
        values["ig_session"] = None
        values["ig_state"] = {}
        values["account"] = None
    elif ig.session.strip():
        raw = ig.session.strip()
        if not raw.split("%3A", 1)[0].split(":", 1)[0].isdigit():
            raise ApiError(422, "The sessionid must start with the account id (e.g. 1234567%3A...).",
                           code="invalid_field", field="instagram.session")
        values["ig_session"] = ctx.secrets.encrypt(raw)
        values["account"] = None

    unknown = sorted(set(data.policies) - set(ACTION_TYPES))
    if unknown:
        raise ApiError(422, f"Unknown action types: {', '.join(unknown)}.", code="invalid_field", field="policies")
    values["policies"] = {t: p.model_dump() for t, p in data.policies.items()}

    inbound = data.inbound.model_dump()
    key = inbound.pop("classifier_api_key")
    previous_key = (existing.inbound or {}).get("classifier_api_key", "") if existing else ""
    if key is None:
        inbound["classifier_api_key"] = ""
    elif key.strip():
        inbound["classifier_api_key"] = ctx.secrets.encrypt(key.strip())
    else:
        inbound["classifier_api_key"] = previous_key
    if inbound["classifier_mode"] != "off" and not (inbound["classifier_url"] and inbound["classifier_model"]):
        raise ApiError(422, "The classifier needs a URL and a model.", code="invalid_field",
                       field="inbound.classifier_url")
    values["inbound"] = inbound
    _graph_values(ctx, data, existing, values)
    return values


GRAPH_TOKEN_DAYS = 60  # long-lived tokens of both login flavours


def _graph_values(ctx: AppContext, data: ProfileIn, existing: Profile | None, values: dict[str, Any]) -> None:
    """Backend choice and official API settings (secrets write-only: '' keeps, null clears)."""
    backend = data.backend or (existing.backend if existing is not None else ctx.config.ig_backend)
    values["backend"] = backend
    if existing is not None and existing.backend != backend:
        values["account"] = None  # the account check belongs to the other backend
    if data.ai_label is not None:
        values["ai_label"] = data.ai_label
    elif existing is None:
        values["ai_label"] = True
    g = data.graph
    if g is None:
        return
    flavor = g.flavor or (existing.graph_flavor if existing is not None else "instagram")
    values["graph_flavor"] = flavor
    reset_identity = existing is not None and flavor != existing.graph_flavor
    if g.app_id is not None:
        app_id = g.app_id.strip()
        if app_id and not app_id.isdigit():
            raise ApiError(422, "The Meta app id is a number (App Dashboard › App settings › Basic).",
                           code="invalid_field", field="graph.app_id")
        values["graph_app_id"] = app_id or None
    if g.app_secret is None:
        values["graph_app_secret"] = None
    elif g.app_secret.strip():
        values["graph_app_secret"] = ctx.secrets.encrypt(g.app_secret.strip())
    if g.token is None:
        values.update(graph_token=None, graph_token_expires_at=None, graph_state=None)
        reset_identity = True
    elif g.token.strip():
        token = g.token.strip()
        if len(token) < 20 or any(ch.isspace() for ch in token):
            raise ApiError(422, "That does not look like an access token.", code="invalid_field", field="graph.token")
        now = utcnow()
        values.update(graph_token=ctx.secrets.encrypt(token),
                      graph_token_expires_at=now + timedelta(days=GRAPH_TOKEN_DAYS),
                      graph_state={"refreshed_at": iso(now), "expires_estimated": True})
        reset_identity = True
    if reset_identity:
        values["graph_user_id"] = None
        if backend == "graph":
            values["account"] = None


def create_profile(ctx: AppContext, db: Session, data: ProfileIn) -> Profile:
    profile = Profile(**_validate_profile(ctx, db, data, None))
    db.add(profile)
    db.commit()
    return profile


def update_profile(ctx: AppContext, db: Session, profile: Profile, data: ProfileIn) -> Profile:
    for key, value in _validate_profile(ctx, db, data, profile).items():
        setattr(profile, key, value)
    profile.updated_at = utcnow()
    db.commit()
    ctx.ig.invalidate(profile.id)
    return profile


def delete_profile(ctx: AppContext, db: Session, profile: Profile) -> None:
    open_posts = db.scalars(select(PostRequest).where(
        PostRequest.profile_id == profile.id,
        PostRequest.status.in_((PostStatus.PENDING, PostStatus.CHANGES_REQUESTED, PostStatus.APPROVED,
                                PostStatus.FAILED)))).all()
    for post in open_posts:
        post.status = PostStatus.CANCELLED
        post.updated_at = utcnow()
    open_actions = db.scalars(select(ActionRequest).where(
        ActionRequest.profile_id == profile.id,
        ActionRequest.status.in_((ActionStatus.PENDING, ActionStatus.APPROVED, ActionStatus.FAILED)))).all()
    for action in open_actions:
        action.status = ActionStatus.CANCELLED
        action.updated_at = utcnow()
    from .models import PostChange  # noqa: PLC0415

    for change in db.scalars(select(PostChange).where(PostChange.profile_id == profile.id,
                                                      PostChange.status.in_(("pending", "approved", "failed")))):
        change.status = "cancelled"
        change.updated_at = utcnow()
    ctx.ig.invalidate(profile.id)
    db.delete(profile)
    db.commit()


def create_api_key(db: Session, agent: Agent, label: str) -> tuple[ApiKey, str]:
    full, prefix, digest = generate_api_key()
    key = ApiKey(agent_id=agent.id, label=label.strip(), prefix=prefix, key_hash=digest)
    db.add(key)
    db.commit()
    return key, full


# =========================================================================== agents

def _agent_values(db: Session, data: AgentIn, existing: Agent | None) -> tuple[dict[str, Any], list[Profile]]:
    clash = db.scalar(select(Agent).where(func.lower(Agent.name) == data.name.lower()))
    if clash is not None and (existing is None or clash.id != existing.id):
        raise ApiError(409, f"An agent named {data.name!r} already exists.", code="duplicate", field="name")
    ids = sorted(set(data.profile_ids))
    profiles = list(db.scalars(select(Profile).where(Profile.id.in_(ids)))) if ids else []
    if len(profiles) != len(ids):
        raise ApiError(422, "Unknown profile in profile_ids.", code="invalid_field", field="profile_ids")
    return {"name": data.name, "description": data.description.strip(), "enabled": data.enabled}, profiles


def save_agent(db: Session, data: AgentIn, existing: Agent | None = None) -> Agent:
    values, profiles = _agent_values(db, data, existing)
    agent = existing or Agent()
    for key, value in values.items():
        setattr(agent, key, value)
    agent.profiles = profiles
    agent.updated_at = utcnow()
    if existing is None:
        db.add(agent)
    db.commit()
    return agent


def delete_agent(db: Session, agent: Agent) -> None:
    """Keys go with the agent; its posts, actions and changes keep ``agent_name``."""
    db.delete(agent)
    db.commit()


# =========================================================================== notification channels

def _validate_channel(ctx: AppContext, db: Session, data: ChannelIn, existing: NotificationChannel | None):
    if data.type not in NOTIFIERS:
        raise ApiError(422, f"Unknown channel type {data.type!r}.", code="invalid_field", field="type")
    events = [e for e in dict.fromkeys(data.events) if e]
    unknown = [e for e in events if e not in EVENT_TYPES]
    if unknown:
        raise ApiError(422, f"Unknown events: {', '.join(unknown)}.", code="invalid_field", field="events")
    if not events:
        raise ApiError(422, "Choose at least one event.", code="invalid_field", field="events")
    profile_ids = sorted(set(data.profile_ids))
    if profile_ids:
        found = set(db.scalars(select(Profile.id).where(Profile.id.in_(profile_ids))))
        if found != set(profile_ids):
            raise ApiError(422, "Unknown profile in the filter.", code="invalid_field", field="profile_ids")
    cls = NOTIFIERS[data.type]
    previous = existing.config if existing and existing.type == data.type else None
    return {
        "name": data.name.strip(),
        "type": data.type,
        "enabled": data.enabled,
        "config": validate_config(cls.fields, data.config, previous, ctx.secrets),
        "events": events,
        "profile_ids": profile_ids,
    }


def save_channel(ctx: AppContext, db: Session, data: ChannelIn,
                 existing: NotificationChannel | None = None) -> NotificationChannel:
    values = _validate_channel(ctx, db, data, existing)
    channel = existing or NotificationChannel()
    for key, value in values.items():
        setattr(channel, key, value)
    channel.updated_at = utcnow()
    if existing is None:
        db.add(channel)
    db.commit()
    return channel


# =========================================================================== operators

def create_operator(db: Session, username: str, password: str) -> Operator:
    if db.scalar(select(Operator).where(func.lower(Operator.username) == username.lower())):
        raise ApiError(409, f"Operator {username!r} already exists.", code="duplicate", field="username")
    operator = Operator(username=username, password_hash=hash_password(password))
    db.add(operator)
    db.commit()
    return operator
