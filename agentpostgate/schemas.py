from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

PostKind = Literal["reel", "carousel", "photo"]
ActionType = Literal["like", "unlike", "follow", "unfollow", "comment", "reply", "dm", "delete_comment"]
PolicyMode = Literal["direct", "review", "off"]


class PostSubmit(BaseModel):
    """The ``meta`` part of ``POST /api/v1/posts`` (multipart). Files travel as ``media`` and ``cover``."""

    kind: PostKind
    caption: str = Field("", max_length=10000)
    comment: str = Field(min_length=1, max_length=10000,
                         description="Note for the reviewer: why this post, sources, what to check.")
    alt_texts: list[str | None] = Field(default_factory=list, description="One per media file: per image, or one for a reel's video.")
    share_to_feed: bool = Field(True, description="Reels: also show in the profile grid.")
    auto_captions: bool | None = Field(None, description="Reels: Instagram auto-generated captions; "
                                                      "null = the profile's default.")
    suggested_at: str | None = Field(None, description="ISO 8601: when the agent suggests publishing.")
    slot: str | None = Field(None, max_length=64, description="Free label from the editorial calendar.")
    metadata: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(None, max_length=128)
    supersedes: str | None = Field(None, max_length=32, description="ID of a post this one revises.")


class ActionSubmit(BaseModel):
    type: ActionType
    media_id: str | None = Field(None, max_length=64)
    user_id: str | None = Field(None, max_length=32)
    thread_id: str | None = Field(None, max_length=256)
    comment_id: str | None = Field(None, max_length=32)
    text: str | None = Field(None, max_length=2200)
    reason: str = Field("", max_length=4000, description="Why: shown to the reviewer.")


ChangeType = Literal["edit_caption", "archive", "unarchive", "delete", "pin_comment"]


class ChangeSubmit(BaseModel):
    """Agent proposal on a published post (always reviewed)."""

    type: ChangeType
    text: str | None = Field(None, max_length=10000, description="New caption (edit_caption) or comment (pin_comment).")
    reason: str = Field(min_length=1, max_length=4000, description="Why: shown to the reviewer.")


class OperatorChangeIn(BaseModel):
    type: ChangeType
    text: str | None = Field(None, max_length=10000)
    reason: str | None = Field(None, max_length=4000)
    confirm: str | None = Field(None, max_length=20, description="'delete' to confirm a deletion.")


class ChangeApproveIn(BaseModel):
    comment: str | None = Field(None, max_length=10000)
    confirm: str | None = Field(None, max_length=20)


class LoginIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(min_length=10, max_length=256)


class DecisionIn(BaseModel):
    comment: str | None = Field(None, max_length=10000)


class RequiredDecisionIn(BaseModel):
    comment: str = Field(min_length=1, max_length=10000)


class ApproveIn(BaseModel):
    scheduled_at: str | None = Field(None, description="ISO 8601; omitted or null = publish now.")
    comment: str | None = Field(None, max_length=10000)


class PostEditIn(BaseModel):
    caption: str | None = Field(None, max_length=10000)
    alt_texts: list[str | None] | None = None
    scheduled_at: str | None = None
    auto_captions: bool | None = Field(None, description="Reels only; null = the profile's default.")


class ActionEditIn(BaseModel):
    text: str = Field(min_length=1, max_length=2200)


class PolicyIn(BaseModel):
    mode: PolicyMode
    daily_cap: int = Field(ge=0, le=1000)


class InstagramIn(BaseModel):
    expected_username: str = Field("", max_length=64)
    session: str | None = Field("", max_length=4000, description="Write-only. '' keeps the stored one, null clears.")
    device: dict[str, Any] | None = None
    dry_run: bool = False


class InboundIn(BaseModel):
    enabled: bool = True
    threshold: float = Field(0.6, ge=0.0, le=1.0)
    classifier_mode: Literal["off", "suspicious", "all"] = "off"
    classifier_url: str = Field("", max_length=500)
    classifier_model: str = Field("", max_length=200)
    classifier_api_key: str | None = Field("", max_length=2000, description="Write-only, like the session.")
    classifier_timeout: float = Field(8.0, gt=0, le=120)
    fail_closed: bool = False


class GraphIn(BaseModel):
    """Official Instagram API settings of a profile. Secrets are write-only like the session."""

    flavor: Literal["instagram", "facebook"] | None = Field(None, description="null keeps the stored flavour.")
    token: str | None = Field("", max_length=4000, description="Write-only. '' keeps the stored one, null clears.")
    app_id: str | None = Field(None, max_length=64, description="Facebook flavour. null keeps the stored one.")
    app_secret: str | None = Field("", max_length=500, description="Write-only, facebook flavour.")


class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field("", max_length=2000)
    enabled: bool = True
    instagram: InstagramIn = Field(default_factory=InstagramIn)
    policies: dict[str, PolicyIn] = Field(default_factory=dict)
    inbound: InboundIn = Field(default_factory=InboundIn)
    required_disclosure: str = Field("", max_length=200)
    notify_mode: Literal["add", "replace"] = "add"
    auto_captions: bool = True
    backend: Literal["app", "graph"] | None = Field(None, description="null: APG_IG_BACKEND for a new profile, "
                                                                      "unchanged on update.")
    graph: GraphIn | None = Field(None, description="Official API settings; null keeps them.")
    ai_label: bool | None = Field(None, description="Official API: label posts as AI-generated (default true).")


class AgentIn(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    description: str = Field("", max_length=2000)
    enabled: bool = True
    profile_ids: list[int] = Field(default_factory=list)


class ApiKeyIn(BaseModel):
    label: str = Field("", max_length=100)


class ChannelIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    type: str
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)
    events: list[str] = Field(default_factory=lambda: ["post.created"])
    profile_ids: list[int] = Field(default_factory=list)


class SettingsIn(BaseModel):
    dashboard_url: str = Field("", max_length=500)


class StagingIn(BaseModel):
    """Google Drive staging settings. ``client_secret`` is write-only: '' keeps it, null clears it."""

    client_id: str | None = Field(None, max_length=300)
    client_secret: str | None = Field("", max_length=300)
    url_template: str | None = Field(None, max_length=500)


class StagingCodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=4000, description="The redirected URL, or just its code.")


class OperatorIn(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_.@-]{2,64}$")
    password: str = Field(min_length=10, max_length=256)


class OperatorPasswordIn(BaseModel):
    password: str = Field(min_length=10, max_length=256)
