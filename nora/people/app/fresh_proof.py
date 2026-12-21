"""Fresh proof: a proof of control made moments ago, asked before an act a borrowed device
must not perform (`docs/design/web/sign-in.md#fresh-proof`).

A person who has set up a second factor or a passkey proves themselves again with it; one
who has not signs in again. Kratos records when each proof in a session was made, so a
first way in made moments ago never stands in for a second factor made long ago.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from nora.domain.api import Caller, CallerKind, FreshProofStep
from nora.domain.managed import OutcomeStatus
from nora.domain.managed_ports import BindingStore
from nora.people.app.authentication import list_own_sessions
from nora.people.domain.sessions import SessionAuthority


# How far ahead of Nora's clock Kratos may date a proof before the date is not believed.
_CLOCK_SKEW = timedelta(seconds=5)


class FreshProofUnavailableError(RuntimeError):
    """Raised when whether a proof is fresh cannot be checked: it is never waived."""


def _now_utc() -> datetime:
    return datetime.now(UTC)


class FreshProof:
    """Answers which step, if any, a person caller must take before an act needing fresh proof."""

    def __init__(
        self,
        *,
        bindings: BindingStore,
        sessions: SessionAuthority,
        window: timedelta,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        if window <= timedelta(0):
            raise ValueError("the fresh proof window must be positive")
        self._bindings = bindings
        self._sessions = sessions
        self._window = window
        self._clock = clock

    async def missing_step(self, caller: Caller) -> FreshProofStep | None:
        """`None` when the caller's session carries a fresh enough proof, else the step to
        take. Raises `FreshProofUnavailableError` when Kratos or the caller cannot be read."""
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            raise FreshProofUnavailableError("non-person-caller")
        outcome, second_factor = await self._sessions.second_factor(external_id=caller.person_id)
        if outcome.status is not OutcomeStatus.COMPLETE or second_factor is None:
            raise FreshProofUnavailableError(outcome.detail or "second-factor-unread")
        step = FreshProofStep.SECOND_FACTOR if second_factor else FreshProofStep.SIGN_IN
        if caller.session_id is None:
            return step
        listed, live = await list_own_sessions(
            caller, bindings=self._bindings, sessions=self._sessions,
        )
        if listed.status is not OutcomeStatus.COMPLETE or live is None:
            raise FreshProofUnavailableError(listed.detail or "sessions-unread")
        session = next(item for item in live if item.session_id == caller.session_id)
        now = self._clock()
        if any(proof.completed_at > now + _CLOCK_SKEW for proof in session.proofs):
            raise FreshProofUnavailableError("proof-dated-in-the-future")
        since = now - self._window
        if any(
            proof.completed_at >= since and (proof.second_factor or not second_factor)
            for proof in session.proofs
        ):
            return None
        return step
