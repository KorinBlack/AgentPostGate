"""Official API access tokens: verification from the dashboard and refresh by the worker.

- Instagram Login: long-lived Instagram user tokens last 60 days and are renewed with
  ``GET graph.instagram.com/refresh_access_token`` (no app secret). Meta does not report their expiry, so
  the gate assumes 60 days from when a token was saved or last refreshed.
- Facebook Login: user tokens are exchanged for long-lived ones with ``fb_exchange_token`` (needs the
  Meta app id and secret, stored encrypted on the profile); ``debug_token`` tells the real expiry
  (0 = never, e.g. Page tokens, which are then never refreshed).
- Unified Login (same flavour, the only setup of new Meta apps): Business Integration System User tokens
  never expire by default; they are not exchanged, ``debug_token`` (with app id and secret) tells whether the
  login configuration made them expire, and then the worker can only warn before the expiry.

The worker refreshes a token when it was last refreshed more than 30 days ago or expires within 10 days;
a failure is retried after 12 hours and reported with the ``profile.token_refresh_failed`` event.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import __version__
from ..errors import ApiError
from ..instagram.client import InstagramError, SessionInvalid
from ..models import Profile
from ..utils import iso, parse_iso, utcnow
from .base import backend_of, flavor_of
from .graph import GraphBackend
from .graph_client import (
    GraphClient,
    TokenInvalid,
    debug_facebook_token,
    exchange_facebook_token,
    refresh_instagram_token,
)

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger("agentpostgate")

REFRESH_AGE = timedelta(days=30)
REFRESH_BEFORE_EXPIRY = timedelta(days=10)
RETRY_AFTER = timedelta(hours=12)


def _http(ctx: "AppContext") -> httpx.Client:
    return httpx.Client(transport=ctx.meta_transport, timeout=httpx.Timeout(30.0, connect=15.0),
                        headers={"User-Agent": f"AgentPostGate/{__version__}"})


def _ts(value: str | None):
    try:
        return parse_iso(value) if value else None
    except ValueError:
        return None


def _app_credentials(ctx: "AppContext", profile: Profile) -> tuple[str, str] | None:
    if profile.graph_app_id and profile.graph_app_secret:
        return profile.graph_app_id, ctx.secrets.decrypt(profile.graph_app_secret)
    return None


def is_due(profile: Profile, now=None) -> bool:
    if backend_of(profile) != "graph" or not profile.graph_token:
        return False
    now = now or utcnow()
    state = profile.graph_state or {}
    if state.get("never_expires"):
        return False
    attempted = _ts(state.get("last_attempt_at"))
    if state.get("last_error") and attempted and now - attempted < RETRY_AFTER:
        return False
    expires = profile.graph_token_expires_at
    if state.get("token_kind") == "system_user":  # cannot be renewed: only the expiry warning is due
        return expires is not None and expires - now <= REFRESH_BEFORE_EXPIRY
    refreshed = _ts(state.get("refreshed_at"))
    if refreshed is None or now - refreshed >= REFRESH_AGE:
        return True
    return expires is not None and expires - now <= REFRESH_BEFORE_EXPIRY


# --------------------------------------------------------------------------- verify (dashboard)

def verify(ctx: "AppContext", db: Session, profile: Profile) -> dict[str, Any]:
    """Check the saved token: which account it works for (must be the expected one) and when it expires.

    Facebook flavour with app credentials: the token is first exchanged for a long-lived one."""
    if backend_of(profile) != "graph":
        raise ApiError(409, "This profile uses the Instagram app API, not the official API.", code="invalid_state")
    if not profile.graph_token:
        raise ApiError(409, "Save an access token first.", code="profile_not_ready")
    flavor = flavor_of(profile)
    token = ctx.secrets.decrypt(profile.graph_token)
    notes: list[str] = []
    now = utcnow()
    state = dict(profile.graph_state or {})
    expires_at, estimated, never = profile.graph_token_expires_at, bool(state.get("expires_estimated")), False
    exchanged = False
    with ctx.ig.lock(profile.id), _http(ctx) as http:
        try:
            client = GraphClient(token, flavor, version=ctx.config.graph_api_version, transport=ctx.meta_transport)
            try:
                ident = GraphBackend.identify(client, expected=profile.expected_username)
            finally:
                client.close()
            system_user = ident.get("token_kind") == "system_user"
            creds = _app_credentials(ctx, profile) if flavor == "facebook" else None
            if system_user:
                state["token_kind"] = "system_user"
                if creds is None:  # Meta's default for these tokens: never expire
                    expires_at, estimated, never = None, True, True
                    notes.append("Unified Login token: Meta makes these never expire unless the login configuration "
                                 "sets 60 days. Add the Meta app id and secret to let the gate read the real expiry.")
            else:
                state.pop("token_kind", None)
                if flavor == "facebook" and creds is None:
                    notes.append("Without the Meta app id and secret the gate cannot extend or refresh this token.")
            if creds is not None:
                if not system_user:  # system user tokens are not exchanged: fb_exchange_token is for user tokens
                    try:
                        data = exchange_facebook_token(http, token, creds[0], creds[1], ctx.config.graph_api_version)
                    except TokenInvalid:
                        raise
                    except InstagramError as exc:
                        notes.append(f"The token could not be exchanged for a long-lived one: {exc}")
                    else:
                        token, exchanged = data["access_token"], True
                        if data.get("expires_in"):
                            expires_at, estimated = now + timedelta(seconds=int(data["expires_in"])), False
                try:
                    info = debug_facebook_token(http, token, creds[0], creds[1], ctx.config.graph_api_version)
                except TokenInvalid:
                    raise
                except InstagramError as exc:
                    notes.append(f"The token's expiry could not be read: {exc}")
                else:
                    if info.get("is_valid") is False:
                        raise TokenInvalid("Meta reports the token as invalid.")
                    if "expires_at" in info:
                        if int(info["expires_at"] or 0) == 0:
                            expires_at, estimated, never = None, False, True
                        else:
                            expires_at = parse_iso(iso_from_epoch(int(info["expires_at"])))
                            estimated = False
                            if system_user:
                                notes.append("This Unified Login token expires and the gate cannot renew it: generate "
                                             "a new one in the Meta App Dashboard before then (the gate warns 10 days "
                                             "ahead).")
            if flavor == "instagram":
                notes.append("Meta does not report the expiry of Instagram Login tokens: the gate assumes 60 days "
                             "from when the token was saved or refreshed, and refreshes it after 30.")
        except (TokenInvalid, SessionInvalid) as exc:
            profile.account = {"username": None, "pk": None, "checked_at": iso(now), "error": str(exc)}
            profile.graph_state = state | {"invalid": str(exc)[:500]}
            db.commit()
            return {"ok": False, "message": str(exc), "notes": notes}
        except InstagramError as exc:
            profile.account = {"username": None, "pk": None, "checked_at": iso(now), "error": str(exc)}
            db.commit()
            return {"ok": False, "message": str(exc), "notes": notes}
        expected = (profile.expected_username or "").strip().lstrip("@").lower()
        username = ident.get("username") or ""
        account = {"username": username or None, "pk": ident["user_id"], "checked_at": iso(now), "error": None}
        if expected and username.lower() != expected:
            account["error"] = f"token belongs to @{username}, expected @{expected}"
            profile.account = account
            db.commit()
            return {"ok": False, "code": "wrong_account", "notes": notes,
                    "message": f"The token belongs to @{username}, but this profile expects @{expected}. "
                               "It was not accepted: store the token of the right account."}
        if not expected:
            notes.append("Set the expected username: the gate then refuses tokens of other accounts.")
        if exchanged:
            profile.graph_token = ctx.secrets.encrypt(token)
            state["refreshed_at"] = iso(now)
        state = {k: v for k, v in state.items() if k not in ("invalid", "last_error")}
        state |= {"expires_estimated": estimated, "never_expires": never, "verified_at": iso(now)}
        profile.graph_state = state
        profile.graph_token_expires_at = expires_at
        profile.graph_user_id = ident["user_id"]
        profile.account = account
        db.commit()
    ctx.ig.invalidate(profile.id)
    kind = f" ({ident['account_type'].lower()} account)" if ident.get("account_type") else ""
    return {"ok": True, "message": f"The token works for @{username}{kind}.", "account": account, "notes": notes}


def iso_from_epoch(seconds: int) -> str:
    from datetime import UTC, datetime  # noqa: PLC0415

    return datetime.fromtimestamp(seconds, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- refresh (worker)

def refresh(ctx: "AppContext", profile_id: int) -> dict[str, Any]:
    """Refresh one profile's token now. Failures are recorded and notified, never raised."""
    from ..context import Notice  # noqa: PLC0415 - import cycle

    now = utcnow()
    with ctx.ig.lock(profile_id), ctx.session() as db:
        profile = db.get(Profile, profile_id)
        if profile is None or backend_of(profile) != "graph" or not profile.graph_token:
            return {"ok": False, "message": "No official API token to refresh."}
        state = dict(profile.graph_state or {})
        try:
            token = ctx.secrets.decrypt(profile.graph_token)
            with _http(ctx) as http:
                if flavor_of(profile) == "instagram":
                    data = refresh_instagram_token(http, token)
                elif state.get("token_kind") == "system_user":
                    expires = profile.graph_token_expires_at
                    raise InstagramError("Unified Login tokens cannot be renewed by the gate" + (
                        f": this one expires on {expires:%Y-%m-%d}" if expires else "") +
                        ". Generate a new token in the Meta App Dashboard and paste it in the profile.")
                else:
                    creds = _app_credentials(ctx, profile)
                    if creds is None:
                        raise InstagramError("The Facebook Login flavour needs the Meta app id and secret to refresh "
                                             "the token: add them to the profile.")
                    data = exchange_facebook_token(http, token, creds[0], creds[1], ctx.config.graph_api_version)
        except (InstagramError, ValueError) as exc:
            message = str(exc) or exc.__class__.__name__
            state |= {"last_attempt_at": iso(now), "last_error": message[:500]}
            if isinstance(exc, TokenInvalid):
                state["invalid"] = message[:500]
            profile.graph_state = state
            db.commit()
            log.warning("Token refresh of profile %s failed: %s", profile.name, message)
            ctx.notifications.emit(db, "profile.token_refresh_failed", Notice(
                kind="profile", id=str(profile.id), subject=f"Official API token of {profile.name} not refreshed",
                route=f"profiles/{profile.id}", error=message, profile_id=profile.id, profile_name=profile.name))
            return {"ok": False, "message": message}
        expires_in = data.get("expires_in")
        profile.graph_token = ctx.secrets.encrypt(data["access_token"])
        profile.graph_token_expires_at = now + timedelta(seconds=int(expires_in or 60 * 86400))
        profile.graph_state = {k: v for k, v in state.items() if k not in ("last_error", "invalid")} | {
            "refreshed_at": iso(now), "last_attempt_at": iso(now), "expires_estimated": not expires_in}
        db.commit()
        name = profile.name
    ctx.ig.invalidate(profile_id)
    log.info("Refreshed the official API token of profile %s.", name)
    return {"ok": True, "message": "Token refreshed."}


def refresh_due(ctx: "AppContext") -> int:
    """Refresh every token that is due. Returns how many refreshes were attempted."""
    now = utcnow()
    with ctx.session() as db:
        due = [p.id for p in db.scalars(select(Profile).where(Profile.backend == "graph",
                                                              Profile.graph_token.is_not(None)))
               if is_due(p, now)]
    for pid in due:
        refresh(ctx, pid)
    return len(due)
