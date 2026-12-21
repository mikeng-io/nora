"""Fresh proof (`docs/design/web/sign-in.md#fresh-proof`): which step a person must take
before an act a borrowed device must not perform, decided from when each proof was made."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nora.domain.api import Caller, CallerKind, FreshProofStep
from nora.domain.authentication import PersonSession, SessionProof
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.people import FreshProof, FreshProofUnavailableError
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
WINDOW = timedelta(minutes=5)
RECENT = NOW - timedelta(minutes=1)
OLD = NOW - timedelta(minutes=30)


async def _world(
    *proofs: SessionProof, second_factor: bool = False,
) -> tuple[FreshProof, FakeSessionAuthority, Caller]:
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    await bindings.register(
        person=ManagedPerson("ada", PersonLifecycle.ACTIVE, display_name="ada"),
        account=ManagedAccount(
            account_id="acct-ada", person_id="ada", platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", "sig-ada")}),
            state=AccountState.BOUND,
        ),
    )
    sessions.mint("token-ada", PersonSession(
        "sess-ada", "ada", OLD, NOW + timedelta(hours=1), ("code",), proofs=proofs))
    if second_factor:
        sessions.second_factors.add("ada")
    check = FreshProof(bindings=bindings, sessions=sessions, window=WINDOW, clock=lambda: NOW)
    return check, sessions, Caller(CallerKind.PERSON, person_id="ada", session_id="sess-ada")


async def test_without_a_second_factor_a_recent_sign_in_is_fresh_and_an_old_one_asks_again(
) -> None:
    check, _, caller = await _world(SessionProof(RECENT, second_factor=False))
    assert await check.missing_step(caller) is None

    check, _, caller = await _world(SessionProof(OLD, second_factor=False))
    assert await check.missing_step(caller) is FreshProofStep.SIGN_IN


async def test_a_session_with_no_proof_it_can_date_asks_again() -> None:
    check, _, caller = await _world()
    assert await check.missing_step(caller) is FreshProofStep.SIGN_IN


async def test_with_a_second_factor_only_a_recent_use_of_it_is_fresh() -> None:
    # Signed in again moments ago, but the second factor was last used long ago.
    check, _, caller = await _world(
        SessionProof(OLD, second_factor=True), SessionProof(RECENT, second_factor=False),
        second_factor=True,
    )
    assert await check.missing_step(caller) is FreshProofStep.SECOND_FACTOR

    check, _, caller = await _world(
        SessionProof(OLD, second_factor=False), SessionProof(RECENT, second_factor=True),
        second_factor=True,
    )
    assert await check.missing_step(caller) is None


async def test_a_proof_dated_in_the_future_is_not_believed() -> None:
    check, _, caller = await _world(
        SessionProof(NOW + timedelta(minutes=1), second_factor=False))
    with pytest.raises(FreshProofUnavailableError):
        await check.missing_step(caller)
    check, _, caller = await _world(  # a few seconds of clock skew is still believed
        SessionProof(NOW + timedelta(seconds=2), second_factor=False))
    assert await check.missing_step(caller) is None


async def test_a_caller_without_a_session_has_no_proof_and_is_told_its_step() -> None:
    check, _, _ = await _world(SessionProof(RECENT, second_factor=True), second_factor=True)
    sessionless = Caller(CallerKind.PERSON, person_id="ada")
    assert await check.missing_step(sessionless) is FreshProofStep.SECOND_FACTOR


async def test_an_authority_out_of_reach_or_an_ended_session_is_never_waived() -> None:
    check, sessions, caller = await _world(SessionProof(RECENT, second_factor=False))
    sessions.down = True
    with pytest.raises(FreshProofUnavailableError):
        await check.missing_step(caller)

    check, sessions, caller = await _world(SessionProof(RECENT, second_factor=False))
    sessions.end("sess-ada")
    with pytest.raises(FreshProofUnavailableError):
        await check.missing_step(caller)


def test_a_window_that_is_not_positive_is_refused() -> None:
    with pytest.raises(ValueError, match="positive"):
        FreshProof(
            bindings=FakeBindingStore(), sessions=FakeSessionAuthority(), window=timedelta(0))
