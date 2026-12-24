"""Reads and actions on the app API. Results are already compacted (compact.py).

Permissions are not checked here: the services do it before calling.
"""

from __future__ import annotations

import json
import time
import uuid

from . import compact
from .device import user_breadcrumb
from .client import Client, InstagramError


def _tz() -> str:
    return str(-time.timezone)


# ---------------------------------------------------------------------- #
# Reads
# ---------------------------------------------------------------------- #

def current_user(c: Client) -> dict:
    data = c.get("/api/v1/accounts/current_user/", {"edit": "true"})
    user = data.get("user") or {}
    if not user.get("pk"):
        raise InstagramError("current_user: no user in the response")
    return compact.user(user)


def user_by_username(c: Client, username: str) -> dict:
    username = username.strip().lstrip("@")
    return compact.user(c.get(f"/api/v1/users/{username}/usernameinfo/").get("user"))


def user_info(c: Client, user_id: str) -> dict:
    return compact.user(c.get(f"/api/v1/users/{user_id}/info/").get("user"))


def search_users(c: Client, query: str, count: int = 10) -> list[dict]:
    data = c.get("/api/v1/users/search/", {"q": query, "count": str(count), "timezone_offset": _tz(),
                                           "search_surface": "user_search_page"})
    return [compact.user(u) for u in (data.get("users") or [])[:count]]


def user_feed(c: Client, user_id: str, max_id: str | None = None) -> dict:
    params = {"count": "12"}
    if max_id:
        params["max_id"] = max_id
    data = c.get(f"/api/v1/feed/user/{user_id}/", params)
    return {"media": [compact.media(m) for m in data.get("items") or []],
            "next_max_id": data.get("next_max_id") if data.get("more_available") else None}


def user_reels(c: Client, user_id: str, max_id: str | None = None) -> dict:
    form = {"target_user_id": str(user_id), "page_size": "12", "include_feed_video": "true",
            "_uuid": c.ids["device_id"]}
    if max_id:
        form["max_id"] = max_id
    data = c.post("/api/v1/clips/user/", form, signed=False)
    items = [i.get("media") or {} for i in data.get("items") or []]
    paging = data.get("paging_info") or {}
    return {"media": [compact.media(m) for m in items],
            "next_max_id": paging.get("max_id") if paging.get("more_available") else None}


def media_info(c: Client, media_id: str) -> dict:
    items = c.get(f"/api/v1/media/{media_id}/info/").get("items") or []
    if not items:
        raise InstagramError(f"media {media_id}: no content")
    return compact.media(items[0]) | {"_owner_pk": str((items[0].get("user") or {}).get("pk") or ""),
                                       "_media_type": items[0].get("media_type")}


def media_comments(c: Client, media_id: str, min_id: str | None = None) -> dict:
    params = {"can_support_threading": "true", "permalink_enabled": "false"}
    if min_id:
        params["min_id"] = min_id
    data = c.get(f"/api/v1/media/{media_id}/comments/", params)
    return {"comments": [compact.comment(x) for x in data.get("comments") or []],
            "total": data.get("comment_count"),
            "next_min_id": data.get("next_min_id") if data.get("has_more_headload_comments") else None}


def friendship(c: Client, user_id: str) -> dict:
    data = c.get(f"/api/v1/friendships/show/{user_id}/")
    keys = ("following", "followed_by", "blocking", "is_private", "incoming_request", "outgoing_request",
            "muting")
    return {k: data.get(k) for k in keys if k in data}


def _follow_list(c: Client, user_id: str, which: str, max_id: str | None) -> dict:
    params = {"count": "50", "search_surface": "follow_list_page",
              "rank_token": f"{c.user_id}_{c.ids['device_id']}"}
    if max_id:
        params["max_id"] = max_id
    data = c.get(f"/api/v1/friendships/{user_id}/{which}/", params)
    return {"users": [compact.user(u) for u in data.get("users") or []], "next_max_id": data.get("next_max_id")}


def followers(c: Client, user_id: str, max_id: str | None = None) -> dict:
    return _follow_list(c, user_id, "followers", max_id)


def following(c: Client, user_id: str, max_id: str | None = None) -> dict:
    return _follow_list(c, user_id, "following", max_id)


def timeline(c: Client, max_id: str | None = None) -> dict:
    form = {
        "is_prefetch": "0", "feed_view_info": "[]", "seen_posts": "", "phone_id": c.ids["phone_id"],
        "is_pull_to_refresh": "0", "battery_level": "87", "timezone_offset": _tz(),
        "_uuid": c.ids["device_id"], "device_id": c.ids["android_id"], "request_id": str(uuid.uuid4()),
        "is_charging": "1", "will_sound_on": "0", "is_async_ads_in_headload_enabled": "0",
        "rti_delivery_backend": "0", "is_async_ads_double_request": "0", "is_async_ads_rti": "0",
        "bloks_versioning_id": c.device.bloks_version_id,
        "reason": "pagination" if max_id else "cold_start_fetch",
    }
    if max_id:
        form["max_id"] = max_id
    data = c.post("/api/v1/feed/timeline/", form, signed=False)
    items = [i.get("media_or_ad") or i for i in data.get("feed_items") or data.get("items") or []]
    return {"media": [compact.media(m) for m in items if m.get("code")],
            "next_max_id": data.get("next_max_id") if data.get("more_available") else None}


