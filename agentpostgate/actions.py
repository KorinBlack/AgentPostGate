"""Interactions: direct (worker, within daily caps) or reviewed by an operator first."""

from __future__ import annotations

import logging
import random
import time
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .backends import available_actions, backend_label, backend_of, has_credentials
from .context import AppContext
from .errors import ApiError
from .instagram.client import InstagramError
from .models import ActionEvent, ActionRequest, ActionStatus, Profile
from .schemas import ActionSubmit
from .services import agent_actor, bump_usage, policies_of, today, transition, usage_today
from .utils import utcnow

log = logging.getLogger("agentpostgate")

WRITE_GAP = (25.0, 70.0)
TEXT_TYPES = {"comment", "reply", "dm"}
REQUIRED: dict[str, tuple[str, ...]] = {
    "like": ("media_id",), "unlike": ("media_id",), "follow": ("user_id",), "unfollow": ("user_id",),
    "comment": ("media_id", "text"), "reply": ("media_id", "comment_id", "text"), "dm": ("thread_id", "text"),
    "delete_comment": ("media_id", "comment_id"),
}


def _event(action_id: str, type_: str, actor: str, message: str | None = None) -> ActionEvent:
    return ActionEvent(action_id=action_id, type=type_, actor=actor, message=message)


def queued_today(db: Session, profile_id: int, type_: str) -> int:
    start = datetime.combine(datetime.fromisoformat(today()), datetime.min.time())
    return db.scalar(select(func.count(ActionRequest.id)).where(
        ActionRequest.profile_id == profile_id, ActionRequest.type == type_,
        ActionRequest.status.in_((ActionStatus.APPROVED, ActionStatus.EXECUTING)),
        ActionRequest.created_at >= start)) or 0


def _context(ctx: AppContext, profile: Profile, data: ActionSubmit) -> tuple[dict, dict | None]:
    """Target details and what the agent replies to, read by the gate itself (never trusted from the agent)."""
    target = {k: v for k, v in {"media_id": data.media_id, "user_id": data.user_id, "thread_id": data.thread_id,
                                "comment_id": data.comment_id}.items() if v}
    context = None
    if profile.dry_run and not has_credentials(profile):
        return target, None
    try:
        with ctx.ig.use(profile) as client:
            if data.media_id and data.type in ("comment", "reply", "delete_comment"):
                info = client.media_info(data.media_id)
                target["media_code"] = info.get("code")
                target["media_owner_pk"] = info.get("author_pk") or info.get("_owner_pk") or None
                target["username"] = info.get("author")
                if data.type == "comment":
                    context = {"kind": "media", "author": info.get("author"), "text": info.get("caption") or ""}
            if data.comment_id and data.type in ("reply", "delete_comment"):
                found = client.media_comments(data.media_id)
                match = next((c for c in found.get("comments") or [] if c.get("pk") == str(data.comment_id)), None)
                context = ({"kind": "comment", "author": match.get("author"), "text": match.get("text") or ""}
                           if match else {"kind": "comment", "author": None, "text": "(comment not found on the "
                                                                                    "first page)"})
            if data.user_id and data.type in ("follow", "unfollow"):
                user = client.user_info(data.user_id)
                target["username"] = user.get("username")
            if data.thread_id and data.type == "dm":
                thread = client.direct_thread(data.thread_id)
                target["username"] = ", ".join(thread.get("users") or [])
                last = next((m for m in thread.get("messages") or [] if m.get("from") != "me" and m.get("text")),
                            None)
                context = {"kind": "thread", "author": target["username"], "text": (last or {}).get("text") or ""}
                if thread.get("reply_window_open") is False:
                    raise ApiError(409, "The official Instagram API only allows replies within 24 hours of the "
                                        "person's last message: this conversation's window is closed.",
                                   code="messaging_window_closed")
    except InstagramError as exc:
        context = {"kind": "error", "author": None, "text": f"The gate could not read the target: {exc}"}
    return target, context


