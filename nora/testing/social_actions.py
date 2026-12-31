"""Shared fakes for the social action ports and `ActStore`."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from types import MappingProxyType

from nora.domain.lineage import Lineage
from nora.domain.social_actions import (
    INSTAGRAM_ACT_GUARANTEES,
    INSTAGRAM_RATE_LIMITS,
    INSTAGRAM_WRITE_CAPS,
    ActGuarantee,
    ActionFailureKind,
    ActionOutcome,
    ActionToken,
    ActProgress,
    HaltState,
    PendingFollowRequest,
    RateLimit,
    RequestsReadResult,
    ResolvedSocialItem,
    WriteCap,
    verify_action_token,
)
from nora.memory import NEVER_LEFT, Act, ActAuthority, Outcome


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
        #: What became of each act sent; a test may put one back in flight.
        self.progress: dict[str, ActProgress] = {}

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
        self.progress[token.act_id] = (
            "done" if outcome.ok
            else "uncertain" if outcome.failure is ActionFailureKind.TIMEOUT else "not_done")
        return outcome

    async def act_progress(self, *, act_id: str) -> ActProgress:
        return self.progress.get(act_id, "unknown")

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

    async def halt_state(self) -> HaltState:
        return "halted" if self.halted else "clear"


class FakeRecordedSocialItems:
    """`RecordedSocialItems` over generated rows keyed by the unit that may read them."""

    def __init__(self, items: Mapping[tuple[str, str], ResolvedSocialItem] | None = None) -> None:
        self.items = dict(items or {})

    async def recorded_item(self, *, graph_id: str, unit: str) -> ResolvedSocialItem | None:
        return self.items.get((unit, graph_id))


class InMemoryActStore:
    """In-memory `ActStore` recording every reserved act, its outcomes and pass output."""

    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self.acts: dict[str, Act] = {}
        self.reserved_at: dict[str, datetime] = {}
        self.outcomes: dict[str, list[Outcome]] = {}
        self.pass_rows: dict[tuple[object, ...], list[str] | None] = {}

    async def reserve(self, act: Act) -> bool:
        act_id = act.identity.id
        if act_id in self.acts:
            rows = self.outcomes[act_id]
            if not rows or rows[-1] != Outcome("failed", NEVER_LEFT):
                return False
            rows.append(Outcome("uncertain"))
            return True
        self.acts[act_id] = act
        self.reserved_at[act_id] = self._clock()
        self.outcomes[act_id] = []
        return True

    async def latest(self, act: Act) -> Outcome | None:
        rows = self.outcomes.get(act.identity.id)
        if rows is None:
            return None
        return rows[-1] if rows else Outcome("uncertain")

    async def observe(self, act: Act, outcome: Outcome) -> bool:
        rows = self.outcomes[act.identity.id]
        if rows and (rows[-1].verdict != "uncertain" or outcome.verdict == "uncertain"):
            return False
        rows.append(outcome)
        return True

    async def by_key(self, executor: str, key: str) -> Act | None:
        return self._find(executor, lambda act: act.key == key)

    async def by_destination(self, executor: str, destination: str) -> Act | None:
        return self._find(executor, lambda act: act.destination == destination)

    async def count_since(
        self, executor: str, occasion: str, since: datetime, until: datetime | None = None,
    ) -> int:
        return sum(
            act.identity.executor == executor
            and act.authority.pass_context is not None
            and act.authority.pass_context.occasion == occasion
            and self.reserved_at[act_id] >= since
            and (until is None or self.reserved_at[act_id] <= until)
            for act_id, act in self.acts.items()
        )

    def _find(self, executor: str, matches: Callable[[Act], bool]) -> Act | None:
        """The newest stored act without its pass, as the SQL row gives it back."""
        for act in reversed(self.acts.values()):
            if act.identity.executor == executor and matches(act):
                return replace(act, authority=replace(act.authority, pass_context=None))
        return None

    async def append_pass(
        self,
        authority: ActAuthority,
        kind: str,
        content: list[str] | dict[str, object] | None,
        *,
        ordinal: int | None = None,
        silence_reason: str | None = None,
        recheck_reason: str | None = None,
        sources: Lineage | None = None,
    ) -> None:
        context = authority.pass_context
        if context is None:
            raise ValueError("pass output requires pass provenance")
        self.pass_rows.setdefault((context.unit, context.pass_id, kind, ordinal), content)

    async def settle_pass(self, authority: ActAuthority, lost: int = 0) -> None:
        return None

    async def read_pass(self, unit: str, pass_id: str) -> dict[str, list[str] | None]:
        return {
            str(key[2]): content for key, content in self.pass_rows.items()
            if key[:2] == (unit, pass_id) and key[2] in ("expression", "silence")
        }


__all__ = ["FakeRecordedSocialItems", "FakeSocialActionAdapter", "InMemoryActStore"]
