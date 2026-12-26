"""Application context: database, encryption, HTTP client, Instagram clients, worker and notifications."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from . import __version__
from .config import Config
from .db import Base, make_engine, make_session_factory
from .fields import resolve_config
from .migrate import add_missing_columns
from .models import (
    ActionEvent,
    ActionRequest,
    ActionStatus,
    NotificationChannel,
    Operator,
    PostChange,
    PostEvent,
    PostRequest,
    PostStatus,
    Profile,
    QuarantineItem,
    Setting,
)
from .notifiers import Event, Notifier, get_notifier_class
from .security import LoginRateLimiter, SecretBox, generate_password, hash_password
from .utils import iso, truncate, utcnow

log = logging.getLogger("agentpostgate")

RUNTIME_DEFAULTS: dict[str, Any] = {
    "dashboard_url": "",
}


def get_runtime_settings(db: Session) -> dict[str, Any]:
    values = dict(RUNTIME_DEFAULTS)
    for row in db.scalars(select(Setting)):
        if row.key in RUNTIME_DEFAULTS:
            values[row.key] = row.value
    return values


def set_runtime_settings(db: Session, values: dict[str, Any]) -> None:
    for key, value in values.items():
        if key not in RUNTIME_DEFAULTS:
            continue
        row = db.get(Setting, key)
        if row is None:
            db.add(Setting(key=key, value=value))
        else:
            row.value = value


class AppContext:
    def __init__(
        self,
        config: Config,
        *,
        http_client: httpx.Client | None = None,
        sync_notifications: bool = False,
        notification_retry_delays: tuple[float, ...] = (2.0, 10.0),
        ig_transport: httpx.BaseTransport | None = None,
        ig_sleep=None,
        meta_transport: httpx.BaseTransport | None = None,
        google_transport: httpx.BaseTransport | None = None,
    ):
        from .igpool import IgPool  # noqa: PLC0415 - avoid an import cycle
        from .inbound_service import InboundService  # noqa: PLC0415
        from .staging import StagingService  # noqa: PLC0415
        from .worker import Worker  # noqa: PLC0415

        self.config = config
        config.data_dir.mkdir(parents=True, exist_ok=True)
        config.media_dir.mkdir(parents=True, exist_ok=True)
        self.engine = make_engine(config.database_url)
        self.SessionLocal = make_session_factory(self.engine)
        self.secrets = SecretBox.from_config(config)
        self.http = http_client or httpx.Client(
            timeout=httpx.Timeout(10.0), headers={"User-Agent": f"AgentPostGate/{__version__}"}
        )
        self.login_limiter = LoginRateLimiter()
        self.notifications = NotificationDispatcher(
            self, sync=sync_notifications, retry_delays=notification_retry_delays
        )
        # Official APIs: Meta (graph.instagram.com, graph.facebook.com, rupload.facebook.com) and Google (Drive).
        self.meta_transport = meta_transport
        self.google_transport = google_transport
        self.ig = IgPool(self, transport=ig_transport, sleep=ig_sleep)
        self.staging = StagingService(self, transport=google_transport)
        self.inbound = InboundService(self)
        self.worker = Worker(self)
        self.bootstrap_password: str | None = None

    # ------------------------------------------------------------------ db
    @contextmanager
    def session(self) -> Iterator[Session]:
        db = self.SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def init_db(self, *, bootstrap: bool = True) -> None:
        Base.metadata.create_all(self.engine)
        add_missing_columns(self.engine)
        with self.session() as db:
            if bootstrap:
                self._bootstrap_operator(db)
            self._recover_interrupted(db)
            db.commit()

    def _bootstrap_operator(self, db: Session) -> None:
        if db.scalar(select(func.count(Operator.id))):
            return
        password = self.config.admin_password or generate_password()
        db.add(Operator(username=self.config.admin_username, password_hash=hash_password(password)))
        if not self.config.admin_password:
            self.bootstrap_password = password
            banner = "=" * 72
            log.warning(
                "\n%s\nCreated the first operator account.\n  username: %s\n  password: %s\n"
                "Sign in and change it from Settings > Account.\n%s",
                banner,
                self.config.admin_username,
                password,
                banner,
            )
        else:
            log.info("Created operator %r from APG_ADMIN_USERNAME / APG_ADMIN_PASSWORD.", self.config.admin_username)

    def _recover_interrupted(self, db: Session) -> None:
        """Work left half-done by a dead process is never repeated blindly."""
        posts = list(db.scalars(select(PostRequest).where(PostRequest.status == PostStatus.PUBLISHING)))
        for post in posts:
            post.status = PostStatus.FAILED
            post.last_error = "Publishing was interrupted by a restart. Check the Instagram profile before retrying."
            post.updated_at = utcnow()
            db.add(PostEvent(post_id=post.id, type="failed", actor="system", message=post.last_error))
        actions = list(db.scalars(select(ActionRequest).where(ActionRequest.status == ActionStatus.EXECUTING)))
        for action in actions:
            action.status = ActionStatus.FAILED
            action.last_error = "Interrupted by a restart. Check Instagram before retrying."
            action.updated_at = utcnow()
            db.add(ActionEvent(action_id=action.id, type="failed", actor="system", message=action.last_error))
        changes = list(db.scalars(select(PostChange).where(PostChange.status == "executing")))
        for change in changes:
            change.status = "failed"
            change.last_error = "Interrupted by a restart. Check the post on Instagram before retrying."
            change.updated_at = utcnow()
            db.add(PostEvent(post_id=change.post_id, type="change_failed", actor="system",
                             message=f"{change.type}: {change.last_error}"))
        if posts or actions or changes:
            log.warning("Marked %d interrupted posts, %d actions and %d post changes as failed.", len(posts),
                        len(actions), len(changes))

    def dashboard_url(self, db: Session) -> str | None:
        base = (get_runtime_settings(db).get("dashboard_url") or self.config.public_url or "").strip()
        return base.rstrip("/") or None

    def close(self) -> None:
        self.worker.stop()
        self.notifications.shutdown()
        self.ig.close()
        self.staging.close()
        self.http.close()
        self.engine.dispose()


# --------------------------------------------------------------------------- notifications

def _post_title(post: PostRequest) -> str:
    kind = {"reel": "Reel", "carousel": "Carousel", "photo": "Photo"}.get(post.kind, post.kind)
    first = (post.caption or "").strip().splitlines()[0] if (post.caption or "").strip() else ""
    return f"{kind}: {truncate(first, 120)}" if first else kind


def snapshot(obj: Any) -> tuple[str, dict[str, Any]]:
    """(route, payload) for a post, action or quarantine item, in the shape the notifiers expect."""
    if isinstance(obj, PostRequest):
        return f"posts/{obj.id}", {
            "kind": "post", "id": obj.id, "status": obj.status, "subject": _post_title(obj),
            "profile": obj.profile_name, "agent": obj.agent_name,
            "from": obj.agent_name or obj.profile_name, "to": [f"Instagram {obj.kind}"],
            "comment": obj.agent_comment, "decision_comment": obj.decision_comment, "decided_by": obj.decided_by,
            "error": obj.last_error, "created_at": iso(obj.created_at), "scheduled_at": iso(obj.scheduled_at),
            "published_at": iso(obj.published_at), "instagram": obj.instagram,
        }
    if isinstance(obj, ActionRequest):
        target = obj.target or {}
        to = target.get("username") or target.get("media_code") or target.get("thread_id") or target.get("media_id")
        return f"interactions/{obj.id}", {
            "kind": "action", "id": obj.id, "status": obj.status,
            "subject": f"{obj.type}: {truncate(obj.text or '', 120)}" if obj.text else obj.type,
            "profile": obj.profile_name, "agent": obj.agent_name,
            "from": obj.agent_name or obj.profile_name, "to": [str(to)] if to else [],
            "comment": obj.reason, "decision_comment": obj.decision_comment, "decided_by": obj.decided_by,
            "error": obj.last_error, "created_at": iso(obj.created_at),
        }
    if isinstance(obj, PostChange):
        post = obj.post
        what = {"edit_caption": "Edit caption", "archive": "Archive", "unarchive": "Unarchive", "delete": "Delete",
                "pin_comment": "Pinned comment"}.get(obj.type, obj.type)
        return f"posts/{obj.post_id}", {
            "kind": "post_change", "id": obj.id, "status": obj.status,
            "subject": f"{what} on {_post_title(post)}" if post else what,
            "profile": post.profile_name if post else "", "from": obj.requested_by,
            "to": [(post.instagram or {}).get("url") or "Instagram post"] if post else [],
            "comment": obj.reason, "decision_comment": obj.decision_comment, "decided_by": obj.decided_by,
            "error": obj.last_error, "created_at": iso(obj.created_at),
        }
    if isinstance(obj, QuarantineItem):
        return f"quarantine/{obj.id}", {
            "kind": "quarantine", "id": obj.id, "status": obj.status,
            "subject": f"{obj.source} from @{obj.author or '?'} (score {obj.score:.2f})",
            "profile": obj.profile_name, "from": obj.author or "", "to": [obj.profile_name],
            "comment": "Reasons: " + ", ".join(obj.reasons or []), "decision_comment": None, "decided_by": None,
            "error": None, "created_at": iso(obj.first_seen_at),
        }
    if isinstance(obj, Notice):
        return obj.route, {
            "kind": obj.kind, "id": obj.id, "status": obj.status, "subject": obj.subject,
            "profile": obj.profile_name, "from": "system", "to": [obj.profile_name] if obj.profile_name else [],
            "comment": "", "decision_comment": None, "decided_by": None, "error": obj.error,
            "created_at": iso(utcnow()),
        }
    raise TypeError(f"Cannot notify about {type(obj).__name__}")


@dataclass
class Notice:
    """An operator alert that is not about a post, an interaction or a held text (tokens, media staging)."""

    kind: str  # "profile" | "staging"
    id: str
    subject: str
    route: str  # dashboard route, e.g. "profiles/3"
    error: str | None = None
    status: str = "error"
    profile_id: int | None = None
    profile_name: str = ""


class NotificationDispatcher:
    def __init__(self, ctx: AppContext, *, sync: bool, retry_delays: tuple[float, ...]):
        self.ctx = ctx
        self.sync = sync
        self.retry_delays = retry_delays
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="notify")

    def build(self, channel: NotificationChannel) -> Notifier:
        cls = get_notifier_class(channel.type)
        return cls(resolve_config(cls.fields, channel.config or {}, self.ctx.secrets), self.ctx.http)

    def make_event(self, db: Session, event_type: str, obj: Any) -> Event:
        base = self.ctx.dashboard_url(db)
        route, payload = snapshot(obj)
        return Event(
            type=event_type,
            occurred_at=iso(utcnow()),
            profile_id=getattr(obj, "profile_id", None),
            request=payload,
            url=f"{base}/#/{route}" if base else None,
        )

    def emit(self, db: Session, event_type: str, obj: Any) -> None:
        event = self.make_event(db, event_type, obj)
        if self.sync:
            self._deliver(event)
        else:
            self._executor.submit(self._deliver_safely, event)

    def _deliver_safely(self, event: Event) -> None:
        try:
            self._deliver(event)
        except Exception:  # pragma: no cover - logged, never raised into the pool
            log.exception("Notification dispatch failed for %s", event.type)

    def _deliver(self, event: Event) -> None:
        with self.ctx.session() as db:
            channels = db.scalars(select(NotificationChannel).where(NotificationChannel.enabled.is_(True))).all()
            profile = db.get(Profile, event.profile_id) if event.profile_id else None
            replace = profile is not None and (profile.notify_mode or "add") == "replace"
            for channel in channels:
                if event.type not in (channel.events or []):
                    continue
                if channel.profile_ids:
                    if event.profile_id not in channel.profile_ids:
                        continue  # a channel of other profiles
                elif replace:
                    continue  # global channel, silenced by the profile's own channels
                error = self._send_with_retries(channel, event)
                db.execute(
                    update(NotificationChannel)
                    .where(NotificationChannel.id == channel.id)
                    .values(
                        last_status="error" if error else "ok",
                        last_error=truncate(error, 1000) if error else None,
                        last_sent_at=utcnow(),
                    )
                )
                db.commit()

    def _send_with_retries(self, channel: NotificationChannel, event: Event) -> str | None:
        error: str | None = None
        for delay in (0.0, *self.retry_delays):
            if delay:
                time.sleep(delay)
            try:
                self.build(channel).send(event)
                return None
            except Exception as exc:  # noqa: BLE001 - any failure is recorded on the channel
                error = str(exc) or exc.__class__.__name__
        log.warning("Notification channel %r (%s) failed: %s", channel.name, channel.type, error)
        return error

    def send_test(self, db: Session, channel: NotificationChannel) -> None:
        base = self.ctx.dashboard_url(db)
        event = Event(
            type="post.created",
            occurred_at=iso(utcnow()),
            profile_id=None,
            request={
                "kind": "post", "id": "0" * 32, "status": "pending",
                "subject": "Reel: test notification from AgentPostGate", "profile": "test-profile",
                "from": "test-profile", "to": ["Instagram reel"],
                "comment": "This is a test message sent from the notification settings.",
                "decision_comment": None, "decided_by": None, "error": None, "created_at": iso(utcnow()),
            },
            url=f"{base}/#/posts" if base else None,
        )
        self.build(channel).send(event)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=False)