def create_action(ctx: AppContext, db: Session, profile: Profile, api_key_id: int | None,
                  data: ActionSubmit, *, agent=None) -> ActionRequest:
    if data.type not in available_actions(profile):
        raise ApiError(409, f"{data.type} is not available with the {backend_label(profile)} that profile "
                            f"{profile.name!r} uses. Available: {', '.join(available_actions(profile))}.",
                       code="unsupported_by_backend")
    missing = [f for f in REQUIRED[data.type] if not getattr(data, f)]
    if missing:
        raise ApiError(422, f"{data.type} needs: {', '.join(missing)}.", code="invalid_field", field=missing[0])
    text = (data.text or "").strip() or None
    if data.type in TEXT_TYPES and not text:
        raise ApiError(422, f"{data.type} needs a text.", code="invalid_field", field="text")
    if data.type not in TEXT_TYPES:
        text = None
    policy = policies_of(profile)[data.type]
    if policy["mode"] == "off":
        raise ApiError(403, f"{data.type} is disabled for this profile.", code="action_disabled")
    used = usage_today(db, profile.id).get(data.type, 0) + queued_today(db, profile.id, data.type)
    if used >= int(policy["daily_cap"]):
        raise ApiError(429, f"Daily cap reached for {data.type} ({used}/{policy['daily_cap']}). Try tomorrow.",
                       code="daily_cap")
    target, context = _context(ctx, profile, data)
    if backend_of(profile) == "graph":
        db.refresh(profile)  # the pool may have just recorded the account
    if data.type == "delete_comment" and target.get("media_owner_pk") and \
            target["media_owner_pk"] != str((profile.account or {}).get("pk") or ""):
        raise ApiError(403, "Comments can only be deleted under the profile's own posts.", code="not_own_media")
    direct = policy["mode"] == "direct"
    now = utcnow()
    action = ActionRequest(profile_id=profile.id, profile_name=profile.name, api_key_id=api_key_id, type=data.type,
                           agent_id=getattr(agent, "id", None), agent_name=getattr(agent, "name", None),
                           status=ActionStatus.APPROVED if direct else ActionStatus.PENDING,
                           policy="direct" if direct else "review", target=target, context=context, text=text,
                           text_original=text, reason=data.reason.strip(), created_at=now, updated_at=now)
    db.add(action)
    db.flush()
    action.events.append(_event(action.id, "created", agent_actor(agent, profile),
                                "Queued (direct policy)." if direct else "Waiting for review."))
    db.commit()
    if direct:
        ctx.worker.wake()
    else:
        ctx.notifications.emit(db, "action.created", action)
    return action


def wait_for(ctx: AppContext, db: Session, action: ActionRequest, seconds: float) -> ActionRequest:
    deadline = time.monotonic() + seconds
    while action.status in (ActionStatus.APPROVED, ActionStatus.EXECUTING) and time.monotonic() < deadline:
        time.sleep(0.5)
        db.refresh(action)
    return action


# =========================================================================== operator decisions

def edit_action(db: Session, action_id: str, operator: str, text: str) -> ActionRequest:
    action = db.get(ActionRequest, action_id)
    if action is None:
        raise ApiError(404, "Interaction not found.", code="not_found")
    if action.status != ActionStatus.PENDING or action.type not in TEXT_TYPES:
        raise ApiError(409, "Only the text of a pending comment, reply or DM can be edited.", code="invalid_state")
    text = text.strip()
    if text != action.text:
        action.text = text
        action.updated_at = utcnow()
        db.add(_event(action.id, "edited", f"operator:{operator}", f"Text edited ({len(text)} characters)."))
        db.commit()
    return action


def approve_action(ctx: AppContext, db: Session, action_id: str, operator: str, comment: str | None) -> ActionRequest:
    action = transition(db, ActionRequest, action_id, (ActionStatus.PENDING,), {
        "status": ActionStatus.APPROVED, "decided_at": utcnow(), "decided_by": operator,
        "decision_comment": (comment or "").strip() or None}, "approve", "interaction")
    db.add(_event(action.id, "approved", f"operator:{operator}", action.decision_comment))
    db.commit()
    ctx.worker.wake()
    return action


def reject_action(ctx: AppContext, db: Session, action_id: str, operator: str, comment: str | None) -> ActionRequest:
    action = transition(db, ActionRequest, action_id, (ActionStatus.PENDING, ActionStatus.FAILED), {
        "status": ActionStatus.REJECTED, "decided_at": utcnow(), "decided_by": operator,
        "decision_comment": (comment or "").strip() or None}, "reject", "interaction")
    db.add(_event(action.id, "rejected", f"operator:{operator}", action.decision_comment))
    db.commit()
    return action


