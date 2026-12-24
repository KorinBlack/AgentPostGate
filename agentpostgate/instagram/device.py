"""The phone: app and device identity sent with every request, as the official Android app does.

Every account is always the same phone: its device ids are derived from the account id, so they stay the
same across restarts, and what Instagram tells the device to remember (mid, www-claim, refreshed token) is
stored and sent back (see client.py).

The app/device values are configurable per profile (``DeviceProfile.from_dict``). The defaults below come
from the official APK com.instagram.android 458.0.0.58.163 (versionCode 386421837). Since this code is
public, use your own device profile in production: a public, hard-coded fingerprint is easy to spot.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import random
import time
import uuid
from dataclasses import asdict, dataclass, fields
from typing import Any
from urllib.parse import unquote

API_HOST = "https://i.instagram.com"

# Response headers the app stores and sends back (ig-set-<name> -> <name>)
ECHOED_HEADERS = {"authorization", "x-mid", "ig-u-rur", "ig-u-ds-user-id", "ig-u-shbid", "ig-u-shbts",
                  "ig-u-ig-direct-region-hint"}
# Of those, the ones that belong to the device rather than to one login
DEVICE_HEADERS = {"x-mid"}
# Encrypted part of the IG-U-* region cookies: the app starts from a canned value, the server refreshes it
_REGION_HINT = "01f7ae1493252280d72f6d0d554447cb1dc9049b6b2c507c08605b7"


class SessionError(ValueError):
    """The sessionid does not have the expected format."""


@dataclass(frozen=True)
class DeviceProfile:
    app_version: str = "458.0.0.58.163"
    app_version_code: str = "386421837"
    app_id: str = "567067343352427"  # the Android app; 936619743392459 is the web app: never mix them
    bloks_version_id: str = "799db3e387d7a21a19c72918b8698b6cd28a1516ade363792c100ed45a0f9f0b"
    capabilities: str = "3brTv10="
    android_version: int = 29
    android_release: str = "10"
    dpi: str = "640dpi"
    resolution: str = "2160x3840"
    manufacturer: str = "Sony"
    model: str = "G8141"
    device: str = "G8141"
    cpu: str = "qcom"
    locale: str = "it_IT"
    country: str = "IT"
    # Seed for the per-account device ids: change it to get a different phone for the same account
    seed: str = "agentpostgate"

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "DeviceProfile":
        if not data:
            return cls()
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"Unknown device profile keys: {', '.join(unknown)}")
        values = dict(data)
        if "android_version" in values:
            values["android_version"] = int(values["android_version"])
        return cls(**{k: (str(v) if k != "android_version" else v) for k, v in values.items()})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def user_agent(self) -> str:
        return (f"Instagram {self.app_version} Android ({self.android_version}/{self.android_release}; {self.dpi}; "
                f"{self.resolution}; {self.manufacturer}; {self.model}; {self.device}; {self.cpu}; "
                f"{self.locale}; {self.app_version_code})")

    def configure_block(self) -> dict:
        """The ``device`` block the app puts in publishing payloads."""
        return {"manufacturer": self.manufacturer, "model": self.model, "android_version": self.android_version,
                "android_release": self.android_release}


def parse_session(raw: str) -> dict[str, str]:
    """Split the web ``sessionid`` cookie (URL-encoded or not) into the parts the app header needs."""
    session = unquote((raw or "").strip())
    user_id = session.split(":", 1)[0]
    if not user_id.isdigit():
        raise SessionError("Invalid sessionid: it must start with the account id (e.g. 1234567%3A...)")
    return {"sessionid": session, "ds_user_id": user_id}


def bearer_token(raw: str) -> str:
    parts = parse_session(raw)
    payload = json.dumps({"ds_user_id": parts["ds_user_id"], "sessionid": parts["sessionid"]},
                         separators=(",", ":"))
    return "Bearer IGT:2:" + base64.b64encode(payload.encode()).decode()


def identity(user_id: str, seed: str = "agentpostgate") -> dict[str, str]:
    """Stable device ids for one account: the same account is always the same phone."""
    rnd = random.Random(f"{seed}:{user_id}")

    def uuid4() -> str:
        return str(uuid.UUID(int=rnd.getrandbits(128), version=4))

    device_id = uuid4()
    phone_id = uuid4()
    android_id = "android-%016x" % rnd.getrandbits(64)
    mid = "X" + hmac.new(str(rnd.getrandbits(64)).encode(), (android_id + device_id).encode(),
                         hashlib.md5).hexdigest() + "%023x" % rnd.getrandbits(92)
    return {"device_id": device_id, "phone_id": phone_id, "android_id": android_id, "mid": mid[:40]}


def base_headers(raw_session: str, dev: DeviceProfile) -> dict[str, str]:
    """Headers the app sends on every request, with this account's device identity."""
    user_id = parse_session(raw_session)["ds_user_id"]
    ids = identity(user_id, dev.seed)
    now = int(time.time())
    expires = now + 31536000  # the app writes its cookies valid for a year
    language = dev.locale.replace("_", "-")
    return {
        "User-Agent": dev.user_agent(),
        "X-IG-App-ID": dev.app_id,
        "X-IG-Capabilities": dev.capabilities,
        "X-IG-Connection-Type": "WIFI",
        "X-IG-Bandwidth-Speed-KBPS": "-1.000",
        "X-IG-Bandwidth-TotalBytes-B": "0",
        "X-IG-Bandwidth-TotalTime-MS": "0",
        "X-IG-App-Locale": dev.locale,
        "X-IG-Device-Locale": dev.locale,
        "X-IG-Mapped-Locale": dev.locale,
        "X-IG-App-Startup-Country": dev.country,
        "X-IG-Timezone-Offset": str(-time.timezone),
        "X-IG-WWW-Claim": "0",
        "X-Bloks-Version-Id": dev.bloks_version_id,
        "X-Bloks-Is-Layout-RTL": "false",
        "X-Bloks-Is-Panorama-Enabled": "true",
        "X-Pigeon-Session-Id": f"UFS-{uuid.uuid4()}-0",
        "X-Pigeon-Rawclienttime": f"{time.time():.3f}",
        "X-FB-HTTP-Engine": "Tigon/MNS/TCP",
        "X-Tigon-Is-Retry": "False",
        "X-FB-Client-IP": "True",
        "X-FB-Server-Cluster": "True",
        "X-Zero-Balance": "INIT",
        "X-Zero-State": "unknown",
        "Zero-HTTP-Network-Interface": "wifi",
        "Accept-Language": f"{language}, en-US",
        "Accept-Encoding": "gzip, deflate",
        "Priority": "u=3",
        "IG-INTENDED-USER-ID": user_id,
        "IG-U-DS-USER-ID": user_id,
        "IG-U-IG-DIRECT-REGION-HINT": f"LLA,{user_id},{expires}:{_REGION_HINT}",
        "IG-U-SHBID": f"12695,{user_id},{expires}:{_REGION_HINT}",
        "IG-U-SHBTS": f"{now},{user_id},{expires}:{_REGION_HINT}",
        "IG-U-RUR": f"RVA,{user_id},{expires}:{_REGION_HINT}",
        "Authorization": bearer_token(raw_session),
        "X-IG-Device-ID": ids["device_id"],
        "X-IG-Family-Device-ID": ids["phone_id"],
        "X-IG-Android-ID": ids["android_id"],
        "X-MID": ids["mid"],
    }


def user_breadcrumb(size: int) -> str:
    """The breadcrumb the app attaches to comments: how long it took to type a text of ``size`` chars."""
    key = "iN4$aGr0m"
    dt = int(time.time() * 1000)
    elapsed = random.randint(500, 1500) + size * random.randint(500, 1500)
    changes = max(1, size // random.randint(3, 5))
    data = f"{size} {elapsed} {changes} {dt}"
    sig = base64.b64encode(hmac.new(key.encode(), data.encode(), hashlib.sha256).digest()).decode()
    return f"{sig}\n{base64.b64encode(data.encode()).decode()}\n"
