"""
Webhook secrets and signatures, as the open Standard Webhooks scheme makes them.

The headers and what is signed are in `standard_webhook_id` and what follows it. Which
key a signature is made with is the caller's: a connection's server signs with the bytes
of its `whsec_` secret, a plain webhook with whatever its secret stands for.
"""

import base64
import hashlib
import hmac
from collections.abc import Mapping
from datetime import UTC, datetime

__all__ = ["WHSEC_PREFIX", "standard_webhook_id", "whsec", "whsec_key"]

# How far from now a post's time may be, either way.
_FRESH_SECONDS = 300
# How Standard Webhooks writes a secret: this, then its key in base64.
WHSEC_PREFIX = "whsec_"


def whsec(key: bytes) -> str:
    """A secret written as Standard Webhooks writes one: `whsec_` and the key in base64."""
    return WHSEC_PREFIX + base64.b64encode(key).decode()


def whsec_key(secret: str) -> bytes | None:
    """The key a secret written so stands for: the bytes after `whsec_`. None if they are
    not base64."""
    try:
        return base64.b64decode(secret.removeprefix(WHSEC_PREFIX), validate=True)
    except ValueError:
        return None


def standard_webhook_id(
    key: bytes, headers: Mapping[str, str], body: bytes, now: datetime
) -> str | None:
    """The post's `webhook-id`, if it is signed with `key` as Standard Webhooks signs one.

    None if any of the three headers is missing, its time is not a number or is more than
    five minutes from `now`, or no `v1` signature it carries holds. The body is checked as
    it came, and the signatures are compared in constant time.
    """
    lower = {name.lower(): value for name, value in headers.items()}
    message_id = lower.get("webhook-id")
    stamp = lower.get("webhook-timestamp")
    signatures = lower.get("webhook-signature")
    if not message_id or not stamp or not signatures:
        return None
    try:
        sent = datetime.fromtimestamp(int(stamp), UTC)
    except (ValueError, OverflowError, OSError):
        return None
    if abs((now - sent).total_seconds()) > _FRESH_SECONDS:
        return None
    signed = f"{message_id}.{stamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    held = any(
        version == "v1" and hmac.compare_digest(given.encode(), expected.encode())
        for version, _, given in (one.partition(",") for one in signatures.split())
    )
    return message_id if held else None
