"""Web Push notifications (VAPID) for reminders and finished coding jobs.

The VAPID key pair is generated once in data/push_vapid.json (0600) and never leaves workstation.
Notification text is encrypted to the phone's push subscription (aes128gcm); Apple's push service
only sees the endpoint and routing metadata, not the text. Enabling notifications is opt-in in the
app; Forget everything removes the subscriptions.
"""
import base64
import json
import logging
import os
import threading

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from . import db, net_log
from .config import DATA_DIR, settings

log = logging.getLogger("assistant.push")
KEY_PATH = DATA_DIR / "push_vapid.json"
_lock = threading.Lock()
_keys: dict | None = None


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _generate() -> dict:
    private = ec.generate_private_key(ec.SECP256R1())
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    public = _b64url(private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
    return {"private_pem": pem, "public_key": public}


def keys() -> dict:
    """The local VAPID key pair; generated on first use, owner-only on disk."""
    global _keys
    with _lock:
        if _keys is not None:
            return _keys
        if KEY_PATH.exists():
            _keys = json.loads(KEY_PATH.read_text())
            return _keys
        _keys = _generate()
        fd = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(_keys, f)
        return _keys


def public_key() -> str:
    return keys()["public_key"]


def _session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False          # a proxy in the environment must not see push subscriptions
    return s


def notify(title: str, body: str, *, tag: str = "cerys", url: str = "/", alarm: bool = False) -> int:
    """Send a notification to every subscribed device. Returns how many were delivered."""
    subs = db.list_push_subscriptions()
    if not subs:
        return 0
    from pywebpush import WebPushException, webpush
    payload = json.dumps({"title": title, "body": body, "tag": tag, "url": url, "alarm": alarm})
    claims = {"sub": settings.get("push", {}).get("subject", "mailto:cerys@localhost")}
    sent = 0
    session = _session()
    try:
        for sub in subs:
            ok = False
            try:
                webpush(
                    {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
                    data=payload,
                    vapid_private_key=keys()["private_pem"],
                    vapid_claims=claims,
                    requests_session=session,
                    timeout=10,
                    ttl=3600,
                )
                sent += 1
                ok = True
            except WebPushException as e:
                status = getattr(getattr(e, "response", None), "status_code", None)
                log.warning("push delivery failed (%s)", status or type(e).__name__)
                if status in (404, 410):
                    db.delete_push_subscription(sub["endpoint"])   # the phone threw the subscription away
            except Exception as e:  # network, crypto, malformed subscription: keep the server alive
                log.warning("push delivery failed: %s", type(e).__name__)
            finally:
                net_log.request(sub["endpoint"], "cerys.push", len(payload.encode()), ok)
    finally:
        session.close()
    return sent
