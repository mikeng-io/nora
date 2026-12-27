"""What is on record and what is answered from: whatever stops in between, whoever goes on and
whichever process is asked, nobody is let in by a tree that is no longer so."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.config_reload import LivePolicy
from nora.domain.access_contract import ANYONE, Action, Effect, Identity, ResourceKind
from nora.domain.api import Caller, CallerKind
from nora.domain.managed import AccessQuestion, OutcomeStatus, Verdict
from nora.domain.management import (
    AccessChange,
    Actor,
    ActorKind,
    Operation,
    Target,
    TargetKind,
)
from nora.people import ManagedServices
from nora.people.app import managed_authority
from nora.people.app.management_reach import read_reach, resource_id, scope_of
from tests.infra.registry_desk import (
    CLUB_SERVER,
    CLUBS,
    DESK_ROOM,
    HOME,
    LAB_SERVER,
    LABS,
    MATCH,
    NEW_GROUP,
    Desk,
    allow,
    open_desk,
    process,
    said,
)

DONE = ("complete", None)
WHERE = "whatsapp", "120360000000000001@g.us"


@pytest.fixture
async def desk(clean_pg_url, tmp_path, aiohttp_client):
    async with open_desk(clean_pg_url, tmp_path, aiohttp_client) as held:
        # In the old group `desker` may speak in the room and in the new one `granter`, and nobody
        # may because anyone does.
        await held.services.statements.change(
            release=[one for one in await held.services.statements.all_statements()
                     if one.subject is ANYONE and one.resource == MATCH], operation_id="listed")
        await held.give(allow("desker", Action.SPEAK, CLUBS), allow("granter", Action.SPEAK, LABS))
        yield held


def _process(desk: Desk) -> tuple[ManagedServices, LivePolicy]:
    """Another process over the same stores, or this one started anew: its policy is its own."""
    held = LivePolicy(desk.file)
    return process(desk.engine, held, desk.grants, desk.identities, desk.lists), held


async def _may(services: ManagedServices, person: str) -> Verdict:
    scope = scope_of(MATCH)
    assert scope is not None
    answer, = await services.authority.check_many((AccessQuestion(scope, person, Action.SPEAK),))
    return answer.verdict


async def _move(desk: Desk) -> tuple[str, str | None]:
    return said(await desk.ask("top", "move_resource", subject=MATCH, unit=LABS, confirmed=True))


def _tree(policy: LivePolicy) -> set[tuple[object, object]]:
    """What the policy itself registers, each with what it lies in, and who takes new channels."""
    return {(one.address, one.parent) for one in policy.registry.registered()
            if not one.retired and one.address.kind is not ResourceKind.DIRECT_ROOM
            } | {("new channels", key) for key in policy.current._by_guild}


@pytest.mark.parametrize(("kind", "told"), [
    ("add_unit", {"name": "New"}),
    ("add_room", {"platform": "discord", "unit": CLUBS, "name": "Den",
                  "native_id": "100000000000000100/100000000000008888"}),
    ("add_room", {"platform": "whatsapp", "native_id": NEW_GROUP, "unit": CLUBS}),
    ("add_space", {"platform": "discord", "native_id": "100000000000000300", "unit": CLUBS}),
    ("change_resource", {"subject": CLUBS, "set": {"name": "Other"}}),
    ("change_resource", {"subject": MATCH, "set": {"name": "Other", "tools": ["maps"]}}),
    ("change_resource", {"subject": CLUB_SERVER, "set": {"takes_new_channels": False}}),
    ("change_resource", {"subject": CLUB_SERVER, "set": {"ambient": True}}),
    ("move_resource", {"subject": MATCH, "unit": LABS}),
    ("move_resource", {"subject": CLUB_SERVER, "unit": LABS}),
    ("remove_resource", {"subject": MATCH}),
    ("remove_resource", {"subject": LAB_SERVER}),
    ("remove_resource", {"subject": "a new unit"}),
    ("restore_resource", {"subject": "a removed channel"}),
])
async def test_whatever_gives_anybody_less_blocks_until_it_is_published(desk, kind, told):
    told = dict(told)
    if told.get("subject") == "a new unit":
        told["subject"] = (await desk.ask("top", "add_unit", name="Short"))["payload"]["subject"]
        told["revision"] = (await desk.shown("top", told["subject"]))["revision"]
    if told.get("subject") == "a removed channel":
        told["subject"] = DESK_ROOM
        await desk.ask("top", "remove_resource", subject=DESK_ROOM, confirmed=True)
    if told.get("platform") == "discord" and kind == "add_room":
        await desk.ask("top", "change_resource", subject=CLUB_SERVER, set={
            "takes_new_channels": False})
    before = _tree(desk.policy)
    desk.grants.away = True
    answer = await desk.ask("top", kind, confirmed=True, **told)
    after = _tree(desk.policy)
    blocked = await desk.services.statements.blocked_subjects()
    assert blocked == ({ANYONE} if before - after else set())
    assert said(answer) == (("incomplete", None) if before != after else DONE)
    desk.grants.away = False
    await desk.services.reconcile()
    assert not await desk.services.statements.blocked_subjects()
    assert not await desk.services.bindings.incomplete_operations()


async def _stopped(*_: object, **__: object) -> None:
    raise RuntimeError("stopped here")


def _stop(desk: Desk, monkeypatch: pytest.MonkeyPatch, after: str) -> None:
    """Have the process that makes the change stop after this step: what follows never runs."""
    services = desk.services
    if after == "commit":
        monkeypatch.setattr(services.authority, "publish", _stopped)
    elif after == "publish":
        monkeypatch.setattr(services.statements, "clear_blocks", _stopped)
    elif after == "clear":
        monkeypatch.setattr(managed_authority, "finish_published", _stopped)
    else:  # in force and closed; what is lost is the answer to whoever asked
        in_force = services.registry_changes.in_force

        async def lost(key: str) -> None:
            await in_force(key)
            await _stopped()

        object.__setattr__(services.registry_changes, "in_force", lost)


@pytest.mark.parametrize("after", ["commit", "publish", "clear", "finish"])
async def test_where_it_stops_the_regular_pass_goes_on_and_nobody_is_answered_wrongly(
    desk, monkeypatch, after,
):
    beside, held = _process(desk)
    assert await _may(beside, "desker") is Verdict.ALLOWED
    assert await _may(beside, "granter") is Verdict.DENIED
    _stop(desk, monkeypatch, after)
    outcome, _ = await _move(desk)
    assert outcome == ("complete" if after == "finish" else "incomplete")

    fresh, anew = _process(desk)
    for services, policy in ((beside, held), (fresh, anew)):
        old, new = await _may(services, "desker"), await _may(services, "granter")
        if after in ("commit", "publish"):
            assert {old, new} == {Verdict.UNAVAILABLE}
        else:
            assert (old, new) == (Verdict.DENIED, Verdict.ALLOWED)
        # Whatever it answers, it has the room where the record has it.
        assert policy.conversation(*WHERE).unit == "lab-9"
    monkeypatch.undo()
    await fresh.reconcile()
    assert not await fresh.bindings.incomplete_operations()
    assert not await fresh.statements.blocked_subjects()
    for services in (beside, fresh):
        assert (await _may(services, "desker"), await _may(services, "granter")) == (
            Verdict.DENIED, Verdict.ALLOWED)


async def test_a_process_with_the_old_tree_publishes_the_one_on_record(desk, monkeypatch):
    beside, held = _process(desk)
    monkeypatch.setattr(desk.services.authority, "publish", _stopped)
    await desk.ask("top", "remove_resource", subject=MATCH, confirmed=True)
    assert held.conversation(*WHERE) is not None  # it has not looked since
    await beside.reconcile()
    assert held.conversation(*WHERE) is None
    assert MATCH not in {one.address for one in desk.grants.published.registered()}
    assert await _may(beside, "desker") is Verdict.UNKNOWN_SCOPE
    assert not await beside.statements.blocked_subjects()


async def test_a_publish_clears_no_block_that_was_set_after_it_read(desk):
    """Two changes at once, one of them a grant that takes something away."""
    reading, go_on = asyncio.Event(), asyncio.Event()

    async def pause() -> None:
        if not reading.is_set():
            reading.set()
            await go_on.wait()
            desk.grants.while_written = _then_away

    async def _then_away() -> None:
        desk.grants.away = True

    desk.grants.while_written = pause
    moving = asyncio.create_task(_move(desk))
    await reading.wait()
    denied = asyncio.create_task(desk.services.authority.apply(Operation(
        operation_id=str(uuid4()), kind="grant_access",
        actor=Actor(ActorKind.OPERATOR, person_id="top", scope=scope_of(HOME)),
        target=Target(TargetKind.SCOPE, scope=scope_of(LABS)),
        payload=AccessChange(subject=Identity("granter"), actions=frozenset({Action.SPEAK}),
                             effect=Effect.DENY),
        observed_revisions={"authority": "unversioned"})))
    await asyncio.sleep(0.2)
    # Nothing of it is on record while the other one is being published.
    assert await desk.services.statements.blocked_subjects() == {ANYONE} and not denied.done()
    go_on.set()
    assert await moving == DONE
    assert (await denied).status is not OutcomeStatus.COMPLETE
    assert await desk.services.statements.blocked_subjects() == {Identity("granter")}
    assert await _may(desk.services, "granter") is Verdict.UNAVAILABLE
    desk.grants.while_written, desk.grants.away = None, False
    await desk.services.reconcile()
    assert await _may(desk.services, "granter") is Verdict.DENIED


async def test_a_tree_that_moves_while_it_is_asked_is_asked_once_more_and_no_more(desk):
    beside, held = _process(desk)
    await _may(beside, "granter")
    desk.grants.asked = 0

    async def moves() -> None:
        desk.grants.while_asked = None
        assert await _move(desk) == DONE
        await beside.topology.refresh()  # as another check of the same process does meanwhile
        desk.grants.asked = 0  # what the change itself asked

    desk.grants.while_asked = moves
    assert await _may(beside, "granter") is Verdict.ALLOWED
    assert held.conversation(*WHERE).unit == "lab-9" and desk.grants.asked == 1

    async def always() -> None:
        async with desk.engine.begin() as conn:
            await conn.execute(sa.text(
                "UPDATE resource SET operation_id = :other WHERE kind = 'instance'"),
                {"other": await _an_operation(conn)})

    desk.grants.asked, desk.grants.while_asked = 0, always
    assert await _may(beside, "granter") is Verdict.UNAVAILABLE
    assert desk.grants.asked == 2


async def _an_operation(conn: Any) -> str:
    return await conn.scalar(sa.text(
        "INSERT INTO managed_operation (operation_id, kind, state) "
        "VALUES (gen_random_uuid()::text, 'test', 'complete') RETURNING operation_id"))


@pytest.mark.parametrize("by_rows", [False, True])
async def test_only_with_the_rooms_on_record_does_a_check_read_the_revision(
    clean_pg_url, tmp_path, aiohttp_client, by_rows,
):
    async with open_desk(clean_pg_url, tmp_path, aiohttp_client, by_rows=by_rows) as desk:
        await _may(desk.services, "ada")
        seen: list[str] = []

        def count(_c: object, _k: object, text: str, *_: object) -> None:
            seen.append(text)
        sa.event.listen(desk.engine.sync_engine, "before_cursor_execute", count)
        await _may(desk.services, "ada")
        revisions = [text for text in seen if "FROM resource" in text]
        assert len(revisions) == (2 if by_rows else 0)
        seen.clear()
        await desk.services.authority.publish()
        registry = [text for text in seen if any(
            name in text for name in ("FROM resource", "FROM unit", "managed_operation"))]
        assert bool(registry) is by_rows
        # A pass where nothing changed builds no policy again.
        assert not [text for text in seen if "FROM unit" in text]


async def test_what_is_described_and_what_is_answered_are_of_one_tree(desk):
    """`resources` tells where each place lies and what the caller may do there."""
    async def reach_moves() -> None:
        desk.grants.while_asked = None
        assert await _move(desk) == DONE

    beside, _ = _process(desk)
    caller = Caller(CallerKind.PERSON, "top")
    desk.grants.while_asked = reach_moves
    outcome, reach = await read_reach(
        caller, topology=beside.topology, authority=beside.authority)
    assert outcome.status is OutcomeStatus.UNAVAILABLE and reach is None
    _, reach = await read_reach(caller, topology=beside.topology, authority=beside.authority)
    room, = (item for item in reach.resources if item.address == MATCH)
    assert room.parent == resource_id(LABS)
