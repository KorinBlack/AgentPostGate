"""JSON shapes returned by the agent and operator APIs (see SPEC.md)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .fields import public_config
from .backends import backend_label, backend_of, capabilities
from .inbound import DEFAULT_SETTINGS as INBOUND_DEFAULTS
from .models import (
    ActionRequest,
    Agent,
    ActionStatus,
    ApiKey,
    NotificationChannel,
    Operator,
    ChangeStatus,
    PostAsset,
    PostChange,
    PostRequest,
    PostStatus,
    Profile,
    QuarantineItem,
)
from .notifiers import EVENT_TYPES
from .notifiers import REGISTRY as NOTIFIERS
from .services import policies_of, usage_today
from .utils import iso, truncate


def _events(events) -> list[dict[str, Any]]:
    return [{"type": e.type, "actor": e.actor, "message": e.message, "created_at": iso(e.created_at)} for e in events]


def _profile_ref(profile_id: int | None, name: str) -> dict[str, Any]:
    return {"id": profile_id, "name": name}


def _captions_effective(db: Session, post: PostRequest) -> bool | None:
    """Whether a reel will ask Instagram for auto captions (post override, else the profile default)."""
    if post.kind != "reel":
        return None
    profile = db.get(Profile, post.profile_id) if post.profile_id else None
    if profile is not None and backend_of(profile) == "graph":
        return False  # the official API has no auto-captions option
    if post.auto_captions is not None:
        return post.auto_captions
    return bool(profile.auto_captions) if profile else True


def _backend_notes(db: Session, post: PostRequest) -> list[str]:
    """Warnings that depend on the profile's current backend (shown to the reviewer, not stored)."""
    profile = db.get(Profile, post.profile_id) if post.profile_id else None
    if profile is None or backend_of(profile) != "graph" or post.kind != "reel":
        return []
    notes = []
    if any(post.alt_texts or []):
        notes.append("Official Instagram API: reels take no alt text, so this one will not be sent.")
    notes.append("Official Instagram API: no auto-captions option exists; captions are not requested.")
    return notes


def _agent_ref(obj) -> dict[str, Any] | None:
    """`{id, name}` of the agent that created an item; id is null once the agent is deleted."""
    name = getattr(obj, "agent_name", None)
    return {"id": getattr(obj, "agent_id", None), "name": name} if name else None


# =========================================================================== posts

def _asset(post: PostRequest, a: PostAsset, *, admin: bool) -> dict[str, Any]:
    out = {"id": a.id, "role": a.role, "position": a.position, "filename": a.filename,
           "content_type": a.content_type, "size": a.size, "width": a.width, "height": a.height,
           "duration": a.duration, "generated": a.generated}
    if admin:
        out["url"] = f"/api/admin/posts/{post.id}/assets/{a.id}"
    return out


def _thumb(post: PostRequest) -> str | None:
    asset = post.cover_asset or next((a for a in post.media_assets if a.content_type.startswith("image/")), None)
    return f"/api/admin/posts/{post.id}/assets/{asset.id}" if asset else None


def change_view(change: PostChange) -> dict[str, Any]:
    return {
        "id": change.id,
        "post_id": change.post_id,
        "type": change.type,
        "status": change.status,
        "final": change.status in ChangeStatus.FINAL,
        "origin": change.origin,
        "agent": _agent_ref(change),
        "requested_by": change.requested_by,
        "text": change.text,
        "text_original": change.text_original,
        "text_edited": (change.text or "") != (change.text_original or ""),
        "current_caption": change.current_caption,
        "reason": change.reason,
        "decision_comment": change.decision_comment,
        "decided_by": change.decided_by,
        "decided_at": iso(change.decided_at),
        "result": change.result,
        "error": change.last_error,
        "executed_at": iso(change.executed_at),
        "created_at": iso(change.created_at),
        "updated_at": iso(change.updated_at),
    }


def _correction(post: PostRequest) -> dict[str, Any] | None:
    return dict(post.correction) if post.correction else None


