"""Members included until they say no: who is learned without having answered, what a no does, and
that nothing brings somebody back who said it. Every face is generated."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.api import recognition as wired_recognition
from nora.app.composition_recognition import recognition_erasers
from nora.config import RecognitionConfig
from nora.domain.api import Caller, CallerKind, OperationOutcome
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    IdentifierConflictError,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema import PERSON_CONSENT
from nora.infra.sql.schema_managed import MANAGED_ALIAS, MANAGED_PERSON
from nora.media.domain.recognition import PersonStanding
from nora.people import RecognitionOperations, answered
from tests.infra.recognition_world import FRIENDS, World, learn_here
from tests.infra.test_recognition_learning import _loop

People = Collection[tuple[str, ...]]
ADA = ("ada", "ada-old")

NAMING = RecognitionConfig(enabled=True)


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_sql_engine(clean_pg_url)
    yield engine
    await engine.dispose()


def _world(engine: AsyncEngine, *, without: str = "") -> World:
    """A world whose members are included, but for the one a room open to anyone lists."""
    async def let_in(people: People, unit: str | None) -> People:
        return [ids for ids in people if ids[0] != without]

    return World(engine, included=let_in)


async def _friends(world: World) -> None:
    await world.post("held", "cy", world.picture("ada", "bea"))
    await world.perception().tick()
    await world.history("ada", "bea", "cy")


async def _run(world: World) -> set[str]:
    """One learning run, and whose posts it weighed."""
    weighed: set[str] = set()

    async def _learner(faces: Any, settings: Any, **evidence: Any) -> Any:
        weighed.update(face.poster for face in faces)
        return await learn_here(faces, settings, **evidence)

    assert await world.learning(_learner).run(FRIENDS) == "complete"
    return weighed


async def test_a_member_is_included_until_they_say_no_and_stays_out_after_it(
    engine: AsyncEngine,
) -> None:
    world = _world(engine)
    await _friends(world)
    assert await _run(world) == {"ada", "bea", "cy"}
    assert await world.held() == {"ada": 14, "bea": 14, "cy": 14}
    assert await world.sighted("held") == ["ada", "bea"]

    await world.choices.turn_off(("bea",), set_by="bea", erasers=recognition_erasers())
    assert await world.held() == {"ada": 14, "cy": 14}
    assert await world.sighted("held") == ["ada"], "at once, before any run"

    again = _world(engine)  # Started anew over what is stored.
    again.finder, again.blobs, again.album = world.finder, world.blobs, world.album
    assert await _run(again) == {"ada", "cy"}
    await again.post("arriving", "ada", again.picture("ada", "bea"))
    await again.perception().tick()
    assert await again.held() == {"ada": 14, "cy": 14}
    assert await again.sighted("arriving") == ["ada"]


async def test_whoever_is_on_no_closed_list_is_asked_first_like_anybody(
    engine: AsyncEngine,
) -> None:
    world = _world(engine, without="bea")
    await _friends(world)
    assert await _run(world) == {"ada", "cy"}
    assert await world.held() == {"ada": 14, "cy": 14}
    assert await world.sighted("held") == ["ada"]

    await world.choices.turn_on(("bea",), set_by="bea")
    assert await _run(world) == {"ada", "bea", "cy"}


@pytest.mark.parametrize(("stored", "nameable"), [
    ([], True),
    ([("ada", "on", "ada")], True),
    ([("ada", "on", "bea")], True),
    ([("bea", "off", "bea")], True),
    ([("ada", "off", "ada")], False),
    ([("ada-old", "off", "ada-old")], False),
    ([("ada", "on", "ada"), ("ada-old", "off", "ada-old")], False),
    ([("ada", "off", "operator")], False),
])
async def test_any_no_under_any_id_is_stronger_than_being_included(
    engine: AsyncEngine, stored: list[tuple[str, str, str]], nameable: bool,
) -> None:
    world = _world(engine)
    await world.history("cy")
    await _run(world)
    [face, *_] = [ref.face for ref in await world.references.held(FRIENDS)]

    async def _ids(person_id: str) -> tuple[str, ...]:
        return ADA if person_id in ADA else (person_id,)

    world.access.identity_ids = _ids  # type: ignore[method-assign]
    async with engine.begin() as conn:
        for person, state, set_by in stored:
            await conn.execute(sa.insert(PERSON_CONSENT).values(
                person_id=person, consent="recognition", state=state, set_by=set_by))
    [found] = (await world.references.standings(FRIENDS, {"ada"})).values()
    assert found == PersonStanding(ADA, "nameable" if nameable else "off")
    assert await world.references.replace(FRIENDS, "ada", [face]) == int(nameable)


async def test_an_unlinked_account_comes_back_only_as_whoever_said_no(
    engine: AsyncEngine,
) -> None:
    """It stays theirs for good, so nobody registers it as somebody who never answered."""
    bindings, world = SqlBindingStore(engine=engine), _world(engine)
    phone = Identifier("signal", "phone", "+85200000001")

    account = str(uuid4())

    async def _register(person: str, account: str) -> None:
        await bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE),
            account=ManagedAccount(
                account, person, "signal", frozenset({phone}), AccountState.BOUND))

    await _register("bea", account)
    await world.choices.turn_off(("bea",), set_by="bea", erasers=recognition_erasers())
    await bindings.revoke_binding(account=phone)
    assert await bindings.resolve("signal", phone.value) is None

    with pytest.raises(IdentifierConflictError):
        await _register("somebody-new", str(uuid4()))
    await _register("bea", account)
    back = await bindings.resolve("signal", phone.value)
    assert back is not None and back.person_id == "bea"
    ids = await bindings.identity_ids("bea")
    assert ids and answered(await world.choices.choices(ids), ids) == "off"


async def test_an_id_linked_later_that_said_no_takes_what_was_learned_without_an_answer(
    engine: AsyncEngine,
) -> None:
    world = _world(engine)
    await world.learned("ada", "bea")
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PERSON_CONSENT).values(
            person_id="ada-old", consent="recognition", state="off", set_by="ada-old"))

    async def _ids(person_id: str) -> tuple[str, ...]:
        return ADA if person_id in ADA else (person_id,)

    world.access.identity_ids = _ids  # type: ignore[method-assign]
    await world.learning().forget(FRIENDS)
    assert await world.held() == {"bea": 14}


async def test_a_member_who_leaves_is_erased_there_and_learned_no_more(
    engine: AsyncEngine,
) -> None:
    world = _world(engine)
    await world.learned("ada", "bea")
    units = world.access.member_units

    async def _without_bea(person_id: str) -> tuple[str, ...]:
        return () if person_id == "bea" else await units(person_id)

    world.access.member_units = _without_bea  # type: ignore[method-assign]
    await world.learning().forget(FRIENDS)
    assert await world.held() == {"ada": 14}
    assert await _run(world) == {"ada"}


async def test_when_members_are_asked_again_whoever_never_answered_is_erased(
    engine: AsyncEngine,
) -> None:
    world = _world(engine)
    await _friends(world)
    await _run(world)
    await world.choices.turn_on(("ada",), set_by="ada")

    world.included = None
    await world.learning().forget(FRIENDS)

    assert await world.held() == {"ada": 14}
    assert await world.sighted("held") == ["ada"]


async def test_when_membership_cannot_be_read_a_run_changes_nothing_and_nobody_is_named(
    engine: AsyncEngine,
) -> None:
    world = _world(engine)
    await _friends(world)
    await _run(world)
    before = await world.held()

    async def _down(people: People, unit: str | None) -> People:
        raise RuntimeError("generated")

    world.included = _down
    await world.post("arriving", "ada", world.picture("ada"))
    await world.perception().tick()
    assert await world.learning().run(FRIENDS) != "complete"
    assert await world.held() == before
    assert await world.sighted("arriving") == []
    assert await world.looks("arriving") == ["unavailable"], "an outage is not nobody"


async def test_one_who_cannot_be_read_is_not_erased_and_leaves_the_others_their_names(
    engine: AsyncEngine,
) -> None:
    world = _world(engine)
    await world.learned("ada", "bea")

    async def _not_bea(people: People, unit: str | None) -> People:
        if ("bea",) in people:
            raise RuntimeError("generated")
        return people

    world.included = _not_bea
    assert {person: found.standing for person, found in (
        await world.references.standings(FRIENDS, {"ada", "bea"})).items()} == {
        "ada": "nameable", "bea": "unreadable"}
    await world.learning().forget(FRIENDS)
    assert await world.held() == {"ada": 14, "bea": 14}
    await world.post("arriving", "cy", world.picture("ada", "bea"))
    await world.perception().tick()
    assert await world.sighted("arriving") == ["ada"]

    await world.choices.turn_off(("bea",), set_by="bea", erasers=recognition_erasers())
    [bea] = (await world.references.standings(FRIENDS, {"bea"})).values()
    assert bea.standing == "off", "a no needs nothing else to be read"


async def test_what_is_known_to_be_off_is_erased_whoever_else_cannot_be_read(
    engine: AsyncEngine,
) -> None:
    world = _world(engine)
    await world.learned("ada", "bea")

    async def _ada_is_out_and_bea_unread(people: People, unit: str | None) -> People:
        if ("bea",) in people:
            raise RuntimeError("generated")
        return ()

    world.included = _ada_is_out_and_bea_unread
    await _loop(world).tick()
    assert await world.held() == {"bea": 14}


def _caller(*, session: bool = True) -> Caller:
    return Caller(kind=CallerKind.PERSON, person_id="ada", **(
        {"session_id": "session"} if session else {"client_sign_in_id": "client"}))


async def test_they_are_told_once_on_every_device_and_can_turn_it_off_there(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(MANAGED_PERSON).values(person_id="ada"))
        await conn.execute(sa.insert(MANAGED_ALIAS).values(
            former_person_id="ada-old", person_id="ada"))

    async def let_in(people: People, unit: str | None) -> People:
        assert unit is None, "their own state is about any unit"
        return people

    operations = wired_recognition(
        engine=engine, bindings=SqlBindingStore(engine), settings=NAMING, included=let_in)

    async def own() -> tuple[str, bool]:
        found = await operations.own("ada")
        assert found is not None
        return found.state, found.told

    async def say(kind: str, caller: Caller) -> OperationOutcome:
        return (await operations.submit(caller, kind=kind, operation_id=uuid4())).outcome

    assert await own() == ("included", False)
    client = _caller(session=False)
    assert await say("acknowledge_recognition", client) is OperationOutcome.UNAVAILABLE
    assert await own() == ("included", False), "a client acting for them was told, not they"
    assert await say("acknowledge_recognition", _caller()) is OperationOutcome.COMPLETE
    assert await say("acknowledge_recognition", _caller()) is OperationOutcome.COMPLETE
    assert await own() == ("included", True)
    assert await say("turn_off_recognition", _caller()) is OperationOutcome.COMPLETE
    assert await own() == ("off", True)


@pytest.mark.parametrize("closed", [("friends", "family"), ("friends",)])
async def test_somebody_also_in_an_open_unit_reads_that_it_is_not_so_everywhere(
    engine: AsyncEngine, closed: tuple[str, ...],
) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(MANAGED_PERSON).values(person_id="ada"))

    async def let_in(people: People, unit: str | None) -> People:
        return people if unit is None or unit in closed else ()

    async def units_of(person_id: str) -> tuple[str, ...]:
        return "friends", "family"

    operations = wired_recognition(engine=engine, bindings=SqlBindingStore(engine), settings=NAMING,
                                   included=let_in, units_of=units_of)
    found = await operations.own("ada")
    assert found is not None
    assert (found.state, found.everywhere) == ("included", len(closed) == 2)
    await operations.submit(_caller(), kind="turn_on_recognition", operation_id=uuid4())
    found = await operations.own("ada")
    assert found is not None and (found.state, found.everywhere) == ("on", True)


async def test_being_told_is_no_answer(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(MANAGED_PERSON).values(person_id="ada"))
    operations = wired_recognition(engine=engine, bindings=SqlBindingStore(engine), settings=NAMING)
    await operations.submit(_caller(), kind="acknowledge_recognition", operation_id=uuid4())
    found = await operations.own("ada")
    assert found is not None and found.state == "unanswered"
    async with engine.connect() as conn:
        assert (await conn.execute(sa.select(PERSON_CONSENT))).all() == []


@pytest.mark.parametrize("state", ["included", "on"])
async def test_being_named_in_rooms_pictures_too_is_told_once_more_even_after_a_yes(
    engine: AsyncEngine, state: str,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(MANAGED_PERSON).values(person_id="ada"))

    async def everybody(people: People, unit: str | None) -> People:
        return people

    def operations(**more: bool) -> RecognitionOperations:
        return wired_recognition(
            engine=engine, bindings=SqlBindingStore(engine), included=everybody,
            settings=RecognitionConfig(enabled=True, **more))

    async def own(**more: bool) -> tuple[str, bool, bool]:
        found = await operations(**more).own("ada")
        assert found is not None
        return found.state, found.told, found.group_pictures

    async def say(kind: str, **more: bool) -> None:
        await operations(**more).submit(_caller(), kind=kind, operation_id=uuid4())

    await say("acknowledge_recognition" if state == "included" else "turn_on_recognition")
    assert await own() == (state, True, False)
    assert await own(group_pictures=True) == (state, False, True)
    await say("acknowledge_recognition", group_pictures=True)
    assert await own(group_pictures=True) == (state, True, True)


async def test_a_yes_given_where_rooms_pictures_are_named_covers_them(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(MANAGED_PERSON).values(person_id="ada"))
    operations = wired_recognition(
        engine=engine, bindings=SqlBindingStore(engine),
        settings=RecognitionConfig(enabled=True, group_pictures=True))
    await operations.submit(_caller(), kind="turn_on_recognition", operation_id=uuid4())
    found = await operations.own("ada")
    assert found is not None and (found.state, found.told) == ("on", True)
