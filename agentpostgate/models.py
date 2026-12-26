from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .utils import new_id, utcnow


class PostStatus:
    PENDING = "pending"  # waiting for an operator (editable)
    CHANGES_REQUESTED = "changes_requested"  # operator asked the agent for a revision
    APPROVED = "approved"  # scheduled for scheduled_at (still editable)
    PUBLISHING = "publishing"  # the worker is uploading it
    PUBLISHED = "published"  # live
    FAILED = "failed"  # publishing failed: retry or reject
    REJECTED = "rejected"
    CANCELLED = "cancelled"  # withdrawn, superseded or profile deleted

    ALL = (PENDING, CHANGES_REQUESTED, APPROVED, PUBLISHING, PUBLISHED, FAILED, REJECTED, CANCELLED)
    FINAL = (PUBLISHED, REJECTED, CANCELLED)
    EDITABLE = (PENDING, APPROVED, FAILED)


class ActionStatus:
    PENDING = "pending"  # waiting for an operator
    APPROVED = "approved"  # queued for the worker
    EXECUTING = "executing"
    DONE = "done"
    FAILED = "failed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"

    ALL = (PENDING, APPROVED, EXECUTING, DONE, FAILED, REJECTED, CANCELLED)
    FINAL = (DONE, REJECTED, CANCELLED)


class ChangeStatus:
    PENDING = "pending"  # agent proposal waiting for an operator
    APPROVED = "approved"  # queued for the worker
    EXECUTING = "executing"
    DONE = "done"
    FAILED = "failed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"

    ALL = (PENDING, APPROVED, EXECUTING, DONE, FAILED, REJECTED, CANCELLED)
    FINAL = (DONE, REJECTED, CANCELLED)


class Visibility:
    LIVE = "live"
    ARCHIVED = "archived"
    DELETED = "deleted"


class QuarantineStatus:
    HELD = "held"
    RELEASED = "released"
    BLOCKED = "blocked"

    ALL = (HELD, RELEASED, BLOCKED)


class Operator(Base):
    __tablename__ = "operators"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    sessions: Mapped[list["OperatorSession"]] = relationship(
        back_populates="operator", cascade="all, delete-orphan", passive_deletes=True
    )


class OperatorSession(Base):
    __tablename__ = "operator_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operator_id: Mapped[int] = mapped_column(ForeignKey("operators.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)

    operator: Mapped[Operator] = relationship(back_populates="sessions")


class Profile(Base):
    """One profile per agent and Instagram account."""

    __tablename__ = "profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    # Instagram account. The session is encrypted with SecretBox and never returned by the API.
    ig_session: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected_username: Mapped[str] = mapped_column(String(64), default="")
    device: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    ig_state: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # {"username", "pk", "checked_at", "error"}
    account: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    # {"like": {"mode": "direct", "daily_cap": 40}, ...}
    policies: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Inbound filter settings; classifier_api_key is stored encrypted.
    inbound: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    required_disclosure: Mapped[str] = mapped_column(String(200), default="")
    # Reels: ask Instagram for auto-generated captions (posts may override it).
    auto_captions: Mapped[bool] = mapped_column(Boolean, default=True)

    # Backend: "app" (private app API, ig_session) or "graph" (official Instagram Platform API).
    backend: Mapped[str] = mapped_column(String(8), default="app", server_default="app")
    # Official API login flavour: "instagram" (Instagram Login) or "facebook" (Facebook Login for Business).
    graph_flavor: Mapped[str] = mapped_column(String(16), default="instagram", server_default="instagram")
    graph_token: Mapped[str | None] = mapped_column(Text, nullable=True)  # encrypted, never returned
    graph_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    graph_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # IG professional account id
    graph_app_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # facebook flavour
    graph_app_secret: Mapped[str | None] = mapped_column(Text, nullable=True)  # encrypted, facebook flavour
    # {"refreshed_at", "expires_estimated", "last_attempt_at", "last_error", "invalid"}: token bookkeeping
    graph_state: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Official API: label publications as AI-generated (is_ai_generated).
    ai_label: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")

    # "add": events go to global + profile channels; "replace": only to profile channels.
    notify_mode: Mapped[str] = mapped_column(String(8), default="add")

    # Worker pacing between two writes on this account.
    last_write_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_write_gap: Mapped[float] = mapped_column(Float, default=0.0)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    agents: Mapped[list["Agent"]] = relationship(
        secondary="agent_profiles", back_populates="profiles", order_by="Agent.name"
    )