def notifications(c: Client) -> list[dict]:
    data = c.get("/api/v1/news/inbox/", {"mark_as_seen": "false", "timezone_offset": _tz()})
    stories = (data.get("new_stories") or []) + (data.get("old_stories") or [])
    return [compact.notification(s) for s in stories[:30]]


def direct_inbox(c: Client) -> list[dict]:
    data = c.get("/api/v1/direct_v2/inbox/", {"visual_message_return_type": "unseen", "persistentBadging": "true",
                                              "thread_message_limit": "5", "limit": "20"})
    return [compact.thread(t) for t in (data.get("inbox") or {}).get("threads") or []]


def direct_thread(c: Client, thread_id: str) -> dict:
    data = c.get(f"/api/v1/direct_v2/threads/{thread_id}/", {"visual_message_return_type": "unseen",
                                                             "limit": "20"})
    t = data.get("thread") or {}
    return compact.thread(t) | {"messages": [compact.message(i, c.user_id) for i in t.get("items") or []]}


def search_hashtag(c: Client, query: str) -> list[dict]:
    data = c.get("/api/v1/tags/search/", {"q": query.lstrip("#"), "count": "20", "timezone_offset": _tz()})
    return [{"name": r.get("name"), "posts": r.get("media_count")} for r in data.get("results") or []]


# ---------------------------------------------------------------------- #
# Actions (gated by the services)
# ---------------------------------------------------------------------- #

def comment(c: Client, media_id: str, text: str, reply_to: str | None = None) -> dict:
    data = {
        "delivery_class": "organic", "feed_position": "0",
        "container_module": "self_comments_v2_feed_contextual_self_profile",
        "user_breadcrumb": user_breadcrumb(len(text)), "idempotence_token": str(uuid.uuid4()),
        "comment_text": text, "radio_type": "wifi-none", **c.defaults(),
    }
    if reply_to:
        data["replied_to_comment_id"] = str(reply_to)
    result = c.post(f"/api/v1/media/{media_id}/comment/", data)
    return compact.comment(result.get("comment"))


def delete_comment(c: Client, media_id: str, comment_pk: str) -> dict:
    c.post(f"/api/v1/media/{media_id}/comment/bulk_delete/", {"comment_ids_to_delete": str(comment_pk),
                                                              **c.defaults()})
    return {"deleted": str(comment_pk)}


def like(c: Client, media_id: str, on: bool = True) -> dict:
    data = {"media_id": str(media_id), "radio_type": "wifi-none", "module_name": "feed_timeline",
            "container_module": "feed_timeline", **c.defaults()}
    c.post(f"/api/v1/media/{media_id}/{'like' if on else 'unlike'}/", data, extra=f"d={1 if on else 0}")
    return {"media_id": str(media_id), "like": on}


def follow(c: Client, user_id: str, on: bool = True) -> dict:
    data = c.post(f"/api/v1/friendships/{'create' if on else 'destroy'}/{user_id}/",
                  {"user_id": str(user_id), "radio_type": "wifi-none", **c.defaults()})
    status = data.get("friendship_status") or {}
    return {"user_id": str(user_id), "following": status.get("following"),
            "requested": status.get("outgoing_request")}


def send_direct_text(c: Client, thread_id: str, text: str) -> dict:
    token = str(uuid.uuid4().int >> 64)
    form = {"action": "send_item", "is_x_transport_forward": "false", "is_shh_mode": "0",
            "send_attribution": "direct_thread", "client_context": token, "mutation_token": token,
            "offline_threading_id": token, "_uuid": c.ids["device_id"], "device_id": c.ids["android_id"],
            "text": text, "thread_ids": json.dumps([str(thread_id)])}
    data = c.post("/api/v1/direct_v2/threads/broadcast/text/", form, signed=False)
    payload = data.get("payload") or {}
    return {"thread_id": payload.get("thread_id") or str(thread_id), "item_id": payload.get("item_id")}


def archive(c: Client, media_id: str, on: bool = True) -> dict:
    """Hide a post from the profile ("only me") or show it again."""
    c.post(f"/api/v1/media/{media_id}/{'only_me' if on else 'undo_only_me'}/",
           {"media_id": str(media_id), **c.defaults()})
    return {"media_id": str(media_id), "archived": on}


def pin_comment(c: Client, media_id: str, comment_pk: str) -> dict:
    c.post(f"/api/v1/media/{media_id}/pin_comment/{comment_pk}/", {**c.defaults()})
    return {"media_id": str(media_id), "pinned": str(comment_pk)}


def edit_caption(c: Client, media_id: str, text: str) -> dict:
    data = c.post(f"/api/v1/media/{media_id}/edit_media/", {"caption_text": text, **c.defaults()})
    return compact.media(data.get("media"))


def delete_media(c: Client, media_id: str, media_type: int) -> dict:
    kind = {1: "PHOTO", 2: "VIDEO", 8: "CAROUSEL"}.get(media_type, "PHOTO")
    data = c.post(f"/api/v1/media/{media_id}/delete/", {"media_id": str(media_id), "igtv_feed_preview": "false",
                                                        **c.defaults()}, params={"media_type": kind})
    return {"media_id": str(media_id), "deleted": bool(data.get("did_delete", True))}
