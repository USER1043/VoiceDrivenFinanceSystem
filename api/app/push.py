"""Web Push: VAPID keys and sending one notification to one browser.

Generate the keys once and put them in the environment (VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY):

    uv run python -m app.push generate-keys
"""

import base64
import json
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import WebPushException, webpush

from app.config import Settings
from app.models import PushSubscription

log = logging.getLogger(__name__)

# Push services answer 404/410 when the browser unsubscribed or the subscription expired.
GONE = {404, 410}


@dataclass(frozen=True)
class Notification:
    title: str
    body: str
    url: str = "/"
    tag: str | None = None  # a newer notification with the same tag replaces the older one

    def payload(self) -> str:
        return json.dumps(
            {"title": self.title, "body": self.body, "url": self.url, "tag": self.tag},
            ensure_ascii=False,
        )


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def generate_keys() -> tuple[str, str]:
    """(public key for the browser, private key for the server), both base64url."""
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    public = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return _b64url(public), _b64url(private)


def _subject(settings: Settings) -> str:
    subject = settings.vapid_subject or f"mailto:{settings.admin_email}"
    return subject if subject.startswith(("mailto:", "https://")) else f"mailto:{subject}"


def _send_with_pywebpush(info: dict[str, Any], payload: str, settings: Settings) -> int:
    try:
        response = webpush(
            info,
            payload,
            vapid_private_key=settings.vapid_private_key,
            vapid_claims={"sub": _subject(settings)},
            ttl=12 * 3600,
            timeout=10,
        )
    except WebPushException as exc:
        status = exc.response.status_code if exc.response is not None else 0
        if status not in GONE:
            log.warning("push failed with status %s", status)
        return status
    return int(getattr(response, "status_code", 201))


# Tests swap this for a fake that records what would have been sent.
sender: Callable[[dict[str, Any], str, Settings], int] = _send_with_pywebpush


def send(subscription: PushSubscription, notification: Notification, settings: Settings) -> int:
    """Returns the push service's HTTP status (2xx delivered, 404/410 gone, 0 unreachable)."""
    info = {
        "endpoint": subscription.endpoint,
        "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth},
    }
    return sender(info, notification.payload(), settings)


def main(argv: list[str]) -> int:
    if argv != ["generate-keys"]:
        print("usage: python -m app.push generate-keys", file=sys.stderr)
        return 2
    public, private = generate_keys()
    print(f"VAPID_PUBLIC_KEY={public}\nVAPID_PRIVATE_KEY={private}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
