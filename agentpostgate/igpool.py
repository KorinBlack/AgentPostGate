"""One Instagram backend per profile, created on first use and reused; calls for an account are serialized.

``use(profile)`` yields the profile's backend: :class:`~agentpostgate.backends.app.AppBackend` (private app
API, session cookie) or, for profiles set to the official API, the Graph backend.
"""

from __future__ import annotations

import hashlib
import json
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING, Iterator

import httpx

from .backends import Backend, backend_of
from .backends.app import AppBackend
from .instagram import api
from .instagram.client import Client, InstagramError, SessionInvalid
from .instagram.device import DeviceProfile, SessionError
from .models import Profile
from .utils import iso, utcnow

if TYPE_CHECKING:
    from .context import AppContext


class WrongAccount(InstagramError):
    """The stored session belongs to another account than the one the profile expects."""


class IgPool:
    def __init__(self, ctx: "AppContext", *, transport: httpx.BaseTransport | None = None, sleep=None):
        self.ctx = ctx
        self.transport = transport
        self.sleep = sleep
        self._clients: dict[int, tuple[str, Backend]] = {}
        self._locks: dict[int, threading.RLock] = {}
        self._guard = threading.Lock()

    def lock(self, profile_id: int) -> threading.RLock:
        with self._guard:
            return self._locks.setdefault(profile_id, threading.RLock())

    def session_of(self, profile: Profile) -> str:
        if not profile.ig_session:
            raise SessionInvalid("No Instagram session is configured for this profile.")
        return self.ctx.secrets.decrypt(profile.ig_session)

    @staticmethod
    def _key(raw: str, profile: Profile) -> str:
        blob = json.dumps({"s": raw, "d": profile.device or {}, "u": profile.expected_username}, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    def _save_state(self, profile_id: int, state: dict) -> None:
        with self.ctx.session() as db:
            p = db.get(Profile, profile_id)
            if p is not None:
                p.ig_state = state
                db.commit()

    def _record_account(self, profile_id: int, account: dict) -> None:
        with self.ctx.session() as db:
            p = db.get(Profile, profile_id)
            if p is not None:
                p.account = account
                db.commit()

    def _create(self, profile: Profile, raw: str) -> Backend:
        return AppBackend(self._create_app_client(profile, raw))

    def _create_app_client(self, profile: Profile, raw: str) -> Client:
        try:
            device = DeviceProfile.from_dict(profile.device)
        except (TypeError, ValueError) as exc:
            raise InstagramError(f"Invalid device profile: {exc}") from exc
        kwargs = {"sleep": self.sleep} if self.sleep else {}
        try:
            client = Client(raw, device, state=profile.ig_state or {},
                            save_state=lambda st, pid=profile.id: self._save_state(pid, st),
                            transport=self.transport, **kwargs)
        except SessionError as exc:
            raise SessionInvalid(str(exc)) from exc
        try:
            me = api.current_user(client)
        except InstagramError as exc:
            client.close()
            self._record_account(profile.id, {"username": None, "pk": None, "checked_at": iso(utcnow()),
                                              "error": str(exc)})
            raise
        expected = (profile.expected_username or "").strip().lstrip("@").lower()
        account = {"username": me.get("username"), "pk": me.get("pk"), "checked_at": iso(utcnow()), "error": None}
        if expected and (me.get("username") or "").lower() != expected:
            client.close()
            account["error"] = f"session belongs to @{me.get('username')}, expected @{expected}"
            self._record_account(profile.id, account)
            raise WrongAccount(f"The stored session belongs to @{me.get('username')}, but this profile expects "
                               f"@{expected}. Nothing was done.")
        self._record_account(profile.id, account)
        return client

    def _get(self, profile: Profile) -> Backend:
        raw = self.session_of(profile)
        key = self._key(raw, profile)
        cached = self._clients.get(profile.id)
        if cached and cached[0] == key:
            return cached[1]
        if cached:
            cached[1].close()
            self._clients.pop(profile.id, None)
        backend = self._create(profile, raw)
        self._clients[profile.id] = (key, backend)
        return backend

    @contextmanager
    def use(self, profile: Profile) -> Iterator[Backend]:
        """The profile's backend, holding the account lock for the duration of the block."""
        with self.lock(profile.id):
            backend = self._get(profile)
            try:
                yield backend
            except SessionInvalid:
                self.invalidate(profile.id)
                raise

    def check(self, profile: Profile) -> dict:
        """Verify the session (fresh client) and return the account."""
        self.invalidate(profile.id)
        with self.use(profile) as backend:
            return {"username": None, "pk": backend.user_id} | (self._account_of(profile.id) or {})

    def _account_of(self, profile_id: int) -> dict | None:
        with self.ctx.session() as db:
            p = db.get(Profile, profile_id)
            return dict(p.account) if p and p.account else None

    def invalidate(self, profile_id: int) -> None:
        with self._guard:
            cached = self._clients.pop(profile_id, None)
        if cached:
            cached[1].close()

    def close(self) -> None:
        with self._guard:
            clients = list(self._clients.values())
            self._clients.clear()
        for _, client in clients:
            client.close()
