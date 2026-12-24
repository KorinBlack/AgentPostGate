"""Transport to the Android app API (i.instagram.com) with one consistent identity per account.

- the web ``sessionid`` cookie becomes the app's ``Authorization: Bearer IGT:2:...`` header;
- ``ig-set-*`` response headers (refreshed token, mid, rur, www-claim) are sent back and persisted through
  the ``save_state`` callback, so the phone does not look freshly installed after every restart;
- calls are paced like a person (short, variable gaps); a single call never waits more than MAX_WAIT;
- writes are never retried automatically (a double comment or post is worse than an error).
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import time
from typing import Any, Callable
from urllib.parse import quote, urlencode

import httpx

from .device import API_HOST, DEVICE_HEADERS, ECHOED_HEADERS, DeviceProfile, base_headers, identity, parse_session

MAX_WAIT = 20.0
READ_THINK = 2.5
READ_MIN_GAP = 1.2


class InstagramError(Exception):
    """Instagram refused the request."""


class SessionInvalid(InstagramError):
    """The session expired, was logged out or waits for a security check."""


class RetryLater(InstagramError):
    """Rate limited or temporarily blocked: try again later (never insist inside a call)."""


def _logged_out_message(data: dict, status: int) -> str:
    reason = data.get("logout_reason")
    if reason in (None, "", 1, 2):
        return f"Instagram asks to sign in again (HTTP {status}): a new sessionid is needed."
    return (f"Instagram ended the session (logout_reason {reason}): it found it suspicious. Sign in from the "
            "app, complete any security check, then store a new sessionid. Do not retry automatically.")


class Client:
    """One HTTP session per account for the life of the process. Not thread-safe: serialize calls."""

    def __init__(self, raw_session: str, device: DeviceProfile | None = None, *,
                 state: dict | None = None, save_state: Callable[[dict], None] | None = None,
                 transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, rng: random.Random | None = None):
        self.device = device or DeviceProfile()
        self.raw_session = raw_session
        self.user_id = parse_session(raw_session)["ds_user_id"]
        self.ids = identity(self.user_id, self.device.seed)
        self._save = save_state
        self._sleep, self._clock = sleep, clock
        self.rng = rng or random.Random()
        self._last_call = -1e9
        self._headers_state: dict[str, str] = {}
        self.http = httpx.Client(timeout=httpx.Timeout(90.0, connect=15.0), transport=transport,
                                 headers=base_headers(raw_session, self.device), follow_redirects=False)
        self._load_state(state or {})
        self.requests_made = 0

    # ------------------------------------------------------------------ device state

    def session_hash(self) -> str:
        return hashlib.sha256(parse_session(self.raw_session)["sessionid"].encode()).hexdigest()[:16]

    def _load_state(self, saved: dict) -> None:
        same_login = saved.get("session_hash") == self.session_hash()
        for name, value in (saved.get("headers") or {}).items():
            # a new login keeps the device (mid) but not what belonged to the old session
            if value and (same_login or name in DEVICE_HEADERS):
                self._headers_state[name] = value
                self.http.headers[name] = value

    def state(self) -> dict:
        return {"session_hash": self.session_hash(), "headers": dict(self._headers_state)}

    def _absorb(self, response: httpx.Response) -> None:
        changed = False
        for name, value in response.headers.items():
            name = name.lower()
            key = None
            if name.startswith("ig-set-") and name[7:] in ECHOED_HEADERS:
                key = name[7:]
            elif name == "x-ig-set-www-claim":
                key = "x-ig-www-claim"
            if key and value and self._headers_state.get(key) != value:
                self._headers_state[key] = value
                self.http.headers[key] = value
                changed = True
        if changed and self._save:
            self._save(self.state())

    def close(self) -> None:
        self.http.close()

    # ------------------------------------------------------------------ pacing

    def wait(self, seconds: float) -> None:
        if seconds > 0:
            self._sleep(seconds)

    def _pace(self) -> None:
        gap = max(READ_MIN_GAP, self.rng.lognormvariate(math.log(READ_THINK), 0.5))
        self.wait(min(MAX_WAIT, gap - (self._clock() - self._last_call)))
        self._last_call = self._clock()

    # ------------------------------------------------------------------ requests

    def defaults(self) -> dict[str, str]:
        """Fields the app adds to action bodies."""
        return {"_uid": self.user_id, "_uuid": self.ids["device_id"], "device_id": self.ids["android_id"]}

    @staticmethod
    def signed_body(data: dict) -> str:
        """Body as the app signs it today: ``signed_body=SIGNATURE.<json>``."""
        return "signed_body=SIGNATURE." + quote(json.dumps(data, separators=(",", ":"), ensure_ascii=False),
                                                safe="")

    def _send(self, method: str, url: str, **kw: Any) -> httpx.Response:
        self._pace()
        self.requests_made += 1
        try:
            response = self.http.request(method, url, **kw)
        except httpx.HTTPError as e:
            raise RetryLater(f"network error ({type(e).__name__}): try again later") from e
        self._absorb(response)
        return response

    @staticmethod
    def _decode(response: httpx.Response) -> dict:
        try:
            data = response.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _check(self, response: httpx.Response, what: str) -> dict:
        status, data = response.status_code, self._decode(response)
        message = str(data.get("message") or "")
        if status == 200 and data.get("status", "ok") == "ok":
            return data
        if message == "login_required" or status == 401:
            raise SessionInvalid(_logged_out_message(data, status))
        if "challenge" in message or "checkpoint" in message or data.get("challenge"):
            raise SessionInvalid("Instagram wants a security check: open the app with this account, complete it, "
                                 "then try again.")
        if data.get("spam") or "feedback_required" in message or data.get("feedback_title"):
            title = data.get("feedback_title") or "action blocked"
            raise RetryLater(f"Instagram blocked the action ({title}): stop for a few hours.")
        if status == 429 or "wait a few minutes" in message.lower():
            raise RetryLater("Too many requests: wait a few minutes.")
        if status == 404:
            raise InstagramError(f"{what}: not found (404)")
        detail = message or response.text[:200]
        raise InstagramError(f"{what}: HTTP {status} {detail}".strip())

    def get(self, path: str, params: dict | None = None) -> dict:
        """GET with one short retry on 5xx."""
        for attempt in (0, 1):
            response = self._send("GET", API_HOST + path, params=params)
            if response.status_code >= 500 and attempt == 0:
                self.wait(min(MAX_WAIT, 8 * self.rng.uniform(0.8, 1.2)))
                continue
            return self._check(response, path)
        raise AssertionError("unreachable")

    def post(self, path: str, data: dict, *, signed: bool = True, params: dict | None = None,
             extra: str = "") -> dict:
        """POST an action. Never retried."""
        body = self.signed_body(data) if signed else urlencode(data)
        if extra:
            body += "&" + extra
        response = self._send("POST", API_HOST + path, params=params, content=body.encode(),
                              headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
        return self._check(response, path)

    def post_raw(self, path: str, content: bytes, headers: dict[str, str], what: str) -> dict:
        response = self._send("POST", API_HOST + path, content=content, headers=headers)
        return self._check(response, what)

    def post_status(self, path: str, data: dict) -> tuple[int, dict]:
        """Signed POST that reports 202 (transcoding not finished) instead of raising."""
        response = self._send("POST", API_HOST + path, content=self.signed_body(data).encode(),
                              headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
        decoded = self._decode(response)
        if response.status_code == 202:
            return 202, decoded
        if response.status_code == 200 and decoded.get("status", "ok") == "ok":
            return 200, decoded
        message = str(decoded.get("message") or "").lower()
        if "transcode" in message or "not finished" in message:
            return 202, decoded
        return response.status_code, self._check(response, path)
