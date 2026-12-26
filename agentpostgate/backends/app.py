"""The private app API backend: a thin wrapper around ``instagram/api.py`` and ``instagram/publish.py``.

Behaviour is exactly that of the functions it wraps; the wrapper only gives the rest of the gate one
interface for both backends.
"""

from __future__ import annotations

from typing import Any

from ..instagram import api, compact, publish
from ..instagram.client import Client, InstagramError
from .base import PublishRequest


class AppBackend:
    name = "app"
    flavor = None

    def __init__(self, client: Client):
        self.client = client

    @property
    def user_id(self) -> str:
        return self.client.user_id

    def close(self) -> None:
        self.client.close()

    # ------------------------------------------------------------------ reads
    def current_user(self) -> dict:
        return api.current_user(self.client)

    def user_by_username(self, username: str) -> dict:
        return api.user_by_username(self.client, username)

    def user_info(self, user_id: str) -> dict:
        return api.user_info(self.client, user_id)

    def user_feed(self, user_id: str, max_id: str | None = None) -> dict:
        return api.user_feed(self.client, user_id, max_id)

    def user_reels(self, user_id: str, max_id: str | None = None) -> dict:
        return api.user_reels(self.client, user_id, max_id)

    def followers(self, user_id: str, max_id: str | None = None) -> dict:
        return api.followers(self.client, user_id, max_id)

    def following(self, user_id: str, max_id: str | None = None) -> dict:
        return api.following(self.client, user_id, max_id)

    def friendship(self, user_id: str) -> dict:
        return api.friendship(self.client, user_id)

    def media_info(self, media_id: str) -> dict:
        return api.media_info(self.client, media_id)

    def media_comments(self, media_id: str, min_id: str | None = None) -> dict:
        return api.media_comments(self.client, media_id, min_id)

    def timeline(self, max_id: str | None = None) -> dict:
        return api.timeline(self.client, max_id)

    def notifications(self) -> list[dict]:
        return api.notifications(self.client)

    def direct_inbox(self) -> list[dict]:
        return api.direct_inbox(self.client)

    def direct_thread(self, thread_id: str) -> dict:
        return api.direct_thread(self.client, thread_id)

    def search_users(self, query: str) -> list[dict]:
        return api.search_users(self.client, query)

    def search_hashtag(self, query: str) -> list[dict]:
        return api.search_hashtag(self.client, query)

    # ------------------------------------------------------------------ interactions
    def comment(self, media_id: str, text: str, reply_to: str | None = None) -> dict:
        return api.comment(self.client, media_id, text, reply_to=reply_to)

    def delete_comment(self, media_id: str, comment_pk: str) -> dict:
        return api.delete_comment(self.client, media_id, comment_pk)

    def like(self, media_id: str, on: bool = True) -> dict:
        return api.like(self.client, media_id, on)

    def follow(self, user_id: str, on: bool = True) -> dict:
        return api.follow(self.client, user_id, on)

    def send_direct_text(self, thread_id: str, text: str) -> dict:
        return api.send_direct_text(self.client, thread_id, text)

    # ------------------------------------------------------------------ published posts
    def archive(self, media_id: str, on: bool = True) -> dict:
        return api.archive(self.client, media_id, on)

    def pin_comment(self, media_id: str, comment_pk: str) -> dict:
        return api.pin_comment(self.client, media_id, comment_pk)

    def edit_caption(self, media_id: str, text: str) -> dict:
        return api.edit_caption(self.client, media_id, text)

    def delete_media(self, media_id: str, media_type: int) -> dict:
        return api.delete_media(self.client, media_id, media_type)

    def errata_comment(self, media_id: str, text: str) -> dict:
        """Post a comment from the account and pin it."""
        created = api.comment(self.client, media_id, text)
        if not created.get("pk"):
            raise InstagramError("Instagram did not return the new comment; it was not pinned.")
        api.pin_comment(self.client, media_id, created["pk"])
        return {"comment_id": created["pk"], "pinned": True}

    # ------------------------------------------------------------------ publishing
    def publish(self, request: PublishRequest) -> dict[str, Any]:
        c = self.client
        paths = request.media_paths
        if request.kind == "reel":
            video = publish.probe_video(paths[0])
            image = publish.load_image(request.cover_path)
            raw = publish.publish_reel(c, video, image, request.caption, share_to_feed=request.share_to_feed,
                                       alt=(request.alt_texts or [None])[0], auto_captions=bool(request.auto_captions))
        elif request.kind == "photo":
            alts = request.alt_texts or [None]
            raw = publish.publish_photo(c, publish.load_image(paths[0]), request.caption, alts[0])
        else:
            images = [publish.load_image(p) for p in paths]
            raw = publish.publish_carousel(c, images, request.caption, request.alt_texts or None)
        m = compact.media(raw)
        if not m.get("id"):
            raise InstagramError("Instagram answered without a media id: check the profile in the app.")
        return {"media_id": m.get("id"), "code": m.get("code"), "url": m.get("url")}
