"""Web Push (RFC 8030) with an application server's key (VAPID, RFC 8292). A notice has no body, so
there is nothing to encrypt. An address is a secret of its browser: it is in no log and no error."""

from __future__ import annotations

import time
from collections.abc import Callable
from urllib.parse import urlsplit

import aiohttp
import jwt
from cryptography.hazmat.primitives.asymmetric import ec

from nora.conversation.domain.notified_devices import Sent
from nora.infra.public_http import PublicTCPConnector
from nora.infra.push_keys import public_half

#: How long a push service keeps a notice for a device that is off, in seconds.
KEEP_SECONDS = 24 * 3600
#: How long one signed claim is good for, in seconds; the standard allows a day.
_CLAIM_SECONDS = 12 * 3600
#: Notices of one topic replace each other while they wait, so a device wakes to one. The push
#: service reads it, so it says nothing.
_TOPIC = "AAAA"


class WebPush:
    """Rings a browser through the push service its registration names. Connections go only to
    public addresses, over TLS, through no proxy, and no redirect is followed. One that is not
    made within `connect_seconds` took no notice."""

    def __init__(
        self, *, key: ec.EllipticCurvePrivateKey, contact: str, timeout_seconds: float = 10.0,
        connect_seconds: float = 5.0,
        connector: Callable[[], aiohttp.TCPConnector] = PublicTCPConnector,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._key = key
        self._public_key = public_half(key)
        self._contact = contact
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds, connect=connect_seconds)
        self._connector = connector
        self._clock = clock

    def _headers(self, address: str) -> dict[str, str]:
        parts = urlsplit(address)
        token = jwt.encode(
            {"aud": f"{parts.scheme}://{parts.netloc}", "sub": self._contact,
             "exp": int(self._clock()) + _CLAIM_SECONDS}, self._key, algorithm="ES256")
        return {"Authorization": f"vapid t={token}, k={self._public_key}",
                "TTL": str(KEEP_SECONDS), "Topic": _TOPIC}

    async def ring(self, address: str) -> Sent:
        """Send one empty notice; only `away` says for certain that none was taken."""
        if urlsplit(address).scheme != "https":
            return "refused"
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout, connector=self._connector(),
                                      cookie_jar=aiohttp.DummyCookieJar()) as session,
                session.post(address, headers=self._headers(address),
                             allow_redirects=False) as answer,
            ):
                status = answer.status
        except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError):
            return "away"
        except (TimeoutError, aiohttp.ServerConnectionError, aiohttp.ClientOSError,
                aiohttp.ClientPayloadError):
            return "uncertain"  # it may have been taken before the connection broke
        except (aiohttp.ClientError, ValueError):
            return "refused"
        if 200 <= status < 300:
            return "told"
        if status in (404, 410):
            return "gone"
        return "away" if status == 429 or status >= 500 else "refused"
