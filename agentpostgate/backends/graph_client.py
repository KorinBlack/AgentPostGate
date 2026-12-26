"""HTTP client for the official Instagram Platform API (Graph API), both login flavours.

- ``instagram``: Instagram API with Instagram Login, ``https://graph.instagram.com/<version>``,
  Instagram user access token (long-lived: 60 days, refreshed with ``refresh_access_token``).
- ``facebook``: Instagram API with Facebook Login for Business, ``https://graph.facebook.com/<version>``,
  Facebook user (or Page) access token; resumable video uploads go to ``rupload.facebook.com``.

Errors follow Meta's JSON ``{"error": {"message", "type", "code", "error_subcode", "fbtrace_id"}}``:
code 190 means the token is invalid (:class:`TokenInvalid`, a :class:`SessionInvalid`); codes 4, 17, 32,
613 and HTTP 429 are rate limits (:class:`RetryLater`); anything else is an :class:`InstagramError` with
Meta's message. Writes are never retried.
"""

from __future__ import annotations

from typing import Any

import httpx

from .. import __version__
from ..instagram.client import InstagramError, RetryLater, SessionInvalid

GRAPH_HOSTS = {"instagram": "https://graph.instagram.com", "facebook": "https://graph.facebook.com"}
RUPLOAD_HOST = "https://rupload.facebook.com"
RATE_LIMIT_CODES = {4, 17, 32, 613}


class TokenInvalid(SessionInvalid):
    """Meta refused the access token (error code 190): an operator must store a new one."""


def raise_for_graph(response: httpx.Response, what: str) -> dict[str, Any]:
    """The decoded JSON of a successful response, or the matching exception."""
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {"data": data}
    if response.status_code < 400 and "error" not in data:
        return data
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    code = err.get("code")
    message = str(err.get("message") or (response.text or "").strip()[:200] or f"HTTP {response.status_code}")
    detail = f"{what}: {message}"
    extra = [f"code {code}" if code is not None else None,
             f"subcode {err['error_subcode']}" if err.get("error_subcode") else None,
             f"fbtrace_id {err['fbtrace_id']}" if err.get("fbtrace_id") else None]
    extra = [e for e in extra if e]
    if extra:
        detail += f" ({', '.join(extra)})"
    if code == 190:
        raise TokenInvalid(f"Meta refused the access token: {message}. Store a new token for this profile.")
    if code in RATE_LIMIT_CODES or response.status_code == 429:
        raise RetryLater(f"Meta rate limit reached, try again later. {detail}")
    raise InstagramError(detail)


class GraphClient:
    """One HTTP session per profile and token. Not thread-safe: the pool serializes calls per account."""

    def __init__(self, token: str, flavor: str, *, version: str = "v27.0",
                 transport: httpx.BaseTransport | None = None):
        if flavor not in GRAPH_HOSTS:
            raise ValueError(f"unknown Graph flavour {flavor!r}")
        self.token = token
        self.flavor = flavor
        self.version = version
        self.base = f"{GRAPH_HOSTS[flavor]}/{version}"
        self.http = httpx.Client(timeout=httpx.Timeout(60.0, connect=15.0), transport=transport,
                                 headers={"User-Agent": f"AgentPostGate/{__version__}"}, follow_redirects=False)
        self.requests_made = 0

    def close(self) -> None:
        self.http.close()

    def _send(self, method: str, url: str, what: str, **kw: Any) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.token}"} | dict(kw.pop("headers", None) or {})
        self.requests_made += 1
        try:
            response = self.http.request(method, url, headers=headers, **kw)
        except httpx.HTTPError as exc:
            raise RetryLater(f"{what}: network error ({type(exc).__name__}), try again later") from exc
        return raise_for_graph(response, what)

    def get(self, path: str, params: dict[str, Any] | None = None, what: str | None = None) -> dict[str, Any]:
        return self._send("GET", self.base + path, what or f"GET {path}", params=params)

    def post(self, path: str, body: dict[str, Any] | None = None, what: str | None = None) -> dict[str, Any]:
        return self._send("POST", self.base + path, what or f"POST {path}", json=body or {})

    def delete(self, path: str, what: str | None = None) -> dict[str, Any]:
        return self._send("DELETE", self.base + path, what or f"DELETE {path}")

    def rupload(self, container_id: str, data: bytes) -> dict[str, Any]:
        """Facebook flavour: upload a video to a resumable container (raw bytes, single request)."""
        url = f"{RUPLOAD_HOST}/ig-api-upload/{self.version}/{container_id}"
        headers = {"Authorization": f"OAuth {self.token}", "offset": "0", "file_size": str(len(data)),
                   "Content-Type": "application/octet-stream"}
        self.requests_made += 1
        try:
            response = self.http.post(url, content=data, headers=headers, timeout=httpx.Timeout(600.0, connect=15.0))
        except httpx.HTTPError as exc:
            raise InstagramError(f"Video upload to Meta interrupted ({type(exc).__name__}): nothing was published."
                                 ) from exc
        result = raise_for_graph(response, "video upload")
        if result.get("success") is False or result.get("debug_info"):
            info = result.get("debug_info") or {}
            raise InstagramError(f"Meta refused the video upload: {info.get('message') or result}")
        return result


# --------------------------------------------------------------------------- tokens

def refresh_instagram_token(http: httpx.Client, token: str) -> dict[str, Any]:
    """Instagram Login: a long-lived token (at least 24 h old) is renewed for 60 days. No app secret needed."""
    try:
        response = http.get(f"{GRAPH_HOSTS['instagram']}/refresh_access_token",
                            params={"grant_type": "ig_refresh_token", "access_token": token})
    except httpx.HTTPError as exc:
        raise RetryLater(f"token refresh: network error ({type(exc).__name__})") from exc
    data = raise_for_graph(response, "token refresh")
    if not data.get("access_token"):
        raise InstagramError("token refresh: Meta returned no token")
    return data


def exchange_facebook_token(http: httpx.Client, token: str, app_id: str, app_secret: str,
                            version: str) -> dict[str, Any]:
    """Facebook Login: exchange a user token for a long-lived one (``fb_exchange_token``)."""
    try:
        response = http.get(f"{GRAPH_HOSTS['facebook']}/{version}/oauth/access_token",
                            params={"grant_type": "fb_exchange_token", "client_id": app_id,
                                    "client_secret": app_secret, "fb_exchange_token": token})
    except httpx.HTTPError as exc:
        raise RetryLater(f"token exchange: network error ({type(exc).__name__})") from exc
    data = raise_for_graph(response, "token exchange")
    if not data.get("access_token"):
        raise InstagramError("token exchange: Meta returned no token")
    return data


def debug_facebook_token(http: httpx.Client, token: str, app_id: str, app_secret: str,
                         version: str) -> dict[str, Any]:
    """Facebook Login: ``expires_at`` (0 = never) and validity of a token, checked with the app's credentials."""
    try:
        response = http.get(f"{GRAPH_HOSTS['facebook']}/{version}/debug_token",
                            params={"input_token": token, "access_token": f"{app_id}|{app_secret}"})
    except httpx.HTTPError as exc:
        raise RetryLater(f"token check: network error ({type(exc).__name__})") from exc
    return raise_for_graph(response, "token check").get("data") or {}
