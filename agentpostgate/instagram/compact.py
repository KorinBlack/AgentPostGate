"""Reduce Instagram responses to what an agent needs: a raw feed response weighs hundreds of kB."""

from __future__ import annotations

from datetime import datetime, timezone


def _ts(value) -> str | None:
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OSError):
        return None


def _cut(text, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "")}


def user(u: dict | None) -> dict:
    u = u or {}
    out = {
        "pk": str(u.get("pk") or u.get("id") or ""),
        "username": u.get("username"),
        "full_name": u.get("full_name"),
        "is_private": u.get("is_private"),
        "is_verified": u.get("is_verified"),
    }
    for key in ("follower_count", "following_count", "media_count"):
        if key in u:
            out[key] = u[key]
    if u.get("biography"):
        out["biography"] = _cut(u["biography"], 500)
    if u.get("external_url"):
        out["external_url"] = u["external_url"]
    return _clean(out)


MEDIA_KINDS = {1: "photo", 2: "video", 8: "carousel"}


def media(m: dict | None) -> dict:
    m = m or {}
    code = m.get("code")
    is_reel = m.get("product_type") == "clips"
    caption = (m.get("caption") or {}).get("text") if isinstance(m.get("caption"), dict) else None
    out = {
        "id": m.get("id") or (str(m["pk"]) if m.get("pk") else None),
        "pk": str(m.get("pk") or ""),
        "code": code,
        "url": f"https://www.instagram.com/{'reel' if is_reel else 'p'}/{code}/" if code else None,
        "kind": "reel" if is_reel else MEDIA_KINDS.get(m.get("media_type"), m.get("media_type")),
        "author": (m.get("user") or {}).get("username"),
        "author_pk": str((m.get("user") or {}).get("pk") or "") or None,
        "taken_at": _ts(m.get("taken_at")),
        "caption": _cut(caption, 1000) if caption else None,
        "likes": m.get("like_count"),
        "comments": m.get("comment_count"),
        "plays": m.get("play_count") or m.get("ig_play_count"),
        "slides": m.get("carousel_media_count"),
    }
    return _clean(out)


def comment(c: dict | None) -> dict:
    c = c or {}
    return _clean({
        "pk": str(c.get("pk") or ""),
        "author": (c.get("user") or {}).get("username"),
        "author_pk": str((c.get("user") or {}).get("pk") or "") or None,
        "text": _cut(c.get("text"), 1000),
        "created_at": _ts(c.get("created_at")),
        "likes": c.get("comment_like_count"),
        "replies": c.get("child_comment_count"),
    })


def thread(t: dict | None) -> dict:
    t = t or {}
    items = t.get("items") or []
    last = items[0] if items else {}
    return _clean({
        "thread_id": t.get("thread_id"),
        "users": [u.get("username") for u in t.get("users") or []],
        "title": t.get("thread_title"),
        "last": _cut(last.get("text"), 500) if last.get("text") else last.get("item_type"),
        "last_from": str(last.get("user_id")) if last.get("user_id") else None,
        "last_at": _ts(int(last["timestamp"]) // 1_000_000) if last.get("timestamp") else None,
        "pending_request": t.get("pending") or None,
    })


def message(i: dict | None, me: str) -> dict:
    i = i or {}
    return _clean({
        "item_id": i.get("item_id"),
        "from": "me" if str(i.get("user_id")) == str(me) else str(i.get("user_id") or ""),
        "type": i.get("item_type"),
        "text": _cut(i.get("text"), 2000) if i.get("text") else None,
        "at": _ts(int(i["timestamp"]) // 1_000_000) if i.get("timestamp") else None,
    })


def notification(s: dict | None) -> dict:
    s = s or {}
    args = s.get("args") or {}
    return _clean({
        "text": _cut(args.get("rich_text") or args.get("text"), 500),
        "at": _ts(args.get("timestamp")),
        "media": [str(m.get("id")) for m in args.get("media") or []] or None,
        "user_pk": str(args.get("profile_id")) if args.get("profile_id") else None,
    })
