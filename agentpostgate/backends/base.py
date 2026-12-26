"""What the rest of the gate needs from an Instagram backend, and what each backend can do.

Two backends exist, chosen per profile:

- ``app``: Instagram's private Android app API (``agentpostgate/instagram/``), with a session cookie;
- ``graph``: the official Instagram Platform API, in one of two login flavours:
  ``instagram`` (Instagram API with Instagram Login, graph.instagram.com) or
  ``facebook`` (Instagram API with Facebook Login for Business, graph.facebook.com).

The official API cannot like, follow, read timelines or other people's profiles, edit captions,
archive posts or pin comments. Those operations raise :class:`Unsupported` (HTTP 409
``unsupported_by_backend``) and agent requests for them are refused when they are submitted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ..instagram.client import InstagramError

if TYPE_CHECKING:
    from ..models import Profile

BACKENDS = ("app", "graph")
GRAPH_FLAVORS = ("instagram", "facebook")

ACTION_TYPES = ("like", "unlike", "follow", "unfollow", "comment", "reply", "dm", "delete_comment")
CHANGE_TYPES = ("edit_caption", "archive", "unarchive", "delete", "pin_comment")
READS = ("me", "user", "user_feed", "user_reels", "followers", "following", "friendship", "media",
         "media_comments", "timeline", "notifications", "inbox", "thread", "search_users", "search_hashtags")

GRAPH_ACTIONS = ("comment", "reply", "dm", "delete_comment")
# user, user_feed and user_reels work for the profile's own account only.
GRAPH_READS = ("me", "user", "user_feed", "user_reels", "media", "media_comments", "inbox", "thread")


class Unsupported(InstagramError):
    """The profile's backend cannot do this. Mapped to HTTP 409 ``unsupported_by_backend``."""

    def __init__(self, message: str, *, backend: str = ""):
        super().__init__(message)
        self.backend = backend


@dataclass
class PublishRequest:
    """Everything a backend needs to publish one post (paths are local files of the post's assets)."""

    post_id: str
    profile_id: int | None
    kind: str  # reel | carousel | photo
    caption: str
    media_paths: list[Path]
    content_types: list[str] = field(default_factory=list)
    cover_path: Path | None = None
    cover_generated: bool = False
    alt_texts: list[str | None] = field(default_factory=list)
    share_to_feed: bool = True
    auto_captions: bool = False  # effective value (post override, else profile default)
    ai_label: bool = True  # official API: is_ai_generated on the top-level container
    notes: list[str] = field(default_factory=list)  # filled by the backend (e.g. what was not sent)


class Backend(Protocol):
    """One connected account. Results use the compact shapes of ``instagram/compact.py``."""

    name: str  # "app" | "graph"
    flavor: str | None  # graph only: "instagram" | "facebook"

    @property
    def user_id(self) -> str: ...

    def close(self) -> None: ...

    # reads
    def current_user(self) -> dict: ...
    def user_by_username(self, username: str) -> dict: ...
    def user_info(self, user_id: str) -> dict: ...
    def user_feed(self, user_id: str, max_id: str | None = None) -> dict: ...
    def user_reels(self, user_id: str, max_id: str | None = None) -> dict: ...
    def followers(self, user_id: str, max_id: str | None = None) -> dict: ...
    def following(self, user_id: str, max_id: str | None = None) -> dict: ...
    def friendship(self, user_id: str) -> dict: ...
    def media_info(self, media_id: str) -> dict: ...
    def media_comments(self, media_id: str, min_id: str | None = None) -> dict: ...
    def timeline(self, max_id: str | None = None) -> dict: ...
    def notifications(self) -> list[dict]: ...
    def direct_inbox(self) -> list[dict]: ...
    def direct_thread(self, thread_id: str) -> dict: ...
    def search_users(self, query: str) -> list[dict]: ...
    def search_hashtag(self, query: str) -> list[dict]: ...

    # interactions
    def comment(self, media_id: str, text: str, reply_to: str | None = None) -> dict: ...
    def delete_comment(self, media_id: str, comment_pk: str) -> dict: ...
    def like(self, media_id: str, on: bool = True) -> dict: ...
    def follow(self, user_id: str, on: bool = True) -> dict: ...
    def send_direct_text(self, thread_id: str, text: str) -> dict: ...

    # published posts
    def archive(self, media_id: str, on: bool = True) -> dict: ...
    def pin_comment(self, media_id: str, comment_pk: str) -> dict: ...
    def edit_caption(self, media_id: str, text: str) -> dict: ...
    def delete_media(self, media_id: str, media_type: int) -> dict: ...
    def errata_comment(self, media_id: str, text: str) -> dict: ...

    # publishing
    def publish(self, request: PublishRequest) -> dict[str, Any]: ...


# --------------------------------------------------------------------------- per-profile capabilities

def backend_of(profile: "Profile") -> str:
    return profile.backend if getattr(profile, "backend", None) in BACKENDS else "app"


def flavor_of(profile: "Profile") -> str | None:
    if backend_of(profile) != "graph":
        return None
    flavor = getattr(profile, "graph_flavor", None)
    return flavor if flavor in GRAPH_FLAVORS else "instagram"


def backend_label(profile: "Profile") -> str:
    return label_for(backend_of(profile), flavor_of(profile))


def label_for(backend: str, flavor: str | None) -> str:
    if backend != "graph":
        return "Instagram app API"
    return "official Instagram API (Facebook Login)" if flavor == "facebook" else \
        "official Instagram API (Instagram Login)"


def capabilities_for(backend: str, flavor: str | None) -> dict[str, list[str]]:
    if backend != "graph":
        return {"actions": list(ACTION_TYPES), "changes": list(CHANGE_TYPES), "reads": list(READS)}
    changes = ["pin_comment"] + (["delete"] if flavor == "facebook" else [])
    return {"actions": list(GRAPH_ACTIONS), "changes": changes, "reads": list(GRAPH_READS)}


def capabilities(profile: "Profile") -> dict[str, list[str]]:
    return capabilities_for(backend_of(profile), flavor_of(profile))


def available_actions(profile: "Profile") -> list[str]:
    return capabilities(profile)["actions"]


def available_changes(profile: "Profile") -> list[str]:
    return capabilities(profile)["changes"]


def has_credentials(profile: "Profile") -> bool:
    """The profile can reach Instagram: a session (app) or an access token (graph)."""
    if backend_of(profile) == "graph":
        return bool(getattr(profile, "graph_token", None))
    return bool(profile.ig_session)


def unsupported(profile_or_backend, what: str) -> Unsupported:
    """An :class:`Unsupported` error naming the backend."""
    if isinstance(profile_or_backend, str):
        name, label = profile_or_backend, profile_or_backend
    else:
        name, label = backend_of(profile_or_backend), backend_label(profile_or_backend)
    return Unsupported(f"{what} is not available with the {label}.", backend=name)
