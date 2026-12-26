"""Media staging: short-lived public copies of media files for the official Instagram API.

The Instagram Platform API does not take uploads for images (and, with Instagram Login, for videos): Meta
fetches each file from a public URL. A :class:`MediaStager` makes a file public just for the publication;
the first implementation is Google Drive (:mod:`agentpostgate.gdrive`).

Every staged file is recorded in ``staged_media`` before it is shared, and unstaged in a ``finally`` after
the publication. A sweep (at startup and every worker tick) deletes what a crash left behind.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import secrets
import threading
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import __version__
from .gdrive import (
    DEFAULT_URL_TEMPLATE,
    REDIRECT_URI,
    SCOPE,
    GoogleDriveStager,
    ReauthRequired,
    StagingError,
    consent_url,
    exchange_code,
    parse_code,
    pkce_pair,
)
from .models import Setting, StagedMedia
from .utils import iso, parse_iso, utcnow

if TYPE_CHECKING:
    from .context import AppContext

log = logging.getLogger("agentpostgate")

SETTING_KEY = "staging"
PENDING_TTL = timedelta(minutes=30)

__all__ = ["MediaStager", "StagedFile", "StagingService", "StagingError", "ReauthRequired", "stager_status"]


@dataclass
class StagedFile:
    url: str
    handle: dict[str, Any]
    provider: str = ""
    row_id: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class MediaStager(Protocol):
    provider: str

    def stage(self, data: Path | bytes, content_type: str, name: str, *, on_uploaded=None) -> StagedFile: ...

    def unstage(self, handle: dict) -> None: ...


# --------------------------------------------------------------------------- settings

def load_settings(db: Session) -> dict[str, Any]:
    row = db.get(Setting, SETTING_KEY)
    return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


def save_settings(db: Session, values: dict[str, Any]) -> dict[str, Any]:
    row = db.get(Setting, SETTING_KEY)
    merged = (dict(row.value) if row is not None and isinstance(row.value, dict) else {}) | values
    if row is None:
        db.add(Setting(key=SETTING_KEY, value=merged))
    else:
        row.value = merged
    db.commit()
    return merged


def stager_status(db: Session) -> dict[str, Any]:
    s = load_settings(db)
    configured = bool(s.get("client_id") and s.get("client_secret"))
    authorized = bool(s.get("refresh_token"))
    needs_reauth = bool(s.get("needs_reauth"))
    return {"provider": "gdrive", "configured": configured, "authorized": authorized, "needs_reauth": needs_reauth,
            "ready": configured and authorized and not needs_reauth}


def tiny_jpeg() -> bytes:
    from PIL import Image  # noqa: PLC0415

    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (secrets.randbelow(256), 120, 200)).save(buf, "JPEG", quality=90)
    return buf.getvalue()


# --------------------------------------------------------------------------- service

class StagingService:
    def __init__(self, ctx: "AppContext", *, transport: httpx.BaseTransport | None = None):
        self.ctx = ctx
        self.http = httpx.Client(transport=transport, timeout=httpx.Timeout(60.0, connect=15.0),
                                 headers={"User-Agent": f"AgentPostGate/{__version__}"})
        self._stager: GoogleDriveStager | None = None
        self._stager_key: str | None = None
        self._lock = threading.Lock()

    def close(self) -> None:
        self.http.close()

    # ------------------------------------------------------------------ stager
    def _decrypt(self, value: str | None) -> str:
        return self.ctx.secrets.decrypt(value) if value else ""

    def stager(self) -> GoogleDriveStager | None:
        """The configured stager, or None when Google Drive is not set up (or needs a new authorization)."""
        with self.ctx.session() as db:
            s = load_settings(db)
            ready = stager_status(db)["ready"]
        if not ready:
            return None
        key = hashlib.sha256(json.dumps([s.get("client_id"), s.get("client_secret"), s.get("refresh_token"),
                                         s.get("url_template")]).encode()).hexdigest()
        with self._lock:
            if self._stager is None or self._stager_key != key:
                self._stager = GoogleDriveStager(
                    self.http, client_id=s["client_id"], client_secret=self._decrypt(s["client_secret"]),
                    refresh_token=self._decrypt(s["refresh_token"]), folder_id=s.get("folder_id"),
                    url_template=s.get("url_template") or DEFAULT_URL_TEMPLATE,
                    save_folder=self._save_folder, on_reauth=self._mark_reauth)
                self._stager_key = key
            return self._stager

    def require(self) -> GoogleDriveStager:
        stager = self.stager()
        if stager is None:
            with self.ctx.session() as db:
                status = stager_status(db)
            if status["needs_reauth"]:
                raise ReauthRequired("Google Drive staging needs a new authorization (Settings › Media staging).")
            raise StagingError("No media stager is configured: the official Instagram API needs public media URLs. "
                               "Set up Google Drive in Settings › Media staging.")
        return stager

    def _save_folder(self, folder_id: str) -> None:
        with self.ctx.session() as db:
            save_settings(db, {"folder_id": folder_id})

    def _mark_reauth(self, message: str) -> None:
        from .context import Notice  # noqa: PLC0415 - import cycle

        with self.ctx.session() as db:
            before = load_settings(db)
            save_settings(db, {"needs_reauth": True, "last_error": message})
            if not before.get("needs_reauth"):
                self.ctx.notifications.emit(db, "staging.reauth_required", Notice(
                    kind="staging", id="gdrive", subject="Google Drive media staging needs a new authorization",
                    route="settings/staging", error=message))
        with self._lock:
            self._stager, self._stager_key = None, None

    # ------------------------------------------------------------------ stage / unstage
    def stage(self, stager: MediaStager, data: Path | bytes, content_type: str, name: str, *,
              profile_id: int | None = None, post_id: str | None = None) -> StagedFile:
        row_id: list[int] = []

        def record(handle: dict) -> None:
            with self.ctx.session() as db:
                row = StagedMedia(provider=stager.provider, handle=dict(handle), profile_id=profile_id,
                                  post_id=post_id, created_at=utcnow())
                db.add(row)
                db.commit()
                row_id.append(row.id)

        staged = stager.stage(data, content_type, name, on_uploaded=record)
        if not row_id:  # a stager that did not call back: record now
            record(staged.handle)
        staged.row_id = row_id[0]
        with self.ctx.session() as db:
            row = db.get(StagedMedia, staged.row_id)
            if row is not None:
                row.handle, row.url = dict(staged.handle), staged.url
                db.commit()
        return staged

    def unstage(self, stager: MediaStager | None, staged: StagedFile) -> bool:
        """Remove a staged file. Failures are logged and left to the sweep (never raised)."""
        error = None
        try:
            (stager or self.require()).unstage(staged.handle)
        except Exception as exc:  # noqa: BLE001 - the sweep retries
            error = str(exc) or exc.__class__.__name__
            log.warning("Could not remove a staged file (the sweep will retry): %s", error)
        with self.ctx.session() as db:
            row = db.get(StagedMedia, staged.row_id) if staged.row_id else None
            if row is not None:
                if error is None:
                    db.delete(row)
                else:
                    row.attempts += 1
                    row.last_error = error[:1000]
                db.commit()
        return error is None

    def sweep(self, *, max_age_min: float | None = None) -> dict[str, int]:
        """Delete staged files older than ``max_age_min`` (default APG_STAGING_TTL_MIN; 0 = all)."""
        age = self.ctx.config.staging_ttl_min if max_age_min is None else max_age_min
        cutoff = utcnow() - timedelta(minutes=age)
        with self.ctx.session() as db:
            rows = list(db.scalars(select(StagedMedia).where(StagedMedia.created_at <= cutoff)
                                   .order_by(StagedMedia.id).limit(50)))
            items = [StagedFile(url=r.url, handle=dict(r.handle or {}), provider=r.provider, row_id=r.id)
                     for r in rows]
        if not items:
            return {"removed": 0, "failed": 0}
        stager = self.stager()
        if stager is None:
            log.warning("%d staged file(s) wait for removal, but Google Drive staging is not available.", len(items))
            return {"removed": 0, "failed": len(items)}
        removed = sum(1 for item in items if self.unstage(stager, item))
        if removed:
            log.info("Staging sweep removed %d leftover file(s).", removed)
        return {"removed": removed, "failed": len(items) - removed}

    def pending_count(self, db: Session) -> int:
        return len(db.scalars(select(StagedMedia.id)).all())

    # ------------------------------------------------------------------ settings and authorization
    def public_view(self, db: Session) -> dict[str, Any]:
        from .serializers import secret_hint  # noqa: PLC0415 - import cycle

        s = load_settings(db)
        pending = s.get("pending") or {}
        return stager_status(db) | {
            "client_id": s.get("client_id") or "",
            "client_secret": secret_hint(self.ctx.secrets, s.get("client_secret")),
            "url_template": s.get("url_template") or "",
            "url_template_default": DEFAULT_URL_TEMPLATE,
            "authorized_at": s.get("authorized_at"),
            "authorization_pending": bool(pending.get("state")),
            "last_error": s.get("last_error"),
            "last_test": s.get("last_test"),
            "folder_id": s.get("folder_id"),
            "staged_files": self.pending_count(db),
            "ttl_min": self.ctx.config.staging_ttl_min,
            "scope": SCOPE,
            "redirect_uri": REDIRECT_URI,
        }

    def update(self, db: Session, *, client_id: str | None, client_secret: str | None,
               url_template: str | None) -> None:
        s = load_settings(db)
        values: dict[str, Any] = {"provider": "gdrive"}
        if client_id is not None:
            client_id = client_id.strip()
            if client_id != (s.get("client_id") or ""):
                values |= {"client_id": client_id, "refresh_token": None, "folder_id": None, "needs_reauth": False,
                           "authorized_at": None, "pending": None}
        if client_secret is None:
            values |= {"client_secret": None, "refresh_token": None, "authorized_at": None}
        elif client_secret.strip():
            values["client_secret"] = self.ctx.secrets.encrypt(client_secret.strip())
        if url_template is not None:
            template = url_template.strip()
            if template and ("{id}" not in template or not template.startswith("https://")):
                from .errors import ApiError  # noqa: PLC0415

                raise ApiError(422, "The public URL template must start with https:// and contain {id}.",
                               code="invalid_field", field="url_template")
            values["url_template"] = template or None
        save_settings(db, values)

    def authorize_url(self, db: Session) -> str:
        s = load_settings(db)
        if not (s.get("client_id") and s.get("client_secret")):
            raise StagingError("Save the OAuth client id and secret first.")
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(16)
        save_settings(db, {"pending": {"verifier": self.ctx.secrets.encrypt(verifier), "state": state,
                                       "created_at": iso(utcnow())}})
        return consent_url(s["client_id"], challenge, state)

    def complete(self, db: Session, value: str) -> None:
        s = load_settings(db)
        pending = s.get("pending") or {}
        if not pending.get("verifier"):
            raise StagingError("Start with “Authorize”: there is no authorization in progress.")
        if parse_iso(pending["created_at"]) < utcnow() - PENDING_TTL:
            save_settings(db, {"pending": None})
            raise StagingError("The authorization started more than 30 minutes ago: start again.")
        code, state = parse_code(value)
        if state is not None and state != pending.get("state"):
            raise StagingError("The pasted address belongs to another authorization attempt: start again.")
        data = exchange_code(self.http, s["client_id"], self._decrypt(s["client_secret"]), code,
                             self._decrypt(pending["verifier"]))
        save_settings(db, {"refresh_token": self.ctx.secrets.encrypt(data["refresh_token"]), "pending": None,
                           "needs_reauth": False, "last_error": None, "authorized_at": iso(utcnow())})
        with self._lock:
            self._stager, self._stager_key = None, None

    def disconnect(self, db: Session) -> None:
        save_settings(db, {"refresh_token": None, "authorized_at": None, "pending": None, "needs_reauth": False,
                           "folder_id": None})
        with self._lock:
            self._stager, self._stager_key = None, None

    def test(self, db: Session) -> dict[str, Any]:
        """Stage a tiny JPEG, fetch its public URL like Meta would, compare, unstage."""
        data = tiny_jpeg()
        checks: dict[str, Any] = {}
        try:
            stager = self.require()
            staged = self.stage(stager, data, "image/jpeg", f"apg-test-{utcnow():%Y%m%d%H%M%S}.jpg")
        except StagingError as exc:
            result = {"ok": False, "message": str(exc), "checks": checks}
        else:
            try:
                try:
                    response = self.http.get(staged.url, follow_redirects=True, timeout=30.0)
                except httpx.HTTPError as exc:
                    result = {"ok": False, "message": f"The public URL could not be fetched ({type(exc).__name__}).",
                              "checks": checks}
                else:
                    checks = {"status": response.status_code,
                              "content_type": response.headers.get("content-type", ""),
                              "same_bytes": response.content == data}
                    ok = (checks["status"] == 200 and checks["content_type"].split(";")[0].strip() == "image/jpeg"
                          and checks["same_bytes"])
                    message = ("Staging works: the public URL returned the same JPEG." if ok else
                               f"The public URL answered HTTP {checks['status']} with "
                               f"{checks['content_type'] or 'no content type'}"
                               f"{'' if checks['same_bytes'] else ' and different bytes'}: check the URL template.")
                    result = {"ok": ok, "message": message, "checks": checks}
            finally:
                removed = self.unstage(stager, staged)
            result["unstaged"] = removed
        db.expire_all()
        save_settings(db, {"last_test": {"ok": result["ok"], "at": iso(utcnow()), "message": result["message"]}})
        return result
