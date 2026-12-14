"""Read attachments via RPC to avoid mounting account storage or creating root-owned directories the
daemon cannot write. Accept bare base64 and data objects. Keep failures local so missing media
cannot cost the message."""

from __future__ import annotations

import base64
import binascii
import logging
from typing import Any

import aiohttp

from nora.domain.media import MediaBytes, MediaRef

log = logging.getLogger("nora.platform.signal.media")

# Lower than `directory`'s 10 s and matching `SignalRoster`'s reasoning: this
# runs on the ingest path, which the SSE reader awaits. A wedged daemon must
# cost seconds and an honest miss, never the message.
DEFAULT_TIMEOUT_SECONDS = 8.0

# 100 MiB — Signal's own attachment ceiling. A refusal here is a real answer
# ("too big to hold"), counted like any other custody outcome, not a crash and
# not a silent truncation.
DEFAULT_MAX_BYTES = 100 * 1024 * 1024

# The token prefix this adapter writes in `nora.platform.signal.parser`. It is
# private to Signal: the domain moves the string and never reads it.
_STICKER_PREFIX = "sticker:"


def _sticker_params(token: str) -> dict[str, object] | None:
    """Require the daemon's string pack ID and integer sticker ID."""
    rest = token[len(_STICKER_PREFIX):]
    pack, sep, index = rest.rpartition(":")
    if not sep or not pack or not index.isdigit():
        return None
    return {"packId": pack, "stickerId": int(index)}


class SignalMediaSource:
    """Satisfies `nora.domain.ports.MediaSource` for Signal."""

    platform = "signal"

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        self._base_url = base_url
        self._timeout = timeout_seconds
        self._max_bytes = max_bytes

    async def fetch(self, *, ref: MediaRef) -> MediaBytes:
        """Return attachment bytes or a bounded failure reason suitable for metric labels."""
        if ref.fetch_token.startswith(_STICKER_PREFIX):
            params = _sticker_params(ref.fetch_token)
            if params is None:
                # This adapter wrote the token, so a token it cannot read is a
                # bug here, not a daemon failure. Distinct reason so the metric
                # says which.
                log.warning("sticker token this adapter cannot read")
                return MediaBytes(available=False, reason="bad_token")
            method, params_out = "getSticker", params
        elif not ref.platform_id:
            # A missing attachment ID prevents lookup without implying daemon failure.
            return MediaBytes(available=False, reason="no_id")
        else:
            method, params_out = "getAttachment", {"id": ref.platform_id}

        if ref.size is not None and ref.size > self._max_bytes:
            # Check declared size before transfer and verify decoded length because the claim can be
            # wrong.
            return MediaBytes(available=False, reason="too_large")

        url = f"{self._base_url.rstrip('/')}/api/v1/rpc"
        payload = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params_out,
            "id": f"nora-{method}",
        }
        try:
            async with (
                aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=self._timeout)
                ) as session,
                session.post(url, json=payload) as resp,
            ):
                if resp.status != 200:
                    log.warning("%s: HTTP %s from %s", method, resp.status, url)
                    return MediaBytes(available=False, reason="unreachable")
                body = await resp.json()
        except Exception as exc:                                   # noqa: BLE001
            # Blind, on purpose and narrowly scoped: every transport failure is
            # the same answer to this caller, and the port forbids raising.
            log.warning("%s unreachable at %s: %s", method, url, type(exc).__name__)
            return MediaBytes(available=False, reason="unreachable")

        if not isinstance(body, dict):
            return MediaBytes(available=False, reason="bad_payload")
        if body.get("error"):
            # Count misses without logging fetch tokens. Use a fixed placeholder for sticker
            # references.
            log.info(
                "%s: signal-cli did not produce %s",
                method, ref.platform_id or "<sticker>",
            )
            return MediaBytes(available=False, reason="not_found")
        return self._decode(body.get("result"))

    def _decode(self, result: Any) -> MediaBytes:
        """Accept bare base64 or a data field and reject unknown payload shapes."""
        encoded: Any = None
        if isinstance(result, str):
            encoded = result
        elif isinstance(result, dict):
            for key in ("data", "base64", "attachment"):
                if isinstance(result.get(key), str):
                    encoded = result[key]
                    break
        if not isinstance(encoded, str) or not encoded:
            log.warning(
                "getAttachment returned a shape this adapter does not read: %s "
                "(keys, never values) — see nora/platform/signal/media.py",
                sorted(result) if isinstance(result, dict) else type(result).__name__,
            )
            return MediaBytes(available=False, reason="bad_payload")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            log.warning("getAttachment returned %d chars that are not base64", len(encoded))
            return MediaBytes(available=False, reason="bad_payload")
        if len(data) > self._max_bytes:
            return MediaBytes(available=False, reason="too_large")
        return MediaBytes(available=True, data=data)
