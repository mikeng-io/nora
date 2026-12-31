"""Kratos behind `ProofAuthority`.

Kratos adds, removes and proves a credential only inside a session of its holder. The door
never hands the browser's session on, so Nora opens one of her own for each of these and ends
it when it is done, except where the session is the answer.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from nora.domain.authentication import HeldProof, OpenedSession, ProofCeremony, ProofKind
from nora.domain.managed import Outcome, OutcomeStatus, complete, denied, unavailable
from nora.domain.observation_render import object_handle
from nora.infra.ory import KratosProofClient, KratosProofs
from nora.people.domain.proofs import ProofAuthority
from nora.people.domain.sessions import SessionAuthority, SessionOpener

log = logging.getLogger("nora.people.kratos_proofs")


def _unsure(outcome: Outcome) -> Outcome:
    """A change Kratos did not answer for may have been applied."""
    if outcome.status is OutcomeStatus.UNAVAILABLE:
        return Outcome(OutcomeStatus.INCOMPLETE, outcome.detail)
    return outcome


def _passkey_id(credential: str, owner: str) -> str:
    return object_handle("passkey", credential, account_key=owner)


def _held(external_id: str, found: KratosProofs) -> dict[str, tuple[HeldProof, str | None]]:
    """Each proof by the opaque id people see, with the id Kratos removes a passkey by."""
    owner, notes = found.kratos_identity_id, found.notes

    def _proof(proof_id: str, kind: ProofKind, maker: str | None, at: datetime) -> HeldProof:
        note = notes.get(proof_id, {})
        return HeldProof(proof_id, kind, note.get("label") or maker, at, note.get("account"),
                         external_id)

    held: dict[str, tuple[HeldProof, str | None]] = {}
    for passkey in found.passkeys:
        proof_id = _passkey_id(passkey.credential, owner)
        held[proof_id] = (
            _proof(proof_id, "passkey", passkey.label, passkey.added_at), passkey.credential)
    if found.totp_added_at is not None:
        # The time tells one set up again from the one before it.
        proof_id = object_handle("second_factor", found.totp_added_at.isoformat(),
                                 account_key=owner)
        held[proof_id] = (
            _proof(proof_id, "second_factor", None, found.totp_added_at), None)
    return held


@dataclass(frozen=True)
class KratosProofAuthority(ProofAuthority):
    client: KratosProofClient
    sessions: SessionAuthority
    opener: SessionOpener

    @asynccontextmanager
    async def _briefly(self, person_id: str) -> AsyncIterator[tuple[Outcome, str | None]]:
        """A session of the person's own that nobody is given, ended on the way out."""
        outcome, opened = await self.opener.open_session(external_id=person_id)
        try:
            yield outcome, None if opened is None else opened.token
        finally:
            if opened is not None:
                await self._end_quietly(opened.token)

    async def _end_quietly(self, token: str) -> None:
        ended = await self.opener.end_session(token)
        if ended.status is not OutcomeStatus.COMPLETE:
            log.error("ending Nora's own session failed: %s", ended.status.value)

    async def held(self, external_id: str) -> tuple[Outcome, tuple[HeldProof, ...] | None]:
        outcome, found = await self.client.proofs(external_id)
        if found is None:
            return outcome, None
        proofs = (proof for proof, _ in _held(external_id, found).values())
        return complete(), tuple(sorted(proofs, key=lambda p: (p.added_at, p.id)))

    async def passkey_of(
        self, external_id: str, credential: str,
    ) -> tuple[Outcome, HeldProof | None]:
        outcome, found = await self.client.proofs(external_id)
        if found is None:
            return outcome, None
        raw = base64.urlsafe_b64decode(credential + "=" * (-len(credential) % 4))
        named = _held(external_id, found).get(_passkey_id(raw.hex(), found.kratos_identity_id))
        return (denied("absent"), None) if named is None else (complete(), named[0])

    async def open_sign_in(self) -> tuple[Outcome, ProofCeremony | None]:
        outcome, flow = await self.client.begin_sign_in()
        if flow is None:
            return outcome, None
        if flow.options is None:
            return denied("not-offered"), None
        return complete(), ProofCeremony(flow.flow_id, options=flow.options)

    async def sign_in(
        self, ceremony: str, assertion: Mapping[str, Any],
    ) -> tuple[Outcome, OpenedSession | None]:
        outcome, token = await self.client.sign_in(ceremony, json.dumps(assertion))
        if token is None:
            return outcome, None
        return await self._opened(token)

    async def _opened(self, token: str) -> tuple[Outcome, OpenedSession | None]:
        """The session Kratos says `token` is, ended when it cannot say."""
        opened: OpenedSession | None = None
        try:
            outcome, session = await self.sessions.whoami(token)
            if session is not None:
                opened = OpenedSession(token=token, session=session)
            return outcome, opened
        finally:
            if opened is None:  # a cancelled request included
                await self._end_quietly(token)

    async def open_new(
        self, person_id: str, kind: ProofKind, *, label: str,
    ) -> tuple[Outcome, ProofCeremony | None]:
        outcome, found = await self.client.proofs(person_id)
        if found is None:
            return outcome, None
        told = await self.client.set_label(found.kratos_identity_id, label)
        if told.status is not OutcomeStatus.COMPLETE:
            return told, None
        async with self._briefly(person_id) as (outcome, token):
            if token is None:
                return outcome, None
            begun, flow = await self.client.begin_settings(token)
        if flow is None:
            return begun, None
        if kind == "passkey" and flow.options is not None:
            return complete(), ProofCeremony(flow.flow_id, options=flow.options)
        if kind == "second_factor" and flow.totp_secret and flow.totp_qr:
            return complete(), ProofCeremony(
                flow.flow_id, secret=flow.totp_secret, qr=flow.totp_qr)
        return unavailable("not-offered"), None

    async def add(
        self, person_id: str, ceremony: str, answer: Mapping[str, Any] | str,
    ) -> Outcome:
        async with self._briefly(person_id) as (outcome, token):
            if token is None:
                return outcome
            if isinstance(answer, str):
                return _unsure(await self.client.add_totp(token, ceremony, answer))
            return _unsure(await self.client.add_passkey(token, ceremony, json.dumps(answer)))

    async def describe(
        self, external_id: str, proof_id: str, *, label: str | None = None,
        account: str | None = None,
    ) -> Outcome:
        outcome, found = await self.client.proofs(external_id)
        if found is None:
            return outcome
        held = _held(external_id, found)
        if proof_id not in held:
            return denied("absent")
        notes = {key: note for key, note in found.notes.items() if key in held}
        new = {name: word for name, word in (("label", label), ("account", account))
               if word is not None}
        return await self.client.set_notes(
            found, {**notes, proof_id: {**notes.get(proof_id, {}), **new}})

    async def remove(self, person_id: str, proof_id: str) -> Outcome:
        outcome, found = await self.client.proofs(person_id)
        if found is None:
            return outcome
        removed = await self._remove(person_id, proof_id, found)
        if removed.status is OutcomeStatus.COMPLETE and proof_id in found.notes:
            kept = {key: note for key, note in found.notes.items() if key != proof_id}
            forgotten = await self.client.set_notes(found, kept)
            if forgotten.status is not OutcomeStatus.COMPLETE:
                log.error("what was kept of a removed proof stays: %s", forgotten.status.value)
        return removed

    async def _remove(self, person_id: str, proof_id: str, found: KratosProofs) -> Outcome:
        named = _held(person_id, found).get(proof_id)
        if named is None:
            return denied("absent")
        proof, credential = named
        if proof.kind == "second_factor" or credential is None:
            return _unsure(await self.client.remove_totp(found.kratos_identity_id))
        async with self._briefly(person_id) as (opened, token):
            if token is None:
                return opened
            begun, flow = await self.client.begin_settings(token)
            if flow is None:
                return begun
            return _unsure(await self.client.remove_passkey(token, flow.flow_id, credential))

    async def prove_second_factor(self, person_id: str, code: str) -> Outcome:
        async with self._briefly(person_id) as (outcome, token):
            return outcome if token is None else await self.client.prove_totp(token, code)

    async def end_session(self, session_token: str) -> Outcome:
        return await self.opener.end_session(session_token)
