"""Reads proxied for the agent: compact data, every third-party text screened by the inbound filter."""

from __future__ import annotations

from typing import Any, Callable

from sqlalchemy.orm import Session

from .backends import Backend
from .context import AppContext
from .models import Profile


def _read(ctx: AppContext, db: Session, profile: Profile, fetch: Callable[[Backend], Any],
          shape: Callable[[Any, Any], Any]) -> dict:
    with ctx.ig.use(profile) as backend:
        raw = fetch(backend)
    db.refresh(profile)  # the pool may have updated the account
    screen = ctx.inbound.screener(db, profile)
    data = shape(screen, raw)
    screen.finish()
    return {"data": data, "held": screen.held}


def me(ctx, db, profile):
    return _read(ctx, db, profile, lambda b: b.current_user(), lambda s, u: u)


def user_by_username(ctx, db, profile, username: str):
    return _read(ctx, db, profile, lambda b: b.user_by_username(username), lambda s, u: s.user(u))


def user(ctx, db, profile, pk: str):
    return _read(ctx, db, profile, lambda b: b.user_info(pk), lambda s, u: s.user(u))


def _media_page(s, page):
    page["media"] = [s.media(m) for m in page.get("media") or []]
    return page


def user_feed(ctx, db, profile, pk: str, max_id: str | None):
    return _read(ctx, db, profile, lambda b: b.user_feed(pk, max_id), _media_page)


def user_reels(ctx, db, profile, pk: str, max_id: str | None):
    return _read(ctx, db, profile, lambda b: b.user_reels(pk, max_id), _media_page)


def _users_page(s, page):
    page["users"] = [s.user(u) for u in page.get("users") or []]
    return page


def followers(ctx, db, profile, pk: str, max_id: str | None):
    return _read(ctx, db, profile, lambda b: b.followers(pk, max_id), _users_page)


def following(ctx, db, profile, pk: str, max_id: str | None):
    return _read(ctx, db, profile, lambda b: b.following(pk, max_id), _users_page)


def friendship(ctx, db, profile, pk: str):
    return _read(ctx, db, profile, lambda b: b.friendship(pk), lambda s, f: f)


def media(ctx, db, profile, media_id: str):
    return _read(ctx, db, profile, lambda b: b.media_info(media_id),
                 lambda s, m: s.media({k: v for k, v in m.items() if not k.startswith("_")}))


def media_comments(ctx, db, profile, media_id: str, min_id: str | None):
    def shape(s, page):
        page["comments"] = [s.comment(c, media_id) for c in page.get("comments") or []]
        return page
    return _read(ctx, db, profile, lambda b: b.media_comments(media_id, min_id), shape)


def timeline(ctx, db, profile, max_id: str | None):
    return _read(ctx, db, profile, lambda b: b.timeline(max_id), _media_page)


def notifications(ctx, db, profile):
    return _read(ctx, db, profile, lambda b: b.notifications(), lambda s, items: [s.notification(n) for n in items])


def inbox(ctx, db, profile):
    return _read(ctx, db, profile, lambda b: b.direct_inbox(), lambda s, items: [s.thread(t) for t in items])


def thread(ctx, db, profile, thread_id: str):
    return _read(ctx, db, profile, lambda b: b.direct_thread(thread_id), lambda s, t: s.thread(t))


def search_users(ctx, db, profile, q: str):
    return _read(ctx, db, profile, lambda b: b.search_users(q), lambda s, items: [s.user(u) for u in items])


def search_hashtags(ctx, db, profile, q: str):
    return _read(ctx, db, profile, lambda b: b.search_hashtag(q), lambda s, items: items)