class Agent(Base):
    """An AI agent with its own API keys, enabled on one or more profiles (all-or-nothing)."""

    __tablename__ = "agents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    profiles: Mapped[list[Profile]] = relationship(
        secondary="agent_profiles", back_populates="agents", order_by="Profile.name"
    )
    api_keys: Mapped[list["ApiKey"]] = relationship(
        back_populates="agent", cascade="all, delete-orphan", passive_deletes=True, order_by="ApiKey.id"
    )


class AgentProfile(Base):
    __tablename__ = "agent_profiles"

    agent_id: Mapped[int] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(100), default="")
    prefix: Mapped[str] = mapped_column(String(32), unique=True)
    key_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    agent: Mapped[Agent] = relationship(back_populates="api_keys")


class PostRequest(Base):
    __tablename__ = "post_requests"
    __table_args__ = (
        UniqueConstraint("profile_id", "idempotency_key", name="uq_post_idempotency"),
        Index("ix_posts_status_scheduled", "status", "scheduled_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    profile_id: Mapped[int | None] = mapped_column(ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True,
                                                   index=True)
    profile_name: Mapped[str] = mapped_column(String(64))
    api_key_id: Mapped[int | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True)
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"), nullable=True,
                                                 index=True)
    agent_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=PostStatus.PENDING, index=True)

    kind: Mapped[str] = mapped_column(String(16))  # reel | carousel | photo
    caption: Mapped[str] = mapped_column(Text, default="")
    caption_original: Mapped[str] = mapped_column(Text, default="")
    alt_texts: Mapped[list[Any]] = mapped_column(JSON, default=list)
    share_to_feed: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_captions: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # None = profile default
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)

    agent_comment: Mapped[str] = mapped_column(Text)
    request_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    slot: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    supersedes_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    superseded_by_id: Mapped[str | None] = mapped_column(String(32), nullable=True)

    suggested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # {"media_id", "code", "url"}
    instagram: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    visibility: Mapped[str | None] = mapped_column(String(10), nullable=True)  # live | archived | deleted
    # {"status", "comment", "requested_by", "requested_at", "answered_at", "answer": {"kind", "id"}}
    correction: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decision_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    assets: Mapped[list["PostAsset"]] = relationship(
        back_populates="post", cascade="all, delete-orphan", passive_deletes=True, order_by="PostAsset.position"
    )
    events: Mapped[list["PostEvent"]] = relationship(
        back_populates="post", cascade="all, delete-orphan", passive_deletes=True, order_by="PostEvent.id"
    )
    changes: Mapped[list["PostChange"]] = relationship(
        back_populates="post", cascade="all, delete-orphan", passive_deletes=True, order_by="PostChange.created_at"
    )

    @property
    def media_assets(self) -> list["PostAsset"]:
        return [a for a in self.assets if a.role == "media"]

    @property
    def cover_asset(self) -> "PostAsset | None":
        return next((a for a in self.assets if a.role == "cover"), None)


class PostAsset(Base):
    __tablename__ = "post_assets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    post_id: Mapped[str] = mapped_column(ForeignKey("post_requests.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(8))  # media | cover
    position: Mapped[int] = mapped_column(Integer, default=0)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    generated: Mapped[bool] = mapped_column(Boolean, default=False)  # cover extracted by the gate

    post: Mapped[PostRequest] = relationship(back_populates="assets")


