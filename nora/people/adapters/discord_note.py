"""Read the note Discord signs on a request it passes to an app it shows: `X-Discord-Proxy-Payload`,
`X-Signature-Ed25519` and `X-Signature-Timestamp`."""

from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field

from nora.domain.authentication import App, SignedNote
from nora.domain.identity import Identifier

#: How far Discord's clock may be ahead of this one, in seconds.
_CLOCKS_APART = 60


class _Said(BaseModel):
    """What Nora needs of the note, in seconds since the epoch; Discord says more in it."""

    model_config = ConfigDict(strict=True)

    application_id: str
    user_id: str = Field(pattern=r"^[0-9]{1,20}$")
    created_at: int
    expires_at: int


def _bytes(text: str) -> bytes:
    raw = base64.b64decode(text, validate=True)
    if base64.b64encode(raw).decode() != text:
        raise ValueError("not the one way to write these bytes")
    return raw


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    said = dict(pairs)
    if len(said) != len(pairs):
        raise ValueError("a name is said twice")
    return said


def read_discord_note(note: SignedNote, app: App, now: datetime) -> Identifier | None:
    """The account `note` proves for `app` at `now`; None where the app's application did not sign
    it, it is for another one, or it is older than Discord or the app's own stay lets it be."""
    if app.discord is None:
        return None
    try:
        payload = _bytes(note.payload)
        # The signature first: until it holds, nothing in the payload is Discord's word.
        Ed25519PublicKey.from_public_bytes(app.discord.public_key).verify(
            _bytes(note.signature), payload)
        said = _Said.model_validate(json.loads(payload, object_pairs_hook=_once))
    except (ValueError, InvalidSignature):
        return None
    at = now.timestamp()
    if (said.application_id != app.discord.application_id
            or note.timestamp != str(said.created_at)
            or not at - app.stay.total_seconds() < said.created_at <= at + _CLOCKS_APART
            or said.expires_at <= at):
        return None
    return Identifier("discord", "user_id", said.user_id)
