"""Fresh proof (`docs/design/web/sign-in.md#fresh-proof`): which step a person must take
before an act a borrowed device must not perform, decided from when each proof was made."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import Caller, CallerKind, FreshProofStep, MissingProof, ProofWay
from nora.domain.authentication import PersonSession, SessionProof
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.people import FreshProof, FreshProofUnavailableError
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
WINDOW = timedelta(minutes=5)
RECENT = NOW - timedelta(minutes=1)
OLD = NOW - timedelta(minutes=30)
AT_HOST = MissingProof(FreshProofStep.SECOND_FACTOR, (ProofWay.HOST_CODE,), "set_up_at_host")
UNIT = ResourceAddress(ResourceKind.UNIT, "family")
BY_CODE = MissingProof(FreshProofStep.SIGN_IN, (ProofWay.CODE,))
BY_SECOND_FACTOR = MissingProof(FreshProofStep.SECOND_FACTOR, (ProofWay.SECOND_FACTOR,))


async def _world(
    *proofs: SessionProof, second_factor: bool = False, codes: bool = True,
    statements: FakeStatementRecord | None = None, former: str | None = None,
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
    if former is not None:
        bindings.aliases[former] = "ada"
    if second_factor:
        sessions.strong["ada"] = frozenset({"second_factor"})
    check = FreshProof(bindings=bindings, sessions=sessions,
                       statements=statements or FakeStatementRecord(), codes=codes,
                       window=WINDOW, clock=lambda: NOW)
    return check, sessions, Caller(CallerKind.PERSON, person_id="ada", session_id="sess-ada")


async def test_without_a_second_factor_a_recent_sign_in_is_fresh_and_an_old_one_asks_again(
) -> None:
    check, _, caller = await _world(SessionProof(RECENT, second_factor=False))
    assert await check.missing_step(caller) is None

    check, _, caller = await _world(SessionProof(OLD, second_factor=False))
    assert await check.missing_step(caller) == BY_CODE


async def test_a_session_whose_proofs_are_unlisted_is_unavailable_not_stale() -> None:
    check, _, caller = await _world()
    with pytest.raises(FreshProofUnavailableError):
        await check.missing_step(caller)


async def test_with_a_second_factor_only_a_recent_use_of_it_is_fresh() -> None:
    # Signed in again moments ago, but the second factor was last used long ago.
    check, _, caller = await _world(
        SessionProof(OLD, second_factor=True), SessionProof(RECENT, second_factor=False),
        second_factor=True,
    )
    assert await check.missing_step(caller) == BY_SECOND_FACTOR

    check, _, caller = await _world(
        SessionProof(OLD, second_factor=False), SessionProof(RECENT, second_factor=True),
        second_factor=True,
    )
    assert await check.missing_step(caller) is None


async def test_every_kind_of_strong_proof_held_is_named_and_never_a_code() -> None:
    check, sessions, caller = await _world(SessionProof(OLD, second_factor=False))
    sessions.strong["ada"] = frozenset({"second_factor", "passkey"})
    missing = await check.missing_step(caller)
    assert missing is not None and missing.steps == (ProofWay.PASSKEY, ProofWay.SECOND_FACTOR)
    # A kind no step here takes still rules a code out.
    sessions.strong["ada"] = frozenset({"webauthn"})
    assert await check.missing_step(caller) == AT_HOST


async def _manager(person_id: str = "ada") -> FakeStatementRecord:
    statements = FakeStatementRecord()
    await statements.change(operation_id="given", add=[Statement(
        Identity(person_id), Action.MANAGE_MEMBERS, UNIT, Effect.ALLOW, authored())])
    return statements


@pytest.mark.parametrize("holder", ["ada", "ada-before"])
async def test_a_code_is_never_the_proof_of_somebody_who_holds_a_management_action(
    holder: str,
) -> None:
    check, sessions, caller = await _world(
        SessionProof(RECENT, second_factor=False), statements=await _manager(holder),
        former="ada-before")
    assert await check.missing_step(caller) == AT_HOST
    await check.renew(caller, strong=False, proved_at=RECENT)
    assert await check.missing_step(caller) == AT_HOST
    sessions.strong["ada"] = frozenset({"passkey"})
    assert await check.needed("ada") == MissingProof(
        FreshProofStep.SECOND_FACTOR, (ProofWay.PASSKEY,))


async def test_when_management_actions_cannot_be_read_a_code_is_not_taken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statements = FakeStatementRecord()
    check, _, caller = await _world(
        SessionProof(RECENT, second_factor=False), statements=statements)

    async def _down() -> None:
        raise RuntimeError("down")

    monkeypatch.setattr(statements, "all_statements", _down)
    with pytest.raises(FreshProofUnavailableError):
        await check.missing_step(caller)


async def test_what_a_retired_identity_set_up_counts_neither_for_nor_against() -> None:
    check, sessions, caller = await _world(
        SessionProof(RECENT, second_factor=False), former="ada-before")
    # Never known to the sign-in service, as an id from a file is: it set up nothing.
    assert await check.missing_step(caller) is None
    sessions.admitted.add("ada-before")
    sessions.suspended.add("ada-before")
    assert await check.missing_step(caller) is None
    sessions.strong["ada-before"] = frozenset({"passkey"})
    assert await check.missing_step(caller) is None
    sessions.suspended.clear()  # not retired yet, so it still signs them in
    assert await check.needed("ada") == MissingProof(
        FreshProofStep.SECOND_FACTOR, (ProofWay.PASSKEY,))
    sessions.suspended.add("ada-before")
    sessions.strong["ada"] = frozenset({"second_factor"})
    assert await check.needed("ada") == BY_SECOND_FACTOR


async def test_no_code_is_named_where_the_door_takes_none() -> None:
    check, _, caller = await _world(SessionProof(OLD, second_factor=False), codes=False)
    assert await check.missing_step(caller) == MissingProof(FreshProofStep.SIGN_IN, ())


async def test_a_proof_given_again_is_fresh_in_its_own_session_until_its_window_ends() -> None:
    old = SessionProof(OLD, second_factor=False)
    check, sessions, caller = await _world(old)
    sessions.mint("token-two", PersonSession(
        "sess-two", "ada", OLD, NOW + timedelta(hours=1), ("code",), proofs=(old,)))
    until = await check.renew(caller, strong=False, proved_at=RECENT)
    assert RECENT < until < RECENT + WINDOW
    assert await check.missing_step(caller) is None
    elsewhere = Caller(CallerKind.PERSON, person_id="ada", session_id="sess-two")
    assert await check.missing_step(elsewhere) == BY_CODE

    sessions.strong["ada"] = frozenset({"second_factor"})  # a code never stands in for it
    assert await check.missing_step(caller) == BY_SECOND_FACTOR
    await check.renew(caller, strong=True, proved_at=RECENT)
    assert await check.missing_step(caller) is None
    await check.renew(caller, strong=True, proved_at=OLD)
    assert await check.missing_step(caller) == BY_SECOND_FACTOR


async def test_a_proof_dated_in_the_future_is_not_believed() -> None:
    check, _, caller = await _world(
        SessionProof(NOW + timedelta(minutes=1), second_factor=False))
    with pytest.raises(FreshProofUnavailableError):
        await check.missing_step(caller)
    check, _, caller = await _world(  # a few seconds of clock skew is still believed
        SessionProof(NOW + timedelta(seconds=2), second_factor=False))
    assert await check.missing_step(caller) is None


async def test_clock_skew_never_lengthens_the_window() -> None:
    # Dated inside the window by Kratos, but within the skew Kratos's clock may be ahead by.
    check, _, caller = await _world(
        SessionProof(NOW - WINDOW + timedelta(seconds=2), second_factor=False))
    assert await check.missing_step(caller) == BY_CODE


async def test_a_caller_without_a_session_has_no_proof_and_is_told_its_step() -> None:
    check, _, _ = await _world(SessionProof(RECENT, second_factor=True), second_factor=True)
    sessionless = Caller(CallerKind.PERSON, person_id="ada")
    assert await check.missing_step(sessionless) == BY_SECOND_FACTOR


async def test_an_authority_out_of_reach_or_an_ended_session_is_never_waived() -> None:
    check, sessions, caller = await _world(SessionProof(RECENT, second_factor=False))
    sessions.down = True
    with pytest.raises(FreshProofUnavailableError):
        await check.missing_step(caller)

    check, sessions, caller = await _world(SessionProof(RECENT, second_factor=False))
    sessions.end("sess-ada")
    with pytest.raises(FreshProofUnavailableError):
        await check.missing_step(caller)


@pytest.mark.parametrize("seconds", [0, 5])
def test_a_window_no_longer_than_the_clock_skew_is_refused(seconds: int) -> None:
    with pytest.raises(ValueError, match="clock skew"):
        FreshProof(
            bindings=FakeBindingStore(), sessions=FakeSessionAuthority(),
            statements=FakeStatementRecord(), window=timedelta(seconds=seconds))
