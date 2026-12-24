"""Applies the inbound filter to everything read from Instagram and keeps the quarantine."""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .inbound import DEFAULT_SETTINGS, PLACEHOLDER, InboundFilter
from .models import Profile, QuarantineItem, QuarantineStatus
from .utils import utcnow

if TYPE_CHECKING:
    from .context import AppContext

_CACHE_SIZE = 5000


def inbound_settings(ctx: "AppContext", profile: Profile) -> dict[str, Any]:
    settings = dict(DEFAULT_SETTINGS) | dict(profile.inbound or {})
    key = settings.get("classifier_api_key") or ""
    settings["classifier_api_key"] = ctx.secrets.decrypt(key) if key else ""
    return settings


class InboundService:
    def __init__(self, ctx: "AppContext"):
        self.ctx = ctx
        self._allowed: OrderedDict[str, str] = OrderedDict()  # fingerprint -> clean text
        self._lock = threading.Lock()

    @staticmethod
    def fingerprint(profile_id: int, source: str, ref: dict, text: str, settings_hash: str) -> str:
        blob = json.dumps([profile_id, source, ref, text, settings_hash], sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()

    def _remember(self, fp: str, clean: str) -> None:
        with self._lock:
            self._allowed[fp] = clean
            self._allowed.move_to_end(fp)
            while len(self._allowed) > _CACHE_SIZE:
                self._allowed.popitem(last=False)

    def screener(self, db: Session, profile: Profile) -> "Screener":
        return Screener(self, db, profile)


class Screener:
    """Screens the text fields of one read response. Call ``finish()`` after committing to notify."""

    def __init__(self, svc: InboundService, db: Session, profile: Profile):
        self.svc = svc
        self.db = db
        self.profile = profile
        self.settings = inbound_settings(svc.ctx, profile)
        account = profile.account or {}
        names = sorted({n for n in (profile.name, profile.expected_username, account.get("username"),
                                    account.get("full_name"), *(a.name for a in profile.agents)) if n})
        self.settings_hash = hashlib.sha256(json.dumps(
            {k: v for k, v in self.settings.items() if k != "classifier_api_key"} | {"agent_names": names},
            sort_keys=True,
        ).encode()).hexdigest()[:16]
        self.filter = InboundFilter(self.settings, svc.ctx.http, agent_names=names)
        self.own = ((profile.account or {}).get("username") or profile.expected_username or "").lower()
        self.held = 0
        self.new_items: list[QuarantineItem] = []

    # ------------------------------------------------------------------ core
    def text(self, value: Any, *, source: str, ref: dict, author: str | None) -> Any:
        if not isinstance(value, str) or not value.strip():
            return value
        if author and self.own and author.lower() == self.own:
            return value
        ref = {k: str(v) for k, v in ref.items() if v}
        # the quarantine key ignores filter settings: a decision on a text stays valid
        qfp = self.svc.fingerprint(self.profile.id, source, ref, value, "")
        item = self.db.scalar(select(QuarantineItem).where(QuarantineItem.profile_id == self.profile.id,
                                                           QuarantineItem.fingerprint == qfp))
        if item is not None:
            item.seen_count += 1
            item.last_seen_at = utcnow()
            if item.status == QuarantineStatus.RELEASED:
                return item.clean_text
            self.held += 1
            return PLACEHOLDER.format(id=item.id)
        cache_fp = self.svc.fingerprint(self.profile.id, source, ref, value, self.settings_hash)
        cached = self.svc._allowed.get(cache_fp)
        if cached is not None:
            return cached
        verdict = self.filter.scan(value, source=source, author=author)
        if verdict.action != "hold":
            self.svc._remember(cache_fp, verdict.clean_text)
            return verdict.clean_text
        item = QuarantineItem(profile_id=self.profile.id, profile_name=self.profile.name, fingerprint=qfp,
                              source=source, ref=ref, author=author, text=value, clean_text=verdict.clean_text,
                              score=round(float(verdict.score), 3), reasons=list(verdict.reasons))
        try:
            with self.db.begin_nested():
                self.db.add(item)
                self.db.flush()
        except IntegrityError:  # another request quarantined the same text meanwhile
            item = self.db.scalar(select(QuarantineItem).where(QuarantineItem.profile_id == self.profile.id,
                                                               QuarantineItem.fingerprint == qfp))
        else:
            self.new_items.append(item)
        self.held += 1
        return PLACEHOLDER.format(id=item.id)

    def finish(self) -> None:
        self.db.commit()
        for item in self.new_items:
            self.svc.ctx.notifications.emit(self.db, "quarantine.held", item)
        self.new_items = []

    # ------------------------------------------------------------------ shapes
    def user(self, u: dict) -> dict:
        if not u:
            return u
        ref = {"user_id": u.get("pk")}
        author = u.get("username")
        for field, source in (("full_name", "full_name"), ("biography", "bio")):
            if field in u:
                u[field] = self.text(u[field], source=source, ref=ref, author=author)
        return u

    def media(self, m: dict) -> dict:
        if m and "caption" in m:
            m["caption"] = self.text(m["caption"], source="caption", ref={"media_id": m.get("id")},
                                     author=m.get("author"))
        return m

    def comment(self, c: dict, media_id: str) -> dict:
        if c and "text" in c:
            c["text"] = self.text(c["text"], source="comment", ref={"media_id": media_id, "comment_id": c.get("pk")},
                                  author=c.get("author"))
        return c

    def thread(self, t: dict) -> dict:
        if not t:
            return t
        ref = {"thread_id": t.get("thread_id")}
        if "title" in t:
            t["title"] = self.text(t["title"], source="thread_title", ref=ref, author=None)
        if t.get("last") and t.get("last_from") != (self.profile.account or {}).get("pk"):
            t["last"] = self.text(t["last"], source="dm", ref=ref | {"user_id": t.get("last_from")}, author=None)
        for msg in t.get("messages") or []:
            if msg.get("text") and msg.get("from") != "me":
                msg["text"] = self.text(msg["text"], source="dm",
                                        ref=ref | {"item_id": msg.get("item_id"), "user_id": msg.get("from")},
                                        author=None)
        return t

    def notification(self, n: dict) -> dict:
        if n and "text" in n:
            n["text"] = self.text(n["text"], source="notification", ref={"user_id": n.get("user_pk"),
                                                                         "at": n.get("at")}, author=None)
        return n
