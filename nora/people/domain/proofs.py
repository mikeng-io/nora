"""A person's strong proofs, a passkey or a second factor, and the port that holds them."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from nora.domain.authentication import OpenedSession
from nora.domain.managed import Outcome

ProofKind = Literal["passkey", "second_factor"]
#: Where the authenticator's flags stand in its signed data, and the one that says it checked
#: its owner by a face, a finger or a PIN rather than by a touch.
_FLAGS_AT, _OWNER_CHECKED = 32, 0x04


@dataclass(frozen=True)
class HeldProof:
    """One strong proof a person has set up. `label` is what holds it, where that is known."""

    id: str
    kind: ProofKind
    label: str | None
    added_at: datetime


@dataclass(frozen=True)
class ProofCeremony:
    """One ceremony waiting for the person's device: WebAuthn's options for a passkey, or the
    secret to put into an app for a second factor."""

    id: str = field(repr=False)
    options: Mapping[str, Any] | None = field(default=None, repr=False)
    secret: str | None = field(default=None, repr=False)
    qr: str | None = field(default=None, repr=False)


class ProofAuthority(Protocol):
    """Who holds the credentials and checks what a device answered (Ory Kratos). A refusal is
    denied and applied nothing; `incomplete` is a change that may have been applied."""

    async def held(self, person_id: str) -> tuple[Outcome, tuple[HeldProof, ...] | None]:
        """Every strong proof the person has set up, oldest first."""
        ...

    async def open_sign_in(self) -> tuple[Outcome, ProofCeremony | None]:
        """A ceremony any passkey may answer; it names nobody. Denied where none are offered."""
        ...

    async def sign_in(
        self, ceremony: str, assertion: Mapping[str, Any],
    ) -> tuple[Outcome, OpenedSession | None]:
        """Open a session for whoever holds the passkey that answered, once per ceremony."""
        ...

    async def open_new(
        self, person_id: str, kind: ProofKind,
    ) -> tuple[Outcome, ProofCeremony | None]:
        """A ceremony that only this person can finish, adding a proof of `kind`."""
        ...

    async def add(
        self, person_id: str, ceremony: str, answer: Mapping[str, Any] | str,
    ) -> Outcome:
        """Finish a ceremony with what a device created, or with a code its app shows."""
        ...

    async def remove(self, person_id: str, proof_id: str) -> Outcome: ...

    async def prove_second_factor(
        self, person_id: str, code: str,
    ) -> tuple[Outcome, OpenedSession | None]:
        """Open a session of the person's that carries the second factor, proved now."""
        ...

    async def end_session(self, session_token: str) -> Outcome: ...


def _decoded(value: str) -> bytes | None:
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError):
        return None


def answered_at(client_data: str, *, act: Literal["webauthn.create", "webauthn.get"],
                origin: str) -> bool:
    """Whether a browser showing exactly `origin`, in no other site's frame, answered `act`."""
    try:
        said = json.loads(_decoded(client_data) or b"")
    except ValueError:
        return False
    return (isinstance(said, dict) and said.get("type") == act and said.get("origin") == origin
            and said.get("crossOrigin") in (None, False))


def owner_checked(authenticator_data: str) -> bool:
    """Whether the device checked its owner. The passkey signs this, so it holds only once the
    signature does."""
    raw = _decoded(authenticator_data)
    return raw is not None and len(raw) > _FLAGS_AT and bool(raw[_FLAGS_AT] & _OWNER_CHECKED)


def options_for(options: Mapping[str, Any], *, origin: str) -> dict[str, Any] | None:
    """The options as a page at `origin` is given them, asking the device to check its owner.
    None when they are for another site, whose passkeys this page could never use."""
    party = options.get("rp")
    site = party.get("id") if isinstance(party, Mapping) else options.get("rpId")
    host = urlsplit(origin).hostname or ""
    if not isinstance(site, str) or not site or not (host == site or host.endswith("." + site)):
        return None
    given = dict(options)
    if isinstance(party, Mapping):
        chosen = options.get("authenticatorSelection")
        given["authenticatorSelection"] = {
            **(chosen if isinstance(chosen, Mapping) else {}), "userVerification": "required"}
    else:
        given["userVerification"] = "required"
    return given