def post_for_agent(post: PostRequest) -> dict[str, Any]:
    return {
        "id": post.id,
        "profile": _profile_ref(post.profile_id, post.profile_name),
        "agent": _agent_ref(post),
        "status": post.status,
        "final": post.status in PostStatus.FINAL,
        "kind": post.kind,
        "caption": post.caption,
        "caption_edited": post.caption != post.caption_original,
        "alt_texts": post.alt_texts or [],
        "share_to_feed": post.share_to_feed,
        "auto_captions": post.auto_captions,
        "suggested_at": iso(post.suggested_at),
        "scheduled_at": iso(post.scheduled_at),
        "published_at": iso(post.published_at),
        "instagram": post.instagram,
        "visibility": post.visibility,
        "correction": _correction(post),
        "changes": [change_view(c) for c in post.changes],
        "comment": post.agent_comment,
        "decision_comment": post.decision_comment,
        "decided_by": post.decided_by,
        "error": post.last_error,
        "metadata": post.request_metadata or {},
        "slot": post.slot,
        "supersedes": post.supersedes_id,
        "superseded_by": post.superseded_by_id,
        "assets": [_asset(post, a, admin=False) for a in post.assets],
        "checks": {"warnings": post.warnings or []},
        "created_at": iso(post.created_at),
        "updated_at": iso(post.updated_at),
    }


def post_summary(post: PostRequest) -> dict[str, Any]:
    first = (post.caption or "").strip()
    return {
        "id": post.id,
        "profile": _profile_ref(post.profile_id, post.profile_name),
        "agent": _agent_ref(post),
        "status": post.status,
        "kind": post.kind,
        "caption_preview": truncate(" ".join(first.split()), 140),
        "slot": post.slot,
        "scheduled_at": iso(post.scheduled_at),
        "suggested_at": iso(post.suggested_at),
        "published_at": iso(post.published_at),
        "thumb_url": _thumb(post),
        "media_count": len(post.media_assets),
        "caption_edited": post.caption != post.caption_original,
        "visibility": post.visibility,
        "correction_status": (post.correction or {}).get("status"),
        "pending_changes": sum(1 for c in post.changes if c.status == ChangeStatus.PENDING),
        "created_at": iso(post.created_at),
        "updated_at": iso(post.updated_at),
    }


def _hashes(post: PostRequest, role: str) -> list[str]:
    return [a.sha256 for a in post.assets if a.role == role]


def previous_version(db: Session, post: PostRequest) -> dict[str, Any] | None:
    """What this revision changed compared with the version it replaces (for the reviewer)."""
    if not post.supersedes_id:
        return None
    prev = db.get(PostRequest, post.supersedes_id)
    if prev is None:
        return None
    return {
        "id": prev.id,
        "status": prev.status,
        "caption": prev.caption,
        "caption_edited_by_operator": prev.caption != prev.caption_original,
        "alt_texts": prev.alt_texts or [],
        "decision_comment": prev.decision_comment,
        "decided_by": prev.decided_by,
        "correction_comment": (prev.correction or {}).get("comment"),
        "correction_requested_by": (prev.correction or {}).get("requested_by"),
        "media_changed": _hashes(prev, "media") != _hashes(post, "media"),
        "cover_changed": _hashes(prev, "cover") != _hashes(post, "cover"),
        "caption_changed": prev.caption != post.caption,
        "alt_texts_changed": (prev.alt_texts or []) != (post.alt_texts or []),
    }


def post_detail(db: Session, post: PostRequest) -> dict[str, Any]:
    return post_summary(post) | {
        "previous": previous_version(db, post),
        "correction": _correction(post),
        "changes": [change_view(c) for c in post.changes],
        "final": post.status in PostStatus.FINAL,
        "caption": post.caption,
        "caption_original": post.caption_original,
        "alt_texts": post.alt_texts or [],
        "share_to_feed": post.share_to_feed,
        "auto_captions": post.auto_captions,
        "auto_captions_effective": _captions_effective(db, post),
        "comment": post.agent_comment,
        "metadata": post.request_metadata or {},
        "decided_by": post.decided_by,
        "decided_at": iso(post.decided_at),
        "decision_comment": post.decision_comment,
        "instagram": post.instagram,
        "error": post.last_error,
        "attempts": post.attempts,
        "supersedes": post.supersedes_id,
        "superseded_by": post.superseded_by_id,
        "assets": [_asset(post, a, admin=True) for a in post.assets],
        "checks": {"warnings": (post.warnings or []) + _backend_notes(db, post)},
        "events": _events(post.events),
    }


