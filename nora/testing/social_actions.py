"""Shared fakes for `SocialActionAdapter` and `ActStore` used by contract and unit tests."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

from nora.domain.social_actions import (
    ActGuarantee,
    ActionFailureKind,
    ActionOutcome,
    ActionToken,
    PendingFollowRequest,
    RateLimit,
    RequestsReadResult,
    WriteCap,
    verify_action_token,
)
from nora.infra.social.action_client import (
    INSTAGRAM_ACT_GUARANTEES,
    INSTAGRAM_RATE_LIMITS,
    INSTAGRAM_WRITE_CAPS,
)
from nora.memory.domain.acts import Act, ActAuthority, Outcome


class FakeSocialActionAdapter:
    """In-memory `SocialActionAdapter` with token verification, read-back and halt parity."""

    def __init__(
        self,
        *,
        network: str = "instagram",
        account: str = "primary",
        write_caps: frozenset[WriteCap] = INSTAGRAM_WRITE_CAPS,
        guarantees: Mapping[WriteCap, ActGuarantee] = INSTAGRAM_ACT_GUARANTEES,
        rate_limits: Mapping[WriteCap, RateLimit] = INSTAGRAM_RATE_LIMITS,
        signing_secret: bytes = b"",
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.network = network
        self.account = account
        self.write_caps = write_caps
        self.guarantees = MappingProxyType(dict(guarantees))
        self.rate_limits = MappingProxyType(dict(rate_limits))
        self._signing_secret = signing_secret
        self._clock = clock
        self._seen_nonces: dict[str, int] = {}
        self.halted = False
        self.halt_reason = ""
        self.calls: list[tuple[WriteCap, str, ActionToken, str | None]] = []
        self.verify_calls: list[tuple[WriteCap, str]] = []
        self.list_requests_calls: list[int] = []
        self.pending_requests: list[PendingFollowRequest] = []
        self.state_map: dict[tuple[WriteCap, str], bool | None] = {}
        self.scripted_outcomes: dict[tuple[WriteCap, str], ActionOutcome] = {}
        self.default_outcome: ActionOutcome = ActionOutcome(ok=True)

    async def execute(
        self,
        *,
        verb: WriteCap,
        canonical_target_id: str,
        token: ActionToken,
        idempotency_key: str | None = None,
    ) -> ActionOutcome:
        if verb not in self.write_caps or verb is WriteCap.LIST_REQUESTS:
            return ActionOutcome(
                ok=False, failure=ActionFailureKind.UNSUPPORTED, detail="unsupported"
            )
        if self._signing_secret:
            ok, reason = verify_action_token(
                token,
                secret=self._signing_secret,
                now_s=int(self._clock()),
                expected_account=self.account,
                expected_network=self.network,
                expected_verb=verb.value,
                expected_target_id=canonical_target_id,
                expected_occasion=token.occasion,
                expected_act_id=token.act_id,
                seen_nonces=self._seen_nonces,
            )
            if not ok:
                return ActionOutcome(
                    ok=False, failure=ActionFailureKind.REFUSED, detail=reason
                )
        if self.halted:
            return ActionOutcome(
                ok=False, failure=ActionFailureKind.HALT, detail="account_halted"
            )
        self.calls.append((verb, canonical_target_id, token, idempotency_key))
        outcome = self.scripted_outcomes.get((verb, canonical_target_id), self.default_outcome)
        if outcome.failure is ActionFailureKind.HALT:
            self.halted = True
            self.halt_reason = outcome.detail or "checkpoint"
        return outcome

    async def verify_state(
        self, *, verb: WriteCap, canonical_target_id: str
    ) -> bool | None:
        self.verify_calls.append((verb, canonical_target_id))
        if self.guarantees.get(verb) != "read_back":
            return None
        return self.state_map.get((verb, canonical_target_id))

    async def list_requests(self, *, limit: int = 20) -> RequestsReadResult:
        self.list_requests_calls.append(limit)
        if self.halted:
            return RequestsReadResult(status="unavailable", detail="account_halted")
        shown = tuple(self.pending_requests[: max(1, min(limit, 50))])
        if not shown:
            return RequestsReadResult(status="nothing_found", requests=())
        return RequestsReadResult(status="ok", requests=shown)

    async def is_halted(self) -> bool:
        return self.halted


class InMemoryActStore:
    """In-memory `ActStore` recording every reserved `nora_act` and `nora_act_outcome`."""

    def __init__(self) -> None:
        self.acts: dict[str, Act] = {}
        self.outcomes: dict[str, list[Outcome]] = {}
        self.pass_rows: list[tuple[ActAuthority, str, list[str] | None, dict[str, Any]]] = []

    async def reserve(self, act: Act) -> bool:
        act_id = act.identity.id
        if act_id in self.acts:
            return False
        self.acts[act_id] = act
        self.outcomes[act_id] = []
        return True

    async def latest(self, act: Act) -> Outcome | None:
        rows = self.outcomes.get(act.identity.id, [])
        return rows[-1] if rows else None

    async def observe(self, act: Act, outcome: Outcome) -> None:
        self.outcomes.setdefault(act.identity.id, []).append(outcome)

    async def by_key(self, executor: str, key: str) -> Act | None:
        for act in self.acts.values():
            if act.identity.executor == executor and act.key == key:
                return act
        return None

    async def by_destination(self, executor: str, destination: str) -> Act | None:
        for act in self.acts.values():
            if act.identity.executor == executor and act.destination == destination:
                return act
        return None

    async def append_pass(
        self,
        authority: ActAuthority,
        kind: str,
        content: list[str] | None,
        *,
        ordinal: int | None = None,
        silence_reason: str | None = None,
        recheck_reason: str | None = None,
    ) -> None:
        self.pass_rows.append(
            (
                authority,
                kind,
                content,
                {
                    "ordinal": ordinal,
                    "silence_reason": silence_reason,
                    "recheck_reason": recheck_reason,
                },
            )
        )

    async def settle_pass(self, authority: ActAuthority) -> None:
        return None

    async def read_pass(self, unit: str, pass_id: str) -> dict[str, list[str] | None]:
        return {}


__all__ = ["FakeSocialActionAdapter", "InMemoryActStore"]
