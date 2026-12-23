"""A person's strong proofs, a passkey or a second factor, and the port that holds them."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from nora.domain.authentication import OpenedSession
from nora.domain.managed import Outcome

ProofKind = Literal["passkey", "second_factor"]
#: In place of an account: the proof stands on its own and goes with no unlink.
ALONE = "alone"
#: Where the authenticator's flags stand in its signed data, and the one that says it checked
#: its owner by a face, a finger or a PIN rather than by a touch.
_FLAGS_AT, _OWNER_CHECKED = 32, 0x04


@dataclass(frozen=True)
class HeldProof:
    """One strong proof a person has set up. `label` is their own word for it, else what holds
    it where its maker says; `account` is the one it was added through, None when unknown.
    `holder` is the identity that has it, and `usable` whether that one is active."""

    id: str
    kind: ProofKind
    label: str | None
    added_at: datetime
    account: str | None = None
    holder: str = ""
    usable: bool = True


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

    async def held(self, external_id: str) -> tuple[Outcome, tuple[HeldProof, ...] | None]:
        """Every strong proof one identity has set up, oldest first. Denied when the service
        never had it."""
        ...

    async def passkey_of(
        self, external_id: str, credential: str,
    ) -> tuple[Outcome, HeldProof | None]:
        """The passkey that answered, by its WebAuthn id."""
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

    async def describe(
        self, external_id: str, proof_id: str, *, label: str | None = None,
        account: str | None = None,
    ) -> Outcome:
        """Keep what Nora knows of a proof beside it, for as long as it is held. What is None
        stays as it is."""
        ...

    async def remove(self, person_id: str, proof_id: str) -> Outcome: ...

    async def prove_second_factor(self, person_id: str, code: str) -> Outcome:
        """Whether `code` is one the person's app shows now. It opens nothing that stays."""
        ...

    async def end_session(self, session_token: str) -> Outcome: ...


def owner_checked(authenticator_data: str) -> bool:
    """Whether the device checked its owner. The passkey signs this, so it holds only once the
    signature does."""
    try:
        raw = base64.urlsafe_b64decode(authenticator_data + "=" * (-len(authenticator_data) % 4))
    except (binascii.Error, ValueError):
        return False
    return len(raw) > _FLAGS_AT and bool(raw[_FLAGS_AT] & _OWNER_CHECKED)


def owner_checked_at_creation(attestation: str) -> bool:
    """The same of a new passkey: Nora takes only answers whose device checked its owner, so one
    that never does could never be used."""
    try:
        raw = base64.urlsafe_b64decode(attestation + "=" * (-len(attestation) % 4))
        found, _ = _cbor(raw, 0)
    except (binascii.Error, ValueError, IndexError):
        return False
    signed = found.get("authData") if isinstance(found, dict) else None
    return isinstance(signed, bytes) and len(signed) > _FLAGS_AT and bool(
        signed[_FLAGS_AT] & _OWNER_CHECKED)


def _cbor(raw: bytes, at: int, depth: int = 0) -> tuple[Any, int]:
    """One CBOR value and where it ends, of the kinds an attestation holds (RFC 8949)."""
    major, size, at = raw[at] >> 5, raw[at] & 31, at + 1
    if size > 27 or depth > 8:
        raise ValueError("not an attestation")
    if size > 23:
        width = 1 << (size - 24)
        size, at = int.from_bytes(raw[at:at + width], "big"), at + width
    if major in (0, 1, 7):
        return size, at
    if major in (2, 3):
        end = at + size
        if end > len(raw):
            raise ValueError("cut short")
        return raw[at:end] if major == 2 else raw[at:end].decode(), end
    if major == 6:
        return _cbor(raw, at, depth + 1)
    parts: list[Any] = []
    for _ in range(size * (major - 3)):
        part, at = _cbor(raw, at, depth + 1)
        parts.append(part)
    if major == 4:
        return parts, at
    keys = [key if isinstance(key, (int, str)) else repr(key) for key in parts[::2]]
    return dict(zip(keys, parts[1::2], strict=True)), at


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
