from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import timedelta
from typing import Iterator

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..context import AppContext
from ..errors import ApiError
from ..models import Agent, ApiKey, Operator, OperatorSession, Profile
from ..security import hash_token, parse_api_key
from ..utils import utcnow

SESSION_COOKIE = "apg_session"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def get_db(ctx: AppContext = Depends(get_ctx)) -> Iterator[Session]:
    db = ctx.SessionLocal()
    try:
        yield db
    finally:
        db.close()


# --------------------------------------------------------------------------- agents


PROFILE_HEADER = "X-APG-Profile"


@dataclass
class AgentAuth:
    agent: Agent
    key: ApiKey
    profiles: list[Profile]
    requested: str | None  # X-APG-Profile, if sent

    @property
    def profile_ids(self) -> set[int]:
        return {p.id for p in self.profiles}

    def can(self, profile_id: int | None) -> bool:
        return profile_id is not None and profile_id in self.profile_ids

    def scope(self) -> list[int]:
        """Profile IDs a list endpoint covers: the requested one, or all the agent's profiles."""
        return [self.profile.id] if self.requested else sorted(self.profile_ids)

    @property
    def profile(self) -> Profile:
        """The profile this request acts on (header, or the only one)."""
        if self.requested:
            wanted = self.requested.strip().lower()
            match = next((p for p in self.profiles if p.name.lower() == wanted or str(p.id) == wanted), None)
            if match is None:
                raise ApiError(403, f"Profile {self.requested!r} is not available to agent {self.agent.name!r}.",
                               code="profile_forbidden")
        elif len(self.profiles) == 1:
            match = self.profiles[0]
        elif not self.profiles:
            raise ApiError(403, f"Agent {self.agent.name!r} is not enabled on any profile.",
                           code="profile_forbidden")
        else:
            names = ", ".join(p.name for p in self.profiles)
            raise ApiError(400, f"Choose a profile with the {PROFILE_HEADER} header: {names}.",
                           code="profile_required")
        if not match.enabled:
            raise ApiError(403, f"Profile {match.name!r} is disabled.", code="profile_disabled")
        return match

    def actor(self, profile: Profile) -> str:
        return f"agent:{self.agent.name}@{profile.name}"


def _extract_api_key(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("x-api-key", "").strip() or None


def require_agent(request: Request, db: Session = Depends(get_db)) -> AgentAuth:
    token = _extract_api_key(request)
    if not token:
        raise ApiError(401, "Missing API key. Send 'Authorization: Bearer <key>'.", code="unauthorized")
    prefix = parse_api_key(token)
    key = db.scalar(select(ApiKey).where(ApiKey.prefix == prefix)) if prefix else None
    if key is None or key.revoked_at is not None or not hmac.compare_digest(key.key_hash, hash_token(token)):
        raise ApiError(401, "Invalid or revoked API key.", code="unauthorized")
    agent = key.agent
    if not agent.enabled:
        raise ApiError(403, f"Agent {agent.name!r} is disabled.", code="agent_disabled")
    now = utcnow()
    if key.last_used_at is None or now - key.last_used_at > timedelta(seconds=60):
        key.last_used_at = now
        agent.last_seen_at = now
        db.commit()
    requested = request.headers.get(PROFILE_HEADER, "").strip() or None
    return AgentAuth(agent=agent, key=key, profiles=list(agent.profiles), requested=requested)


# --------------------------------------------------------------------------- operators


@dataclass
class OperatorAuth:
    operator: Operator
    session: OperatorSession


def require_operator(request: Request, db: Session = Depends(get_db), ctx: AppContext = Depends(get_ctx)) -> OperatorAuth:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise ApiError(401, "Not signed in.", code="unauthorized")
    session = db.scalar(select(OperatorSession).where(OperatorSession.token_hash == hash_token(token)))
    now = utcnow()
    if session is None or session.expires_at < now:
        raise ApiError(401, "Your session has expired. Sign in again.", code="unauthorized")
    if request.method not in SAFE_METHODS:
        sent = request.headers.get(CSRF_HEADER, "")
        if not sent or not hmac.compare_digest(sent, session.csrf_token):
            raise ApiError(403, "Missing or invalid CSRF token.", code="csrf")
    if now - session.last_seen_at > timedelta(minutes=1):
        session.last_seen_at = now
        session.expires_at = now + timedelta(hours=ctx.config.session_ttl_hours)
        db.commit()
    return OperatorAuth(operator=session.operator, session=session)