def retry_action(ctx: AppContext, db: Session, action_id: str, operator: str) -> ActionRequest:
    action = transition(db, ActionRequest, action_id, (ActionStatus.FAILED,), {"status": ActionStatus.APPROVED},
                        "retry", "interaction")
    db.add(_event(action.id, "retried", f"operator:{operator}"))
    db.commit()
    ctx.worker.wake()
    return action


def cancel_action(ctx: AppContext, db: Session, action_id: str, profile_ids: set[int], agent=None) -> ActionRequest:
    action = db.get(ActionRequest, action_id)
    if action is None or action.profile_id not in profile_ids:
        raise ApiError(404, "Interaction not found.", code="not_found")
    action = transition(db, ActionRequest, action_id, (ActionStatus.PENDING,), {"status": ActionStatus.CANCELLED},
                        "cancel", "interaction")
    profile = db.get(Profile, action.profile_id)
    db.add(_event(action.id, "cancelled", agent_actor(agent, profile), "Withdrawn by the agent."))
    db.commit()
    return action


# =========================================================================== execution (worker)

def write_allowed(profile: Profile) -> bool:
    if profile.last_write_at is None:
        return True
    return utcnow() >= profile.last_write_at + timedelta(seconds=profile.next_write_gap or 0)


def mark_write(profile: Profile, rng: random.Random | None = None) -> None:
    profile.last_write_at = utcnow()
    profile.next_write_gap = (rng or random).uniform(*WRITE_GAP)


def next_action(db: Session, profile_id: int) -> ActionRequest | None:
    return db.scalar(select(ActionRequest).where(ActionRequest.profile_id == profile_id,
                                                 ActionRequest.status == ActionStatus.APPROVED)
                     .order_by(ActionRequest.created_at).limit(1))


def _run(client, action: ActionRequest) -> dict[str, Any]:
    """Execute an approved action with the profile's backend."""
    t = action.target or {}
    if action.type in ("like", "unlike"):
        return client.like(t["media_id"], action.type == "like")
    if action.type in ("follow", "unfollow"):
        return client.follow(t["user_id"], action.type == "follow")
    if action.type == "comment":
        return client.comment(t["media_id"], action.text or "")
    if action.type == "reply":
        return client.comment(t["media_id"], action.text or "", reply_to=t["comment_id"])
    if action.type == "dm":
        return client.send_direct_text(t["thread_id"], action.text or "")
    if action.type == "delete_comment":
        info = client.media_info(t["media_id"])
        if (info.get("author_pk") or info.get("_owner_pk")) != client.user_id:
            raise InstagramError("This post is not the profile's own: comment not deleted.")
        return client.delete_comment(t["media_id"], t["comment_id"])
    raise InstagramError(f"Unknown action type {action.type}")


def execute_action(ctx: AppContext, db: Session, action_id: str) -> ActionRequest:
    action = db.get(ActionRequest, action_id)
    profile = db.get(Profile, action.profile_id) if action and action.profile_id else None
    if action is None or profile is None:
        raise ApiError(404, "Interaction not found.", code="not_found")
    cap = int(policies_of(profile)[action.type]["daily_cap"])
    if usage_today(db, profile.id).get(action.type, 0) >= cap:
        return action  # stays queued until tomorrow
    action = transition(db, ActionRequest, action_id, (ActionStatus.APPROVED,), {"status": ActionStatus.EXECUTING},
                        "execute", "interaction")
    db.commit()
    try:
        if not profile.enabled:
            raise InstagramError(f"Profile {profile.name!r} is disabled.")
        if profile.dry_run:
            result = {"dry_run": True}
        else:
            with ctx.ig.use(profile) as client:
                result = _run(client, action)
    except Exception as exc:  # noqa: BLE001 - reported to the operator and the agent
        log.warning("Interaction %s failed: %s", action.id, exc)
        action.status = ActionStatus.FAILED
        action.last_error = str(exc) or exc.__class__.__name__
        action.attempts += 1
        action.updated_at = utcnow()
        mark_write(profile)
        db.add(_event(action.id, "failed", "system", action.last_error))
        db.commit()
        ctx.notifications.emit(db, "action.failed", action)
        return action
    now = utcnow()
    action.status = ActionStatus.DONE
    action.result = result
    action.executed_at = now
    action.attempts += 1
    action.updated_at = now
    mark_write(profile)
    bump_usage(db, profile.id, action.type)
    db.add(_event(action.id, "done", "system", "Dry run: nothing was sent." if result.get("dry_run") else None))
    db.commit()
    return action
