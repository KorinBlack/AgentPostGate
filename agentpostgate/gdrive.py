"""Google Drive as a media stager: OAuth for an installed app (PKCE) and the few Drive v3 calls needed.

Scope ``drive.file`` only: the gate sees and manages only the files it created. A staged file is uploaded
into the folder ``agentpostgate-staging``, shared as "anyone with the link can view" for the time of the
publication, then its permission and the file itself are deleted.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from .instagram.client import InstagramError

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_API = "https://www.googleapis.com/drive/v3"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.file"
REDIRECT_URI = "http://localhost:1"
FOLDER_NAME = "agentpostgate-staging"
FOLDER_MIME = "application/vnd.google-apps.folder"
DEFAULT_URL_TEMPLATE = "https://drive.usercontent.google.com/download?id={id}&export=download&confirm=t"
MULTIPART_LIMIT = 5 * 1024 * 1024  # Drive: multipart uploads are for files up to 5 MB, larger ones resumable


class StagingError(InstagramError):
    """Media staging failed (the publication fails with this message)."""


class ReauthRequired(StagingError):
    """Google refused the refresh token (invalid_grant): an operator must authorize the gate again."""


# --------------------------------------------------------------------------- OAuth (installed app + PKCE)

def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def consent_url(client_id: str, challenge: str, state: str) -> str:
    return AUTH_URL + "?" + urlencode({
        "client_id": client_id, "redirect_uri": REDIRECT_URI, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "code_challenge": challenge,
        "code_challenge_method": "S256", "state": state,
    })


def parse_code(value: str) -> tuple[str, str | None]:
    """The authorization code (and state) from the pasted redirect URL, or the bare code."""
    value = (value or "").strip()
    query = None
    if value.startswith("?"):
        query = parse_qs(value[1:])
    elif "://" in value or value.startswith(("localhost", "127.0.0.1")):
        query = parse_qs(urlparse(value if "://" in value else "http://" + value).query)
    if query is not None:
        if query.get("error"):
            raise StagingError(f"Google refused the authorization: {query['error'][0]}.")
        code = (query.get("code") or [""])[0]
        if not code:
            raise StagingError("The pasted address has no 'code' parameter.")
        return code, (query.get("state") or [None])[0]
    if not value:
        raise StagingError("Paste the address Google redirected to (or just its code).")
    return value, None


def _oauth_error(response: httpx.Response) -> tuple[str, str]:
    try:
        data = response.json()
    except ValueError:
        data = {}
    return str(data.get("error") or f"HTTP {response.status_code}"), str(data.get("error_description") or "")


def exchange_code(http: httpx.Client, client_id: str, client_secret: str, code: str, verifier: str) -> dict:
    response = http.post(TOKEN_URL, data={
        "code": code, "client_id": client_id, "client_secret": client_secret, "redirect_uri": REDIRECT_URI,
        "grant_type": "authorization_code", "code_verifier": verifier,
    })
    if response.status_code != 200:
        error, desc = _oauth_error(response)
        raise StagingError(f"Google did not accept the code ({error}{': ' + desc if desc else ''}).")
    data = response.json()
    if not data.get("refresh_token"):
        raise StagingError("Google returned no refresh token: authorize again (the consent screen must be shown).")
    return data


# --------------------------------------------------------------------------- Drive

class GoogleDriveStager:
    """Stages files on Google Drive. Access tokens are cached in memory; the refresh token comes from settings."""

    provider = "gdrive"

    def __init__(self, http: httpx.Client, *, client_id: str, client_secret: str, refresh_token: str,
                 folder_id: str | None = None, url_template: str = DEFAULT_URL_TEMPLATE,
                 save_folder: Callable[[str], None] | None = None,
                 on_reauth: Callable[[str], None] | None = None):
        self.http = http
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.folder_id = folder_id
        self.url_template = url_template or DEFAULT_URL_TEMPLATE
        self._save_folder = save_folder
        self._on_reauth = on_reauth
        self._token: tuple[str, float] | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ auth
    def access_token(self, *, force: bool = False) -> str:
        with self._lock:
            if not force and self._token and self._token[1] > time.monotonic():
                return self._token[0]
            try:
                response = self.http.post(TOKEN_URL, data={
                    "grant_type": "refresh_token", "refresh_token": self.refresh_token,
                    "client_id": self.client_id, "client_secret": self.client_secret})
            except httpx.HTTPError as exc:
                raise StagingError(f"Google could not be reached ({type(exc).__name__}).") from exc
            if response.status_code != 200:
                error, desc = _oauth_error(response)
                if error == "invalid_grant":
                    message = ("Google refused the stored authorization (invalid_grant): authorize the gate again in "
                               "Settings › Media staging.")
                    if self._on_reauth:
                        self._on_reauth(message)
                    raise ReauthRequired(message)
                raise StagingError(f"Google token refresh failed ({error}{': ' + desc if desc else ''}).")
            data = response.json()
            self._token = (data["access_token"], time.monotonic() + max(60, int(data.get("expires_in") or 3600)) - 60)
            return self._token[0]

    def _request(self, method: str, url: str, *, ok=(200,), **kw) -> httpx.Response:
        for attempt in (0, 1):
            headers = dict(kw.pop("headers", None) or {})
            headers["Authorization"] = f"Bearer {self.access_token(force=attempt == 1)}"
            try:
                response = self.http.request(method, url, headers=headers, **kw)
            except httpx.HTTPError as exc:
                raise StagingError(f"Google Drive could not be reached ({type(exc).__name__}).") from exc
            if response.status_code == 401 and attempt == 0:
                kw["headers"] = {k: v for k, v in headers.items() if k != "Authorization"}
                continue
            return response
        return response

    @staticmethod
    def _fail(response: httpx.Response, what: str) -> StagingError:
        try:
            message = (response.json().get("error") or {}).get("message")
        except (ValueError, AttributeError):
            message = None
        return StagingError(f"Google Drive: {what} failed (HTTP {response.status_code}"
                            f"{': ' + message if message else ''}).")

    # ------------------------------------------------------------------ folder
    def ensure_folder(self) -> str:
        if self.folder_id:
            return self.folder_id
        response = self._request("POST", f"{DRIVE_API}/files", params={"fields": "id"},
                                 json={"name": FOLDER_NAME, "mimeType": FOLDER_MIME})
        if response.status_code != 200:
            raise self._fail(response, "creating the staging folder")
        self.folder_id = response.json()["id"]
        if self._save_folder:
            self._save_folder(self.folder_id)
        return self.folder_id

    # ------------------------------------------------------------------ upload
    def _upload(self, data: bytes, content_type: str, name: str, folder: str) -> httpx.Response:
        metadata = {"name": name, "parents": [folder]}
        if len(data) <= MULTIPART_LIMIT:
            boundary = "apg" + secrets.token_hex(12)
            body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(metadata)}\r\n"
                    f"--{boundary}\r\nContent-Type: {content_type}\r\n\r\n").encode() + data + \
                f"\r\n--{boundary}--\r\n".encode()
            return self._request("POST", UPLOAD_API, params={"uploadType": "multipart", "fields": "id"}, content=body,
                                 headers={"Content-Type": f"multipart/related; boundary={boundary}"})
        start = self._request("POST", UPLOAD_API, params={"uploadType": "resumable", "fields": "id"}, json=metadata,
                              headers={"X-Upload-Content-Type": content_type, "X-Upload-Content-Length": str(len(data))})
        if start.status_code != 200:
            return start
        session = start.headers.get("location", "")
        if not session.startswith("https://www.googleapis.com/"):
            raise StagingError("Google Drive returned an unexpected upload address.")
        return self._request("PUT", session, content=data, headers={"Content-Type": content_type},
                             timeout=httpx.Timeout(300.0, connect=15.0))

    def upload(self, data: bytes, content_type: str, name: str) -> str:
        """Upload into the staging folder and return the file id (no sharing yet)."""
        folder = self.ensure_folder()
        response = self._upload(data, content_type, name, folder)
        if response.status_code == 404 and self.folder_id:  # the folder was deleted: make a new one, once
            self.folder_id = None
            response = self._upload(data, content_type, name, self.ensure_folder())
        if response.status_code != 200:
            raise self._fail(response, "upload")
        return response.json()["id"]

    def share(self, file_id: str) -> str:
        response = self._request("POST", f"{DRIVE_API}/files/{file_id}/permissions", params={"fields": "id"},
                                 json={"role": "reader", "type": "anyone"})
        if response.status_code != 200:
            raise self._fail(response, "sharing")
        return response.json().get("id") or "anyoneWithLink"

    def public_url(self, file_id: str) -> str:
        return self.url_template.replace("{id}", file_id)

    # ------------------------------------------------------------------ MediaStager
    def stage(self, data: Path | bytes, content_type: str, name: str, *, on_uploaded=None):
        from .staging import StagedFile  # noqa: PLC0415 - import cycle

        raw = data.read_bytes() if isinstance(data, Path) else data
        file_id = self.upload(raw, content_type, name)
        handle = {"file_id": file_id}
        if on_uploaded:  # persist the handle before sharing: a crash after this point is swept
            on_uploaded(handle)
        try:
            handle["permission_id"] = self.share(file_id)
        except StagingError:
            self.unstage(handle)
            raise
        return StagedFile(url=self.public_url(file_id), handle=handle, provider=self.provider)

    def unstage(self, handle: dict) -> None:
        file_id = handle.get("file_id")
        if not file_id:
            return
        if handle.get("permission_id"):
            response = self._request("DELETE", f"{DRIVE_API}/files/{file_id}/permissions/{handle['permission_id']}")
            if response.status_code not in (200, 204, 404):
                raise self._fail(response, "removing the public link")
        response = self._request("DELETE", f"{DRIVE_API}/files/{file_id}")
        if response.status_code not in (200, 204, 404):
            raise self._fail(response, "deleting the staged file")