class PostEvent(Base):
    __tablename__ = "post_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    post_id: Mapped[str] = mapped_column(ForeignKey("post_requests.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    type: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(100))
    message: Mapped[str | None] = mapped_column(Text, nullable=True)

    post: Mapped[PostRequest] = relationship(back_populates="events")


class PostChange(Base):
    """A change to a published post: edit caption, archive, unarchive, delete, pinned comment."""

    __tablename__ = "post_changes"
    __table_args__ = (Index("ix_changes_status_created", "status", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    post_id: Mapped[str] = mapped_column(ForeignKey("post_requests.id", ondelete="CASCADE"), index=True)
    profile_id: Mapped[int | None] = mapped_column(ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True,
                                                   index=True)
    type: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), index=True)
    origin: Mapped[str] = mapped_column(String(10))  # operator | agent | system
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    agent_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    requested_by: Mapped[str] = mapped_column(String(100))
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    text_original: Mapped[str | None] = mapped_column(Text, nullable=True)
    current_caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decision_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    post: Mapped[PostRequest] = relationship(back_populates="changes")


class ActionRequest(Base):
    __tablename__ = "action_requests"
    __table_args__ = (Index("ix_actions_status_created", "status", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    profile_id: Mapped[int | None] = mapped_column(ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True,
                                                   index=True)
    profile_name: Mapped[str] = mapped_column(String(64))
    api_key_id: Mapped[int | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True)
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"), nullable=True,
                                                 index=True)
    agent_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    type: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(16), index=True)
    policy: Mapped[str] = mapped_column(String(8))  # direct | review
    # {"media_id", "media_code", "user_id", "username", "thread_id", "comment_id"}
    target: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # {"kind", "author", "text"}: what the agent replies to, fetched by the gate
    context: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    text_original: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decision_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    events: Mapped[list["ActionEvent"]] = relationship(
        back_populates="action", cascade="all, delete-orphan", passive_deletes=True, order_by="ActionEvent.id"
    )


class ActionEvent(Base):
    __tablename__ = "action_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    action_id: Mapped[str] = mapped_column(ForeignKey("action_requests.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    type: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(100))
    message: Mapped[str | None] = mapped_column(Text, nullable=True)

    action: Mapped[ActionRequest] = relationship(back_populates="events")


class QuarantineItem(Base):
    __tablename__ = "quarantine_items"
    __table_args__ = (UniqueConstraint("profile_id", "fingerprint", name="uq_quarantine_fingerprint"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    profile_id: Mapped[int | None] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"), nullable=True,
                                                   index=True)
    profile_name: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default=QuarantineStatus.HELD, index=True)
    # sha256(source + ref + text): the same text in the same place is one item
    fingerprint: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(32))
    ref: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    author: Mapped[str | None] = mapped_column(String(100), nullable=True)
    text: Mapped[str] = mapped_column(Text)
    clean_text: Mapped[str] = mapped_column(Text, default="")
    score: Mapped[float] = mapped_column(Float, default=0.0)
    reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    seen_count: Mapped[int] = mapped_column(Integer, default=1)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class UsageCounter(Base):
    """Executed writes per profile, action type and UTC day (daily caps)."""

    __tablename__ = "usage_counters"
    __table_args__ = (UniqueConstraint("profile_id", "day", "type", name="uq_usage"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"), index=True)
    day: Mapped[str] = mapped_column(String(10))
    type: Mapped[str] = mapped_column(String(20))
    count: Mapped[int] = mapped_column(Integer, default=0)


class NotificationChannel(Base):
    __tablename__ = "notification_channels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    type: Mapped[str] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    events: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Empty list = every profile.
    profile_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    last_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)


class StagedMedia(Base):
    """A file copied to a public place (Google Drive) for the official API to fetch: deleted after the publish,
    or by the sweep when a crash left it behind."""

    __tablename__ = "staged_media"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(16))
    handle: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    url: Mapped[str] = mapped_column(Text, default="")
    profile_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    post_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
