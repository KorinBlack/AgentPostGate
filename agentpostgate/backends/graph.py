"""The official Instagram Platform API backend (Graph API), Instagram Login or Facebook Login flavour.

The Facebook flavour also covers Unified Login (Business Integration System User tokens, no Page needed):
same host, same ``instagram_*`` permissions, the account comes from ``/me/assigned_instagram_accounts``.

Publishing: media are fetched by Meta from public URLs, so images (always converted to JPEG), covers and,
with Instagram Login, videos are staged first (:mod:`agentpostgate.staging`) and unstaged right after.
With Facebook Login a reel's video is uploaded directly to ``rupload.facebook.com``. Containers are polled
until ``FINISHED``; the 100-posts-per-24-hours limit is checked before publishing; the permalink is kept.

Reads and actions are mapped to the compact shapes of the app backend, so the inbound filter, the
Screener and API clients see the same data whichever backend a profile uses. What the official API
cannot do raises :class:`~agentpostgate.backends.base.Unsupported`.
"""

from __future__ import annotations

import logging
import math
import re
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable

from ..instagram import publish
from ..instagram.client import InstagramError, RetryLater
from ..utils import iso, utcnow
from .base import PublishRequest, Unsupported, label_for
from .graph_client import GraphClient, TokenInvalid

if TYPE_CHECKING:
    from ..staging import StagingService

log = logging.getLogger("agentpostgate")

ALT_TEXT_MAX = 1000
MESSAGING_WINDOW = timedelta(hours=24)
_PERMALINK_CODE = re.compile(r"instagram\.com/(?:[\w.]+/)?(?:p|reel|reels|tv)/([\w-]+)")
_COMMENT_FIELDS = "id,text,username,timestamp,like_count,from,parent_id"


def graph_time(value: str | None) -> str | None:
    """Meta's ``2026-12-26T10:00:00+0000`` as ``2026-12-26T10:00:00Z``."""
    parsed = parse_graph_time(value)
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ") if parsed else None


def parse_graph_time(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(value.replace("Z", "+0000"), fmt).astimezone(UTC).replace(tzinfo=None)
        except ValueError:
            continue
    return None


def _cut(text, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "")}


def code_from_permalink(url: str | None) -> str | None:
    m = _PERMALINK_CODE.search(url or "")
    return m.group(1) if m else None


