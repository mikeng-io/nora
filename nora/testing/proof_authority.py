"""In-memory `ProofAuthority`: who holds which proof, for what does not need a real ceremony."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from nora.domain.authentication import OpenedSession
from nora.domain.managed import Outcome, complete, denied, unavailable
from nora.people.domain.proofs import HeldProof, ProofCeremony, ProofKind


class FakeProofAuthority:
    """Proofs by the identity that holds them. No device can be shown to it, so every ceremony
    is refused; `tests/integration/test_own_proofs_ory.py` runs those against Kratos."""

    def __init__(self) -> None:
        self.by_holder: dict[str, list[HeldProof]] = {}
        self.absent: set[str] = set()
        self.down = False

    def hold(self, proof: HeldProof) -> None:
        self.by_holder.setdefault(proof.holder, []).append(proof)

    async def held(self, external_id: str) -> tuple[Outcome, tuple[HeldProof, ...] | None]:
        if self.down:
            return unavailable("down"), None
        if external_id in self.absent:
            return denied("absent"), None
        return complete(), tuple(self.by_holder.get(external_id, ()))

    async def describe(
        self, external_id: str, proof_id: str, *, label: str | None = None,
        account: str | None = None,
    ) -> Outcome:
        if self.down:
            return unavailable("down")
        held = self.by_holder.get(external_id, [])
        self.by_holder[external_id] = [
            replace(p, label=label or p.label, account=account or p.account)
            if p.id == proof_id else p for p in held]
        return complete() if any(p.id == proof_id for p in held) else denied("absent")

    async def remove(self, external_id: str, proof_id: str) -> Outcome:
        if self.down:
            return unavailable("down")
        held = self.by_holder.get(external_id, [])
        self.by_holder[external_id] = [p for p in held if p.id != proof_id]
        return complete()

    async def passkey_of(
        self, _external_id: str, _credential: str,
    ) -> tuple[Outcome, HeldProof | None]:
        return denied("absent"), None

    async def open_sign_in(self) -> tuple[Outcome, ProofCeremony | None]:
        return denied("not-offered"), None

    async def sign_in(
        self, _ceremony: str, _assertion: Mapping[str, Any],
    ) -> tuple[Outcome, OpenedSession | None]:
        return denied("refused"), None

    async def open_new(
        self, _external_id: str, _kind: ProofKind,
    ) -> tuple[Outcome, ProofCeremony | None]:
        return denied("not-offered"), None

    async def add(
        self, _external_id: str, _ceremony: str, _answer: Mapping[str, Any] | str,
    ) -> Outcome:
        return denied("refused")

    async def prove_second_factor(self, _external_id: str, _code: str) -> Outcome:
        return denied("refused")

    async def end_session(self, _session_token: str) -> Outcome:
        return complete()