def calendar_item(post: PostRequest) -> dict[str, Any]:
    if post.published_at:
        date, kind = post.published_at, "published"
    elif post.scheduled_at:
        date, kind = post.scheduled_at, "scheduled"
    else:
        date, kind = post.suggested_at, "suggested"
    s = post_summary(post)
    return {"id": post.id, "kind": post.kind, "status": post.status, "date": iso(date), "date_kind": kind,
            "caption_preview": s["caption_preview"], "thumb_url": s["thumb_url"], "slot": post.slot,
            "profile": s["profile"]}


# =========================================================================== actions

def action_view(action: ActionRequest, *, admin: bool) -> dict[str, Any]:
    out = {
        "id": action.id,
        "type": action.type,
        "profile": _profile_ref(action.profile_id, action.profile_name),
        "agent": _agent_ref(action),
        "status": action.status,
        "final": action.status in ActionStatus.FINAL,
        "policy": action.policy,
        "target": {k: v for k, v in (action.target or {}).items() if k != "media_owner_pk"},
        "text": action.text,
        "text_edited": (action.text or "") != (action.text_original or ""),
        "reason": action.reason,
        "decision_comment": action.decision_comment,
        "decided_by": action.decided_by,
        "decided_at": iso(action.decided_at),
        "result": action.result,
        "error": action.last_error,
        "executed_at": iso(action.executed_at),
        "created_at": iso(action.created_at),
        "updated_at": iso(action.updated_at),
    }
    if admin:
        out |= {"context": action.context,
                "text_original": action.text_original, "events": _events(action.events)}
    return out


# =========================================================================== quarantine

def quarantine_view(item: QuarantineItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "profile": _profile_ref(item.profile_id, item.profile_name),
        "status": item.status,
        "source": item.source,
        "ref": item.ref or {},
        "author": item.author,
        "text": item.text,
        "score": item.score,
        "reasons": item.reasons or [],
        "seen_count": item.seen_count,
        "first_seen_at": iso(item.first_seen_at),
        "last_seen_at": iso(item.last_seen_at),
        "decided_by": item.decided_by,
        "decided_at": iso(item.decided_at),
    }


# =========================================================================== profiles

def api_key_view(key: ApiKey) -> dict[str, Any]:
    return {
        "id": key.id,
        "label": key.label,
        "prefix": key.prefix,
        "hint": f"apg_{key.prefix}_…",
        "created_at": iso(key.created_at),
        "last_used_at": iso(key.last_used_at),
        "revoked_at": iso(key.revoked_at),
    }


def _inbound_public(profile: Profile) -> dict[str, Any]:
    settings = dict(INBOUND_DEFAULTS) | dict(profile.inbound or {})
    key = settings.pop("classifier_api_key", "")
    return settings | {"classifier_key_set": bool(key)}


def secret_hint(secrets, stored: str | None) -> dict[str, Any]:
    """`{configured, last4}` for a stored secret: never the secret itself."""
    if not stored:
        return {"configured": False, "last4": None}
    try:
        plain = secrets.decrypt(stored) if secrets is not None else ""
    except ValueError:
        plain = ""
    return {"configured": True, "last4": plain[-4:] if len(plain) >= 12 else None}


def graph_view(db: Session, profile: Profile, secrets=None) -> dict[str, Any]:
    """Official API settings of a profile, without secrets."""
    from .staging import stager_status  # noqa: PLC0415 - import cycle

    state = dict(profile.graph_state or {})
    return {
        "flavor": profile.graph_flavor or "instagram",
        "token": secret_hint(secrets, profile.graph_token),
        "token_expires_at": iso(profile.graph_token_expires_at),
        "token_expires_estimated": bool(state.get("expires_estimated")),
        "token_refreshed_at": state.get("refreshed_at"),
        "token_refresh_error": state.get("last_error"),
        "token_refresh_attempt_at": state.get("last_attempt_at"),
        "token_invalid": state.get("invalid"),
        "token_never_expires": bool(state.get("never_expires")),
        "token_verified_at": state.get("verified_at"),
        "user_id": profile.graph_user_id,
        "app_id": profile.graph_app_id,
        "app_secret": secret_hint(secrets, profile.graph_app_secret),
        "stager_ready": stager_status(db)["ready"],
    }


