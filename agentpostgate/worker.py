"""Background worker: publishes due posts and executes approved interactions, one write at a time per account."""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from sqlalchemy import select

from .models import ActionRequest, ActionStatus, ChangeStatus, PostChange, PostRequest, PostStatus, Profile
from .utils import utcnow

if TYPE_CHECKING:
    from .context import AppContext

log = logging.getLogger("agentpostgate")


class Worker:
    def __init__(self, ctx: "AppContext"):
        self.ctx = ctx
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._tick_lock = threading.Lock()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="apg-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # pragma: no cover - logged and retried at the next tick
                log.exception("Worker tick failed")
            self._wake.wait(self.ctx.config.worker_interval)
            self._wake.clear()

    def tick(self) -> None:
        """One pass: for each profile, at most one write (a due post first, else the oldest queued action)."""
        from . import actions, post_changes, posts  # noqa: PLC0415 - avoid an import cycle

        if not self._tick_lock.acquire(blocking=False):
            return
        try:
            self._maintenance()
            with self.ctx.session() as db:
                due = posts.due_posts(db)
                queued = db.scalars(select(ActionRequest.profile_id).where(
                    ActionRequest.status == ActionStatus.APPROVED).distinct()).all()
                changes = db.scalars(select(PostChange.profile_id).where(
                    PostChange.status == ChangeStatus.APPROVED).distinct()).all()
                profile_ids = list(dict.fromkeys([p.profile_id for p in due if p.profile_id] + list(changes)
                                                 + list(queued)))
                for pid in profile_ids:
                    profile = db.get(Profile, pid)
                    if profile is None or not actions.write_allowed(profile):
                        continue
                    post = next((p for p in due if p.profile_id == pid), None)
                    if post is not None:
                        result = posts.publish_post(self.ctx, db, post.id)
                        if result.status in (PostStatus.PUBLISHED, PostStatus.FAILED):
                            db.refresh(profile)
                            actions.mark_write(profile)
                            db.commit()
                        continue
                    change = post_changes.next_change(db, pid)
                    if change is not None:
                        post_changes.execute_change(self.ctx, db, change.id)
                        continue
                    action = actions.next_action(db, pid)
                    if action is not None:
                        actions.execute_action(self.ctx, db, action.id)
                for orphan in (p for p in due if p.profile_id is None):
                    orphan.status = PostStatus.FAILED
                    orphan.last_error = "The profile of this post no longer exists."
                    orphan.updated_at = utcnow()
                db.commit()
        finally:
            self._tick_lock.release()

    def _maintenance(self) -> None:
        """Remove leftover staged media and refresh official API tokens. Never blocks publishing."""
        from .backends import tokens  # noqa: PLC0415 - avoid an import cycle

        try:
            self.ctx.staging.sweep()
        except Exception:  # noqa: BLE001 - logged, retried at the next tick
            log.exception("Staging sweep failed")
        try:
            tokens.refresh_due(self.ctx)
        except Exception:  # noqa: BLE001 - logged, retried at the next tick
            log.exception("Token refresh failed")


__all__ = ["Worker", "PostRequest"]
