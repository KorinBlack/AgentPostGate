"""Process-level configuration, read from environment variables (prefix ``APG_``).

Everything an operator may want to change at runtime (dashboard URL, limits,
notification channels, profiles...) lives in the database and is editable from
the web UI. Environment variables only cover what is needed to boot.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _env_bool(name: str, default: bool | None) -> bool | None:
    value = _env(name)
    if value is None:
        return default
    lowered = value.lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    if lowered == "auto":
        return None
    raise ValueError(f"Invalid boolean value for {name}: {value!r}")


def _env_int(name: str, default: int) -> int:
    value = _env(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as exc:  # pragma: no cover - configuration error
        raise ValueError(f"Invalid integer value for {name}: {value!r}") from exc


def _env_choice(name: str, choices: tuple[str, ...], default: str) -> str:
    value = (_env(name) or default).lower()
    if value not in choices:  # pragma: no cover - configuration error
        raise ValueError(f"Invalid value for {name}: {value!r} (expected one of {', '.join(choices)})")
    return value


def _env_version(name: str, default: str) -> str:
    value = _env(name, default)
    if not re.fullmatch(r"v\d+\.\d+", value or ""):  # pragma: no cover - configuration error
        raise ValueError(f"Invalid value for {name}: {value!r} (expected e.g. v27.0)")
    return value


@dataclass(frozen=True)
class Config:
    data_dir: Path = field(default_factory=lambda: Path("data").resolve())
    host: str = "0.0.0.0"
    port: int = 8080
    # Used to derive the key that encrypts Instagram sessions / webhook secrets at rest.
    # When unset, a random key is generated once and stored in <data_dir>/secret.key.
    secret_key: str | None = None
    # Bootstrap operator, created only when the database has no operator yet.
    admin_username: str = "admin"
    admin_password: str | None = None
    # Fallback for the dashboard URL used in notifications (the UI setting wins).
    public_url: str | None = None
    # None = automatic (Secure flag set when the request arrived over HTTPS).
    cookie_secure: bool | None = None
    session_ttl_hours: int = 12
    # Hard cap on the size of any HTTP request body (a reel upload included).
    max_body_mb: int = 300
    # Background worker that publishes scheduled posts and executes approved actions.
    worker_enabled: bool = True
    worker_interval: float = 10.0
    # How long POST /api/v1/actions waits for a direct action to be executed before answering.
    direct_wait: float = 25.0
    # Passed to uvicorn: which proxies are trusted for X-Forwarded-* headers.
    forwarded_allow_ips: str | None = None
    log_level: str = "info"
    # Instagram backend of new profiles: "app" (private app API) or "graph" (official Instagram Platform API).
    ig_backend: str = "app"
    # Graph API version used for graph.instagram.com, graph.facebook.com and rupload.facebook.com.
    graph_api_version: str = "v27.0"
    # Polling of Graph media containers until they are FINISHED (seconds).
    graph_poll_interval: float = 15.0
    graph_poll_timeout: float = 600.0
    # Staged media (public copies for the official API) older than this are deleted by the sweep (minutes).
    staging_ttl_min: int = 30

    @property
    def database_path(self) -> Path:
        return self.data_dir / "agentpostgate.db"

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.database_path.as_posix()}"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def secret_key_file(self) -> Path:
        return self.data_dir / "secret.key"

    def with_overrides(self, **overrides) -> "Config":
        return replace(self, **overrides)

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            data_dir=Path(_env("APG_DATA_DIR", "data")).expanduser().resolve(),
            host=_env("APG_HOST", "0.0.0.0"),
            port=_env_int("APG_PORT", 8080),
            secret_key=_env("APG_SECRET_KEY"),
            admin_username=_env("APG_ADMIN_USERNAME", "admin"),
            admin_password=_env("APG_ADMIN_PASSWORD"),
            public_url=_env("APG_PUBLIC_URL"),
            cookie_secure=_env_bool("APG_COOKIE_SECURE", None),
            session_ttl_hours=_env_int("APG_SESSION_TTL_HOURS", 12),
            max_body_mb=_env_int("APG_MAX_BODY_MB", 300),
            worker_enabled=_env_bool("APG_WORKER", True) is not False,
            worker_interval=float(_env("APG_WORKER_INTERVAL", "10")),
            direct_wait=float(_env("APG_DIRECT_WAIT", "25")),
            forwarded_allow_ips=_env("APG_FORWARDED_ALLOW_IPS"),
            log_level=_env("APG_LOG_LEVEL", "info").lower(),
            ig_backend=_env_choice("APG_IG_BACKEND", ("app", "graph"), "app"),
            graph_api_version=_env_version("APG_GRAPH_API_VERSION", "v27.0"),
            graph_poll_interval=max(1.0, float(_env("APG_GRAPH_POLL_INTERVAL", "15"))),
            graph_poll_timeout=min(600.0, max(10.0, float(_env("APG_GRAPH_POLL_TIMEOUT", "600")))),
            staging_ttl_min=max(1, _env_int("APG_STAGING_TTL_MIN", 30)),
        )
