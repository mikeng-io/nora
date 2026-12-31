"""What the sign-in service alone held of people is taken into Nora's record, against Postgres."""

from __future__ import annotations

import copy
import importlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess, SocialPreferenceUnavailableError
from nora.domain.api import Caller, CallerKind
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    social_choice_id,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema_managed import MANAGED_OPERATION
from nora.infra.sql.schema_recognition import PERSON_CONSENT
from nora.people.adapters.person_facts import SqlChoiceRecord
from nora.people.app.person_facts import take_person_facts
from nora.people.app.social_choice import (
    TURN_OFF_SOCIAL_READING,
    TURN_ON_SOCIAL_READING,
    SocialChoiceOperations,
)
from nora.testing.managed import FakeTopologySource
from tests.fakes import FakeAdmissionKratos


class _SignIn(FakeAdmissionKratos):
    """The shared fake that notes whom it was asked about, and stops answering after `answers`."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []
        self.answers: int | None = None

    async def read(self, *, external_id: str) -> Any:
        self.asked.append(external_id)
        self.down = self.answers is not None and len(self.asked) > self.answers
        return await super().read(external_id=external_id)


@dataclass
class World:
    engine: AsyncEngine
    sign_in: _SignIn = field(default_factory=_SignIn)

    def __post_init__(self) -> None:
        self.bindings = SqlBindingStore(self.engine)
        self.access = IdentityAccess(
            bindings=self.bindings, authority=object(), topology=FakeTopologySource())

    async def person(
        self, name: str, *, called: str = "", held: dict[str, Any] | None = None,
        state: str = "active",
    ) -> None:
        """Somebody an older Nora registered: no choice here, and `held` at the sign-in service."""
        await self.bindings.register(
            person=ManagedPerson(name, PersonLifecycle.ACTIVE, display_name=called),
            account=ManagedAccount(
                str(uuid4()), name, "signal",
                frozenset({Identifier("signal", "uuid", str(uuid4()))}), AccountState.BOUND))
        await self.forget(name)
        if held is not None:
            self.sign_in.identities[name] = {
                "id": f"kratos-{name}", "state": state, "traits": held}

    async def forget(self, name: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                sa.delete(PERSON_CONSENT).where(PERSON_CONSENT.c.person_id == name))

    async def take(self) -> Outcome:
        return await take_person_facts(
            self.bindings, SqlChoiceRecord(self.engine), self.sign_in)

    async def chosen(self, *names: str) -> dict[str, bool]:
        return await self.bindings.social_choices(names)

    async def journaled(self, name: str, kind: str, *, minutes: int) -> None:
        """A choice that an older Nora wrote to the sign-in service, ended `minutes` from now."""
        operation = f"own:{name}:{uuid4()}"
        await self.bindings.record_operation(OperationRecord(
            operation, kind, OperationJournalState.COMPLETE, {}, snapshot={"actor": name},
            outcome="complete"))
        async with self.engine.begin() as conn:
            await conn.execute(sa.update(MANAGED_OPERATION).where(
                MANAGED_OPERATION.c.operation_id == operation,
            ).values(updated_at=sa.func.now() + sa.text(f"interval '{minutes} minutes'")))


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    try:
        yield World(engine)
    finally:
        await engine.dispose()


async def test_every_choice_is_taken_as_it_stands_and_the_service_is_left_as_it_was(
    world: World,
) -> None:
    await world.person("ada", held={"social": True})
    await world.person("bea", held={"social": False})
    await world.person("cy", held={"social": "yes"})
    await world.person("dee", held={"display_name": "Dee"})
    await world.person("eve")  # Nora alone knows her
    world.sign_in.identities["zoe"] = {  # and nobody here is this one
        "id": "kratos-zoe", "state": "active", "traits": {"social": True}}
    before = copy.deepcopy(world.sign_in.identities)
    with pytest.raises(SocialPreferenceUnavailableError):  # until then nobody's is a yes
        await world.access.social_off("ada")

    assert (await world.take()).status is OutcomeStatus.COMPLETE

    assert await world.chosen("ada", "bea", "cy", "dee", "eve", "zoe") == {
        "ada": True, "bea": False}
    assert await world.access.social_off_ids(("ada", "bea")) == {"bea"}
    for unknown in ("cy", "dee", "eve"):
        with pytest.raises(SocialPreferenceUnavailableError):
            await world.access.social_off(unknown)
    assert world.sign_in.identities == before


async def test_registering_somebody_again_never_makes_an_unknown_choice_a_yes(
    world: World,
) -> None:
    await world.person("ada", held={"social": False})
    again = await world.bindings.register(
        person=ManagedPerson("ada", PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            str(uuid4()), "ada", "signal",
            frozenset({Identifier("signal", "uuid", str(uuid4()))}), AccountState.BOUND))
    assert again.status is OutcomeStatus.COMPLETE
    assert await world.chosen("ada") == {}
    await world.take()
    assert await world.chosen("ada") == {"ada": False}


async def test_a_second_run_asks_only_about_whom_nothing_is_known(world: World) -> None:
    await world.person("ada", held={"social": True})
    await world.person("bea", held={})
    await world.take()
    world.sign_in.identities["ada"]["traits"]["social"] = False
    world.sign_in.asked.clear()

    assert (await world.take()).status is OutcomeStatus.COMPLETE
    assert world.sign_in.asked == ["bea"]
    assert await world.chosen("ada") == {"ada": True}, "her record is the only one that counts"


async def test_broken_off_half_way_it_goes_on_with_whoever_is_left(world: World) -> None:
    await world.person("ada", held={"social": True})
    await world.person("bea", held={"social": False}, state="inactive")
    await world.person("cy", held={"social": True})
    world.sign_in.answers = 1

    assert (await world.take()).status is OutcomeStatus.UNAVAILABLE
    assert world.sign_in.asked == ["ada", "bea"], "an outage is waited for once"
    assert await world.chosen("ada", "bea", "cy") == {"ada": True}
    with pytest.raises(SocialPreferenceUnavailableError):
        await world.access.social_off("bea")

    world.sign_in.answers = None
    world.sign_in.asked.clear()
    assert (await world.take()).status is OutcomeStatus.COMPLETE
    assert world.sign_in.asked == ["bea", "cy"]
    assert await world.chosen("ada", "bea", "cy") == {"ada": True, "bea": False, "cy": True}
    assert await world.bindings.person_lifecycle("bea") is PersonLifecycle.SUSPENDED


async def test_a_choice_that_was_not_kept_is_not_reported_as_taken(world: World) -> None:
    class Forgetful(SqlChoiceRecord):
        async def record(self, person_id: str, *, reading: bool, set_by: str | None) -> None:
            if person_id != "bea":
                await super().record(person_id, reading=reading, set_by=set_by)

    await world.person("ada", held={"social": True})
    await world.person("bea", held={"social": False})
    taken = await take_person_facts(world.bindings, Forgetful(world.engine), world.sign_in)
    assert (taken.status, taken.detail) == (
        OutcomeStatus.UNAVAILABLE, "person-facts-not-kept")


async def test_whoever_is_inactive_there_is_suspended_here_and_nobody_is_let_in(
    world: World,
) -> None:
    await world.person("ada", held={"social": True}, state="inactive")
    await world.person("bea", held={"social": True})
    await world.bindings.set_lifecycle(person_id="bea", lifecycle=PersonLifecycle.SUSPENDED)
    await world.person("cy", held={"social": True})
    await world.take()
    assert [await world.bindings.person_lifecycle(name) for name in ("ada", "bea", "cy")] == [
        PersonLifecycle.SUSPENDED, PersonLifecycle.SUSPENDED, PersonLifecycle.ACTIVE]


async def test_the_name_that_everybody_sees_wins_and_a_nameless_person_gets_the_other(
    world: World,
) -> None:
    await world.person("ada", called="Ada", held={"social": True, "display_name": "Ada Before"})
    await world.person("bea", held={"social": True, "display_name": "Bea"})
    await world.person("cy", called="Cy", held={"social": True, "display_name": " "})
    await world.take()
    people = [await world.bindings.person(name) for name in ("ada", "bea", "cy")]
    assert [person.display_name for person in people if person] == ["Ada", "Bea", "Cy"]


async def test_a_former_id_keeps_its_own_no(world: World) -> None:
    await world.person("ada", held={"social": True})
    await world.person("ada-before", held={
        "social": False, "display_name": "Not Her"}, state="inactive")
    await world.bindings.consolidate(survivor="ada", former="ada-before")
    await world.take()
    assert await world.access.social_off_ids(("ada",)) == {"ada", "ada-before"}
    person = await world.bindings.person("ada")
    assert person is not None
    assert (person.lifecycle, person.display_name) == (PersonLifecycle.ACTIVE, "")


@pytest.mark.parametrize("chose", [True, False])
async def test_a_former_id_the_service_never_held_is_a_yes_only_where_she_chose_it(
    world: World, chose: bool,
) -> None:
    await world.person("ada", held={"social": True})
    await world.bindings.add_alias(former_id="ada-imported", person_id="ada")
    if chose:
        await world.bindings.record_operation(OperationRecord(
            social_choice_id("ada"), TURN_ON_SOCIAL_READING, OperationJournalState.COMPLETE, {}))
    assert (await world.take()).status is OutcomeStatus.COMPLETE
    if chose:
        assert await world.access.social_off("ada") is False
    else:
        with pytest.raises(SocialPreferenceUnavailableError):
            await world.access.social_off("ada")


async def test_what_somebody_chose_meanwhile_is_not_taken_back(world: World) -> None:
    await world.person("ada", held={"social": True})

    class Meanwhile(_SignIn):
        async def read(self, *, external_id: str) -> Any:
            await world.bindings.set_social(("ada",), reading=False, set_by="ada")
            return await super().read(external_id=external_id)

    asked = Meanwhile()
    asked.identities = world.sign_in.identities
    world.sign_in = asked
    assert (await world.take()).status is OutcomeStatus.COMPLETE
    assert await world.chosen("ada") == {"ada": False}


async def test_a_choice_that_an_older_nora_took_since_is_brought_in_at_the_next_start(
    world: World,
) -> None:
    for name in ("ada", "bea", "cy"):
        await world.person(name, held={"social": True})
    await world.take()
    await world.journaled("ada", TURN_ON_SOCIAL_READING, minutes=1)
    await world.journaled("ada", TURN_OFF_SOCIAL_READING, minutes=2)
    await world.journaled("bea", TURN_OFF_SOCIAL_READING, minutes=-60)  # before it was taken
    assert (await world.take()).status is OutcomeStatus.COMPLETE
    assert await world.chosen("ada", "bea", "cy") == {"ada": False, "bea": True, "cy": True}


async def test_a_no_outlives_the_way_to_the_version_before_and_back(world: World) -> None:
    await world.person("ada", held={"social": True})
    await world.take()
    await world.bindings.set_social(("ada",), reading=False, set_by="ada")
    step = importlib.import_module("nora.infra.sql.migrations.versions.0249_social_choice")

    def there_and_back(conn: sa.Connection) -> None:
        with Operations.context(MigrationContext.configure(conn)):
            step.downgrade()
            step.upgrade()

    async with world.engine.begin() as conn:
        await conn.run_sync(there_and_back)
    await world.take()
    assert await world.chosen("ada") == {"ada": False}


async def test_a_no_that_came_with_a_link_outlives_an_earlier_yes_of_the_survivors(
    world: World,
) -> None:
    """The journal of this Nora's own choices says nothing new at her next start."""
    for name in ("ada", "bea"):
        await world.person(name, held={"social": True})
    await world.take()
    choice = SocialChoiceOperations(
        bindings=world.bindings, social_off=world.access.social_off)
    for name, kind in (("bea", TURN_OFF_SOCIAL_READING), ("ada", TURN_OFF_SOCIAL_READING),
                       ("ada", TURN_ON_SOCIAL_READING)):
        done = await choice.submit(
            Caller(kind=CallerKind.PERSON, person_id=name), kind=kind, operation_id=uuid4())
        assert done.outcome.value == "complete"
    await world.bindings.consolidate(survivor="ada", former="bea")
    await world.take()
    assert await world.chosen("ada", "bea") == {"ada": True, "bea": False}
    assert await world.access.social_off("ada") is True