def profile_view(db: Session, profile: Profile, secrets=None) -> dict[str, Any]:
    caps = capabilities(profile)
    return {
        "id": profile.id,
        "name": profile.name,
        "description": profile.description,
        "enabled": profile.enabled,
        "instagram": {"expected_username": profile.expected_username, "session_set": bool(profile.ig_session),
                      "device": profile.device, "dry_run": profile.dry_run},
        "backend": backend_of(profile),
        "backend_label": backend_label(profile),
        "graph": graph_view(db, profile, secrets),
        "ai_label": bool(profile.ai_label if profile.ai_label is not None else True),
        "available_action_types": caps["actions"],
        "available_change_types": caps["changes"],
        "policies": policies_of(profile),
        "inbound": _inbound_public(profile),
        "required_disclosure": profile.required_disclosure,
        "auto_captions": bool(profile.auto_captions),
        "account": profile.account,
        "usage_today": usage_today(db, profile.id),
        "agents": [{"id": a.id, "name": a.name, "enabled": a.enabled} for a in profile.agents],
        "notify_mode": profile.notify_mode or "add",
        "notifications": notification_coverage(db, profile),
        "created_at": iso(profile.created_at),
        "updated_at": iso(profile.updated_at),
    }


def notification_coverage(db: Session, profile: Profile) -> dict[str, Any]:
    channels = [c for c in db.scalars(select(NotificationChannel).order_by(NotificationChannel.id)) if c.enabled]
    global_ = [c for c in channels if not c.profile_ids]
    own = [c for c in channels if profile.id in (c.profile_ids or [])]
    mode = profile.notify_mode or "add"
    reaching = own + (global_ if mode == "add" else [])
    covered = {e for c in reaching for e in (c.events or [])}
    return {
        "mode": mode,
        "global_channels": len(global_),
        "profile_channels": [{"id": c.id, "name": c.name, "events": c.events or []} for c in own],
        "uncovered_events": [e for e in EVENT_TYPES if e not in covered],
    }


def agent_view(agent: Agent) -> dict[str, Any]:
    return {
        "id": agent.id,
        "name": agent.name,
        "description": agent.description,
        "enabled": agent.enabled,
        "profiles": [{"id": p.id, "name": p.name} for p in agent.profiles],
        "api_keys": [api_key_view(k) for k in agent.api_keys],
        "last_seen_at": iso(agent.last_seen_at),
        "created_at": iso(agent.created_at),
        "updated_at": iso(agent.updated_at),
    }


def profile_for_agent(db: Session, profile: Profile) -> dict[str, Any]:
    used = usage_today(db, profile.id)
    caps = capabilities(profile)
    return {
        "name": profile.name,
        "description": profile.description,
        "instagram_username": (profile.account or {}).get("username") or profile.expected_username or None,
        "dry_run": profile.dry_run,
        "backend": backend_of(profile),
        "backend_label": backend_label(profile),
        "available_action_types": caps["actions"],
        "available_change_types": caps["changes"],
        "available_reads": caps["reads"],
        "required_disclosure": profile.required_disclosure or None,
        "auto_captions": bool(profile.auto_captions) if backend_of(profile) == "app" else False,
        "ai_label": bool(profile.ai_label) if backend_of(profile) == "graph" else None,
        "policies": {t: p | {"used_today": used.get(t, 0)} for t, p in policies_of(profile).items()},
        "posts_published_today": used.get("post", 0),
        "inbound_filter": bool((profile.inbound or {}).get("enabled", True)),
    }


def channel_view(channel: NotificationChannel) -> dict[str, Any]:
    cls = NOTIFIERS.get(channel.type)
    return {
        "id": channel.id,
        "name": channel.name,
        "type": channel.type,
        "type_label": cls.label if cls else channel.type,
        "enabled": channel.enabled,
        "config": public_config(cls.fields, channel.config or {}) if cls else {},
        "events": channel.events or [],
        "profile_ids": channel.profile_ids or [],
        "last_status": channel.last_status,
        "last_error": channel.last_error,
        "last_sent_at": iso(channel.last_sent_at),
        "created_at": iso(channel.created_at),
    }


def operator_view(op: Operator) -> dict[str, Any]:
    return {
        "id": op.id,
        "username": op.username,
        "created_at": iso(op.created_at),
        "last_login_at": iso(op.last_login_at),
    }