class GraphBackend:
    name = "graph"

    def __init__(self, client: GraphClient, *, user_id: str, username: str | None = None,
                 staging: "StagingService | None" = None, poll_interval: float = 15.0, poll_timeout: float = 600.0,
                 sleep: Callable[[float], None] = time.sleep):
        self.client = client
        self.flavor = client.flavor
        self._user_id = str(user_id)
        self.username = (username or "").lower()
        self.staging = staging
        self.poll_interval = max(0.0, poll_interval)
        self.poll_timeout = max(poll_interval, poll_timeout)
        self.sleep = sleep
        self.label = label_for("graph", self.flavor)

    @property
    def user_id(self) -> str:
        return self._user_id

    def close(self) -> None:
        self.client.close()

    def _unsupported(self, what: str) -> Unsupported:
        return Unsupported(f"{what} is not available with the {self.label}.", backend="graph")

    def _own(self, user_id: str | None) -> bool:
        return str(user_id or "") == self._user_id

    # ------------------------------------------------------------------ identity
    @staticmethod
    def identify(client: GraphClient, *, expected: str | None = None, known_user_id: str | None = None) -> dict:
        """``{user_id, username, account_type}`` of the professional account the token works for."""
        if client.flavor == "instagram":
            data = client.get("/me", {"fields": "user_id,username,account_type"}, what="identity")
            uid = data.get("user_id") or data.get("id")
            if not uid:
                raise InstagramError("identity: Meta returned no user id")
            return {"user_id": str(uid), "username": data.get("username"), "account_type": data.get("account_type")}
        if known_user_id:
            data = client.get(f"/{known_user_id}", {"fields": "id,username"}, what="identity")
            return {"user_id": str(data.get("id") or known_user_id), "username": data.get("username"),
                    "account_type": "BUSINESS"}
        accounts: list[dict] = []
        kind = "user"
        # Unified Login (the only setup offered to new Meta apps): a Business Integration System User token,
        # no Page involved; /me is the system user and the shared accounts are listed here.
        try:
            shared = client.get("/me/assigned_instagram_accounts", {"fields": "id,username"},
                                what="Instagram accounts shared with the app")
            accounts = [a for a in shared.get("data") or [] if isinstance(a, dict) and a.get("id")]
            kind = "system_user" if accounts else kind
        except TokenInvalid:
            raise
        except InstagramError:
            pass  # a Facebook user or Page token: the edge does not exist there
        if not accounts:
            try:
                pages = client.get("/me/accounts", {"fields": "name,instagram_business_account{id,username}"},
                                   what="Pages of the token")
                accounts = [p["instagram_business_account"] for p in pages.get("data") or []
                            if isinstance(p.get("instagram_business_account"), dict)]
            except TokenInvalid:
                raise
            except InstagramError:
                try:
                    page = client.get("/me", {"fields": "id,name,instagram_business_account{id,username}"},
                                      what="Page of the token")  # a Page token
                except TokenInvalid:
                    raise
                except InstagramError:
                    page = {}
                if isinstance(page.get("instagram_business_account"), dict):
                    accounts, kind = [page["instagram_business_account"]], "page"
        if not accounts:
            raise InstagramError(
                "No Instagram professional account found for this token. Unified Login: select the account when "
                "you generate the token (it must belong to the app's business portfolio, with instagram_basic). "
                "Facebook Login: connect the account to a Facebook Page and grant pages_show_list.")
        wanted = (expected or "").strip().lstrip("@").lower()
        match = next((a for a in accounts if (a.get("username") or "").lower() == wanted), None) if wanted else None
        if match is None and len(accounts) > 1:
            found = ", ".join(f"@{a.get('username')}" for a in accounts)
            raise InstagramError(f"The token sees several Instagram accounts ({found}) and none is @{wanted}.")
        match = match or accounts[0]
        return {"user_id": str(match["id"]), "username": match.get("username"), "account_type": "BUSINESS",
                "token_kind": kind}

    # ------------------------------------------------------------------ mapping
    def _media_fields(self) -> str:
        fields = "id,caption,media_type,permalink,shortcode,timestamp,username,owner,like_count,comments_count"
        return fields + (",media_product_type" if self.flavor == "facebook" else "")

    def _media(self, m: dict | None) -> dict:
        m = m or {}
        permalink = m.get("permalink")
        product = m.get("media_product_type")
        media_type = m.get("media_type")
        is_reel = product == "REELS" or "/reel/" in (permalink or "")
        kind = "reel" if is_reel else {"IMAGE": "photo", "VIDEO": "video", "CAROUSEL_ALBUM": "carousel"}.get(
            media_type, (media_type or "").lower() or None)
        owner = (m.get("owner") or {}).get("id") if isinstance(m.get("owner"), dict) else None
        return _clean({
            "id": str(m.get("id") or "") or None,
            "pk": str(m.get("id") or ""),
            "code": m.get("shortcode") or code_from_permalink(permalink),
            "url": permalink,
            "kind": kind,
            "author": m.get("username"),
            "author_pk": str(owner) if owner else None,
            "taken_at": graph_time(m.get("timestamp")),
            "caption": _cut(m.get("caption"), 1000) if m.get("caption") else None,
            "likes": m.get("like_count"),
            "comments": m.get("comments_count"),
        })

    @staticmethod
    def _comment(c: dict | None, parent: str | None = None) -> dict:
        c = c or {}
        sender = c.get("from") if isinstance(c.get("from"), dict) else {}
        replies = ((c.get("replies") or {}).get("data") or []) if isinstance(c.get("replies"), dict) else []
        return _clean({
            "pk": str(c.get("id") or ""),
            "author": c.get("username") or sender.get("username"),
            "author_pk": str(sender.get("id")) if sender.get("id") else None,
            "text": _cut(c.get("text"), 1000),
            "created_at": graph_time(c.get("timestamp")),
            "likes": c.get("like_count"),
            "replies": len(replies) if replies else None,
            "parent_pk": str(parent or c.get("parent_id") or "") or None,
        })

    def _is_me(self, sender: dict) -> bool:
        return self._own(sender.get("id")) or (bool(self.username) and
                                               (sender.get("username") or "").lower() == self.username)

    def _thread(self, conv: dict, *, with_messages: bool) -> dict:
        participants = ((conv.get("participants") or {}).get("data") or []) if isinstance(
            conv.get("participants"), dict) else []
        others = [p for p in participants if not self._is_me(p)]
        messages = ((conv.get("messages") or {}).get("data") or []) if isinstance(conv.get("messages"), dict) else []
        last = messages[0] if messages else {}
        last_sender = last.get("from") or {}
        inbound = next((m for m in messages if not self._is_me(m.get("from") or {})), None)
        inbound_at = parse_graph_time((inbound or {}).get("created_time"))
        out = _clean({
            "thread_id": conv.get("id"),
            "users": [p.get("username") for p in others if p.get("username")],
            "last": _cut(last.get("message"), 500) if last.get("message") else None,
            "last_from": self._user_id if self._is_me(last_sender) else (str(last_sender.get("id") or "") or None),
            "last_at": graph_time(last.get("created_time") or conv.get("updated_time")),
        })
        if with_messages:
            out["messages"] = [_clean({
                "item_id": m.get("id"),
                "from": "me" if self._is_me(m.get("from") or {}) else str((m.get("from") or {}).get("id") or ""),
                "type": "text" if m.get("message") else "other",
                "text": _cut(m.get("message"), 2000) if m.get("message") else None,
                "at": graph_time(m.get("created_time")),
            }) for m in messages]
            ends = inbound_at + MESSAGING_WINDOW if inbound_at else None
            out["reply_window_open"] = bool(ends and ends > utcnow())
            out["reply_window_ends"] = iso(ends) if ends else None
            out["_recipient"] = str(others[0].get("id")) if others and others[0].get("id") else None
        return out

    # ------------------------------------------------------------------ reads
    def current_user(self) -> dict:
        if self.flavor == "instagram":
            data = self.client.get("/me", {"fields": "user_id,username,name,account_type,followers_count,"
                                                     "follows_count,media_count"}, what="account")
            uid = data.get("user_id") or data.get("id")
        else:
            data = self.client.get(f"/{self._user_id}", {"fields": "id,username,name,biography,followers_count,"
                                                                   "follows_count,media_count"}, what="account")
            uid = data.get("id")
        out = _clean({"pk": str(uid or self._user_id), "username": data.get("username"),
                      "full_name": data.get("name")})
        for src, dst in (("followers_count", "follower_count"), ("follows_count", "following_count"),
                         ("media_count", "media_count")):
            if src in data:
                out[dst] = data[src]
        if data.get("biography"):
            out["biography"] = _cut(data["biography"], 500)
        if data.get("account_type"):
            out["account_type"] = data["account_type"]
        return out

    def user_by_username(self, username: str) -> dict:
        if self.username and username.strip().lstrip("@").lower() == self.username:
            return self.current_user()
        raise self._unsupported("Looking up other accounts")

    def user_info(self, user_id: str) -> dict:
        if self._own(user_id):
            return self.current_user()
        raise self._unsupported("Reading other accounts")

    def _own_media(self, max_id: str | None, limit: int = 12) -> tuple[list[dict], str | None]:
        params: dict[str, Any] = {"fields": self._media_fields(), "limit": str(limit)}
        if max_id:
            params["after"] = max_id
        data = self.client.get(f"/{self._user_id}/media", params, what="media list")
        paging = data.get("paging") or {}
        after = (paging.get("cursors") or {}).get("after") if paging.get("next") else None
        return [self._media(m) for m in data.get("data") or []], after

    def user_feed(self, user_id: str, max_id: str | None = None) -> dict:
        if not self._own(user_id):
            raise self._unsupported("Reading other accounts' posts")
        media, after = self._own_media(max_id)
        return {"media": media, "next_max_id": after}

    def user_reels(self, user_id: str, max_id: str | None = None) -> dict:
        if not self._own(user_id):
            raise self._unsupported("Reading other accounts' reels")
        media, after = self._own_media(max_id, limit=25)
        return {"media": [m for m in media if m.get("kind") == "reel"], "next_max_id": after}

    def followers(self, user_id: str, max_id: str | None = None) -> dict:
        raise self._unsupported("The followers list")

    def following(self, user_id: str, max_id: str | None = None) -> dict:
        raise self._unsupported("The following list")

    def friendship(self, user_id: str) -> dict:
        raise self._unsupported("Friendship status")

    def media_info(self, media_id: str) -> dict:
        data = self.client.get(f"/{media_id}", {"fields": self._media_fields()}, what=f"media {media_id}")
        m = self._media(data)
        media_type = {"IMAGE": 1, "VIDEO": 2, "CAROUSEL_ALBUM": 8}.get(data.get("media_type"))
        # Meta returns "owner" only for media the app user created: without it, the post is someone else's.
        return m | {"_owner_pk": m.get("author_pk") or "0", "_media_type": media_type}

    def media_comments(self, media_id: str, min_id: str | None = None) -> dict:
        params: dict[str, Any] = {"fields": f"{_COMMENT_FIELDS},replies{{{_COMMENT_FIELDS}}}", "limit": "50"}
        if min_id:
            params["after"] = min_id
        data = self.client.get(f"/{media_id}/comments", params, what=f"comments of {media_id}")
        comments: list[dict] = []
        for c in data.get("data") or []:
            comments.append(self._comment(c))
            for r in ((c.get("replies") or {}).get("data") or []) if isinstance(c.get("replies"), dict) else []:
                comments.append(self._comment(r, parent=c.get("id")))
        paging = data.get("paging") or {}
        after = (paging.get("cursors") or {}).get("after") if paging.get("next") else None
        return {"comments": comments, "total": None, "next_min_id": after}

    def timeline(self, max_id: str | None = None) -> dict:
        raise self._unsupported("The home timeline")

    def notifications(self) -> list[dict]:
        raise self._unsupported("The notifications feed")

    def direct_inbox(self) -> list[dict]:
        data = self.client.get(f"/{self._user_id}/conversations", {
            "platform": "instagram",
            "fields": "id,updated_time,participants,messages.limit(1){id,message,from,created_time}",
        }, what="conversations")
        return [self._thread(c, with_messages=False) for c in data.get("data") or []]

    def _conversation(self, thread_id: str, limit: int = 20) -> dict:
        return self.client.get(f"/{thread_id}", {
            "fields": f"id,updated_time,participants,messages.limit({limit}){{id,message,from,to,created_time}}",
        }, what="conversation")

    def direct_thread(self, thread_id: str) -> dict:
        thread = self._thread(self._conversation(thread_id), with_messages=True)
        thread.pop("_recipient", None)
        return thread

    def search_users(self, query: str) -> list[dict]:
        raise self._unsupported("User search")

    def search_hashtag(self, query: str) -> list[dict]:
        raise self._unsupported("Hashtag search")

    # ------------------------------------------------------------------ interactions
    def comment(self, media_id: str, text: str, reply_to: str | None = None) -> dict:
        if reply_to:
            data = self.client.post(f"/{reply_to}/replies", {"message": text}, what="reply")
        else:
            data = self.client.post(f"/{media_id}/comments", {"message": text}, what="comment")
        if not data.get("id"):
            raise InstagramError("Meta did not return the new comment.")
        return _clean({"pk": str(data["id"]), "text": text, "author": self.username or None,
                       "parent_pk": str(reply_to) if reply_to else None})

    def delete_comment(self, media_id: str, comment_pk: str) -> dict:
        self.client.delete(f"/{comment_pk}", what="delete comment")
        return {"deleted": str(comment_pk)}

    def like(self, media_id: str, on: bool = True) -> dict:
        raise self._unsupported("Liking" if on else "Unliking")

    def follow(self, user_id: str, on: bool = True) -> dict:
        raise self._unsupported("Following" if on else "Unfollowing")

    def send_direct_text(self, thread_id: str, text: str) -> dict:
        thread = self._thread(self._conversation(thread_id, limit=10), with_messages=True)
        recipient = thread.get("_recipient")
        if not recipient:
            raise InstagramError("The conversation has no other participant to reply to.")
        if not thread.get("reply_window_open"):
            raise InstagramError("The official Instagram API allows replies only within 24 hours of the person's "
                                 "last message; this conversation's window is closed. Nothing was sent.")
        data = self.client.post(f"/{self._user_id}/messages", {"recipient": {"id": recipient},
                                                               "message": {"text": text}}, what="message")
        return _clean({"thread_id": thread_id, "item_id": data.get("message_id"),
                       "recipient_id": data.get("recipient_id")})

    # ------------------------------------------------------------------ published posts
    def archive(self, media_id: str, on: bool = True) -> dict:
        raise self._unsupported("Archiving posts" if on else "Unarchiving posts")

    def pin_comment(self, media_id: str, comment_pk: str) -> dict:
        raise self._unsupported("Pinning comments")

    def edit_caption(self, media_id: str, text: str) -> dict:
        raise self._unsupported("Editing captions")

    def delete_media(self, media_id: str, media_type: int) -> dict:
        if self.flavor != "facebook":
            raise self._unsupported("Deleting posts")
        data = self.client.delete(f"/{media_id}", what="delete post")
        return {"media_id": str(media_id), "deleted": bool(data.get("success", True))}

    def errata_comment(self, media_id: str, text: str) -> dict:
        """The official API cannot pin: the errata is a plain comment from the account."""
        created = self.comment(media_id, text)
        return {"comment_id": created.get("pk"), "pinned": False,
                "note": "The official Instagram API cannot pin comments: posted as a plain comment."}

    # ------------------------------------------------------------------ publishing
    def check_publishing_limit(self) -> dict:
        """Raise RetryLater when the account used its quota of API-published posts (100 per 24 hours)."""
        try:
            data = self.client.get(f"/{self._user_id}/content_publishing_limit", {"fields": "quota_usage,config"},
                                   what="publishing limit")
        except (TokenInvalid, RetryLater):
            raise
        except InstagramError as exc:  # Meta enforces the limit on media_publish anyway
            log.warning("Could not read the publishing limit: %s", exc)
            return {}
        entry = (data.get("data") or [{}])[0] or {}
        usage = int(entry.get("quota_usage") or 0)
        total = int((entry.get("config") or {}).get("quota_total") or 100)
        if usage >= total:
            raise RetryLater(f"The account has used its {total} API-published posts of the last 24 hours "
                             f"({usage}/{total}): try later. Nothing was published.")
        return {"usage": usage, "total": total}

    def wait_container(self, container_id: str) -> str:
        polls = max(1, math.ceil(self.poll_timeout / max(self.poll_interval, 0.001)))
        for attempt in range(polls + 1):
            data = self.client.get(f"/{container_id}", {"fields": "status_code,status"}, what="container status")
            code = str(data.get("status_code") or "").upper()
            if code in ("FINISHED", "PUBLISHED"):
                return code
            if code == "ERROR":
                raise InstagramError(f"Meta could not process the media ({data.get('status') or 'ERROR'}). "
                                     "Nothing was published.")
            if code == "EXPIRED":
                raise InstagramError("The media container expired before it was published. Nothing was published.")
            if attempt < polls:
                self.sleep(self.poll_interval)
        raise InstagramError(f"Meta was still processing the media after {self.poll_timeout / 60:.0f} minutes. "
                             "Nothing was published: retry later.")

    def _create(self, body: dict[str, Any], what: str) -> str:
        data = self.client.post(f"/{self._user_id}/media", body, what=what)
        if not data.get("id"):
            raise InstagramError(f"{what}: Meta returned no container id.")
        return str(data["id"])

    def publish(self, request: PublishRequest) -> dict[str, Any]:
        self.check_publishing_limit()
        staged: list = []
        stager = None
        tag = request.post_id[:8]

        def stage(data, content_type: str, name: str) -> str:
            nonlocal stager
            if self.staging is None:
                raise InstagramError("Media staging is not available.")
            stager = stager or self.staging.require()
            item = self.staging.stage(stager, data, content_type, name, profile_id=request.profile_id,
                                      post_id=request.post_id)
            staged.append(item)
            return item.url

        try:
            if request.kind == "photo":
                container = self._photo(request, stage, tag)
            elif request.kind == "carousel":
                container = self._carousel(request, stage, tag)
            else:
                container = self._reel(request, stage, tag)
            self.wait_container(container)
            data = self.client.post(f"/{self._user_id}/media_publish", {"creation_id": container}, what="publish")
            media_id = data.get("id")
            if not media_id:
                raise InstagramError("Meta answered without a media id: check the profile in the app before retrying.")
        finally:
            for item in staged:
                self.staging.unstage(stager, item)
        return self._published(str(media_id), request)

    def _photo(self, request: PublishRequest, stage, tag: str) -> str:
        image = publish.load_image(request.media_paths[0])
        body: dict[str, Any] = {"image_url": stage(image.jpeg, "image/jpeg", f"apg-{tag}-1.jpg"),
                                "caption": request.caption}
        alt = (request.alt_texts or [None])[0]
        if alt:
            body["alt_text"] = alt[:ALT_TEXT_MAX]
        if request.ai_label:
            body["is_ai_generated"] = True
        return self._create(body, "photo container")

    def _carousel(self, request: PublishRequest, stage, tag: str) -> str:
        if not 2 <= len(request.media_paths) <= 20:
            raise InstagramError(f"a carousel needs 2 to 20 images, got {len(request.media_paths)}")
        alts = list(request.alt_texts or []) + [None] * len(request.media_paths)
        children = []
        for i, path in enumerate(request.media_paths, start=1):
            image = publish.load_image(path)
            body: dict[str, Any] = {"image_url": stage(image.jpeg, "image/jpeg", f"apg-{tag}-{i}.jpg"),
                                    "is_carousel_item": True}
            if alts[i - 1]:
                body["alt_text"] = alts[i - 1][:ALT_TEXT_MAX]
            children.append(self._create(body, f"carousel item {i}"))
        for child in children:
            self.wait_container(child)
        body = {"media_type": "CAROUSEL", "children": ",".join(children), "caption": request.caption}
        if request.ai_label:
            body["is_ai_generated"] = True
        return self._create(body, "carousel container")

    def _reel(self, request: PublishRequest, stage, tag: str) -> str:
        body: dict[str, Any] = {"media_type": "REELS", "caption": request.caption,
                                "share_to_feed": bool(request.share_to_feed)}
        if request.ai_label:
            body["is_ai_generated"] = True
        if request.cover_path is not None and not request.cover_generated:
            cover = publish.load_image(request.cover_path)
            body["cover_url"] = stage(cover.jpeg, "image/jpeg", f"apg-{tag}-cover.jpg")
        else:
            body["thumb_offset"] = 0  # the first frame, which is what the gate extracted as cover
        if (request.alt_texts or [None])[0]:
            request.notes.append("The official Instagram API takes no alt text for reels: it was not sent.")
        if request.auto_captions:
            request.notes.append("The official Instagram API has no auto-captions option: not requested.")
        path = request.media_paths[0]
        content_type = (request.content_types or ["video/mp4"])[0] or "video/mp4"
        if self.flavor == "facebook":
            body["upload_type"] = "resumable"
            container = self._create(body, "reel container")
            self.client.rupload(container, path.read_bytes())
            return container
        body["video_url"] = stage(path, content_type, f"apg-{tag}-video.mp4")
        return self._create(body, "reel container")

    def _published(self, media_id: str, request: PublishRequest) -> dict[str, Any]:
        """Permalink and code of the new post. Never fails: the post is already live."""
        out: dict[str, Any] = {"media_id": media_id, "code": None, "url": None}
        fields = "id,permalink,media_type,timestamp,shortcode" + (",media_product_type"
                                                                   if self.flavor == "facebook" else "")
        try:
            info = self.client.get(f"/{media_id}", {"fields": fields}, what="published media")
        except InstagramError as exc:
            request.notes.append(f"Published, but the permalink could not be read: {exc}")
            return out
        permalink = info.get("permalink")
        out.update(url=permalink, permalink=permalink, code=info.get("shortcode") or code_from_permalink(permalink))
        for key in ("media_type", "media_product_type", "timestamp"):
            if info.get(key):
                out[key] = info[key]
        return out
