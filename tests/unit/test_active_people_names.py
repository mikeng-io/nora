"""The name an answer of the graph gives a person: their own, null without one, and never their id
in its place."""

from __future__ import annotations

from nora.domain.managed import (
    AccountState,
    Identifier,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
)
from nora.memory.app.api_reads import ActivePerson, ReleaseGuard, now_utc
from nora.testing.managed import FakeBindingStore


async def test_somebody_without_a_name_has_none_and_one_the_screen_stops_is_left_out():
    bindings = FakeBindingStore()
    for person, name in (("ada", "Ada"), ("ben", ""), ("cleo", "made-up secret")):
        await bindings.register(
            person=ManagedPerson(person_id=person, lifecycle=PersonLifecycle.ACTIVE,
                                 display_name=name),
            account=ManagedAccount(f"acct-{person}", person, "signal",
                                   frozenset({Identifier("signal", "uuid", f"u-{person}")}),
                                   AccountState.BOUND))
    guard = ReleaseGuard(source="fixture", bindings=bindings, clock=now_utc,
                         screen=lambda text: "stopped" if "secret" in text else None)

    assert await guard.active_people(("ada", "ben", "cleo", "nobody")) == {
        "ada": ActivePerson("ada", "Ada"), "ben": ActivePerson("ben", None)}
