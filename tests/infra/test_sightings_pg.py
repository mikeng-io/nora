"""Sightings as claims: each limit of the item with the read that would leak it, off and removal
against naming on two real connections, and what never becomes part of a profile."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.composition_recognition import recognition_erasers
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.memory import wire
from nora.memory.adapters.subject_claims import readable_claims
from nora.memory.domain.admission import Refusal, decide_admission
from nora.memory.domain.admission_proposals import CreateClaim, ResolvedReferences, Scope
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.builders import HONG_KONG
from tests.infra.recognition_world import FAMILY, FRIENDS, World, learn_here, refuse, remove
from tests.infra.test_act_envelope import PASS


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    try:
        yield await World.agreed(engine)
    finally:
        await engine.dispose()


async def _dinner(world: World) -> str:
    """Ada's post showing Bea, named in the unit; its graph id."""
    await world.learned("ada", "bea")
    await world.post("dinner", "ada", world.picture("bea"))
    await world.perception().tick()
    assert await world.sighted("dinner") == ["bea"]
    return await world.graph_id("dinner")


async def _claim(world: World, item_id: str = "dinner", unit: str = FRIENDS) -> Any:
    """The item's one sighting row, whatever became of it."""
    async with world.engine.connect() as conn:
        rows = (await conn.execute(sa.text(
            "SELECT c.* FROM claim c JOIN edge e ON e.unit = c.unit AND e.src_id = c.id "
            "AND e.type = 'cites' WHERE c.part = 'sighting' AND e.dst_id = :item"),
            {"item": await world.graph_id(item_id, unit)})).mappings().all()
    [row] = rows
    return row


async def _reads(
    world: World, item: str, claim: str, *, at: datetime | None = None,
) -> set[str]:
    """Which reads show Bea in the post: the claim's id, beside the item, the claim's words."""
    now = await world.clock()
    retrieval = wire.retrieval(
        world.engine, world.access, world.lineage(), FakeQueryEmbedder(), None, zone=HONG_KONG)
    bounds = declaration("wake").bounds(at or now, clock=at)
    shown = set()

    async def read(name: str, anchors: RetrievalAnchors) -> None:
        if name == "search":
            result = await retrieval.search(
                world.reading(), anchors, bounds, concerns=frozenset(), as_of=None,
                already_shown=frozenset(), now=now)
        else:
            result = await retrieval.retrieve(world.reading(), anchors, bounds)
        for row in result.rows:
            if row.graph_id == claim or (
                    row.graph_id == item and "bea" in (row.content or {}).get("sighted", ())):
                shown.add(name)

    await read("id", RetrievalAnchors(graph_ids=(claim,)))
    await read("item", RetrievalAnchors(graph_ids=(item,)))
    if at is None:
        await read("search", RetrievalAnchors(exact_terms=("Nora recognised bea",)))
    return shown


async def _gone(world: World) -> None:
    await world.store.record_state(network="instagram", item_id="dinner", state="gone")


async def _expired(world: World) -> None:
    async with world.engine.begin() as conn:
        await tombstone_items(conn, SOCIAL_ITEM, SOCIAL_ITEM.c.item_id == "dinner")


def _intake(world: World) -> Any:
    return wire.memory_intake(world.engine, zone=HONG_KONG)


async def _item_forgotten(world: World) -> None:
    await _intake(world).forget(
        unit=FRIENDS, author="ada", targets=(await world.graph_id("dinner"),),
        at=await world.clock())


async def _sighting_forgotten(world: World) -> None:
    await _intake(world).forget(
        unit=FRIENDS, author="bea", targets=((await _claim(world))["id"],),
        at=await world.clock())


async def _poster_opted_out(world: World) -> None:
    persons = replace(world.persons, _social_off=frozenset({"ada"}))
    world.access = type(world.access)(file_persons=persons, file_policy=world.policy)


async def _off(world: World, person: str = "bea") -> None:
    await world.choices.turn_off((person,), set_by=person, erasers=recognition_erasers())


@pytest.mark.parametrize("end", [
    _gone, _expired, _item_forgotten, _sighting_forgotten, _poster_opted_out, _off,
])
async def test_a_sighting_is_gone_from_every_read_with_what_ends_it(
    world: World, end: Callable[[World], Awaitable[None]],
) -> None:
    item = await _dinner(world)
    claim, named_by = (await _claim(world))["id"], await world.clock()
    assert await _reads(world, item, claim) == {"id", "item", "search"}, "each would show it"
    await end(world)
    assert await _reads(world, item, claim) == set()
    assert await _reads(world, item, claim, at=named_by) == set(), "nor at an earlier moment"


async def test_a_sighting_inherits_its_items_exposure_and_origin(world: World) -> None:
    item = await _dinner(world)
    claim = await _claim(world)
    async with world.engine.connect() as conn:
        source = (await conn.execute(sa.select(
            SOCIAL_ITEM.c.exposure, SOCIAL_ITEM.c.origin_room).where(
            SOCIAL_ITEM.c.graph_id == item))).one()
    assert (claim["exposure"], claim["origin_room"]) == tuple(source)
    assert claim["lineage"], "a read judges it by where its item came from"
    assert (claim["basis"], claim["reasoning"], list(claim["identities"])) == (
        "inferred", "abduced", ["bea"])


async def test_a_disputed_sighting_is_not_named_again(world: World) -> None:
    await _dinner(world)
    await _intake(world).dispute(
        unit=FRIENDS, author="bea", claim_id=(await _claim(world))["id"],
        at=await world.clock())
    item = await world.items.item("instagram", "dinner")
    assert item is not None
    await world.naming.name(item)
    assert (await _claim(world))["id"], "still the one row"


async def test_an_earlier_moment_shows_the_names_known_then(world: World) -> None:
    await world.learned("ada", "bea")
    before = await world.clock()
    await world.post("dinner", "ada", world.picture("bea"))
    await world.perception().tick()
    item, claim = await world.graph_id("dinner"), (await _claim(world))["id"]
    between = await world.clock()
    assert await world.sightings.retire_unsupported(FRIENDS, "bea", still=()) > 0
    assert await _reads(world, item, claim) == set()
    assert "item" in await _reads(world, item, claim, at=between)
    assert await _reads(world, item, claim, at=before) == set()


async def test_a_sighting_wakes_no_pass_and_stays_out_of_every_profile(world: World) -> None:
    await _dinner(world)
    claim = (await _claim(world))["id"]
    raised = {row["graph_id"] for unit in (FRIENDS, FAMILY) for row in await world.stimuli(unit)}
    assert claim not in raised

    assembler = wire.pass_assembler(
        world.engine, world.access, world.lineage(), FakeQueryEmbedder(), None, zone=HONG_KONG)
    profiles = await assembler.read_profiles(
        world.reading(), {("identity", "bea"): "bea"}, await world.clock())
    assert "recognised" not in repr(profiles)
    seeds = await wire.retrieval(
        world.engine, world.access, world.lineage(), FakeQueryEmbedder(), None, zone=HONG_KONG,
    ).retrieve(world.reading(), RetrievalAnchors(graph_ids=(await _pointer(world, "bea"),)),
               declaration("wake").bounds(await world.clock()))
    assert claim not in {row.graph_id for row in seeds.rows}
    # The portal's list of claims leaves sightings to the database, however many there are.
    listed = readable_claims("bea")
    async with world.engine.connect() as conn:
        assert claim not in set(await conn.scalars(
            sa.select(CLAIM.c.id).select_from(listed.source).where(listed.allowed)))


async def _pointer(world: World, person: str) -> str:
    async with world.engine.connect() as conn:
        return await conn.scalar(sa.text(
            "SELECT id FROM entity WHERE unit = :unit AND pointer_ref = :person"),
            {"unit": FRIENDS, "person": person})


# ---- off, removal and refusal -----------------------------------------------------------------


async def test_turning_on_again_brings_no_sighting_back_and_the_next_run_names_anew(
    world: World,
) -> None:
    await _dinner(world)
    await _off(world)
    assert await world.held() == {"ada": 14}
    await world.choices.turn_on(("bea",), set_by="bea")
    assert await world.sighted("dinner") == []
    assert "Nora recognised" not in await world.item_line("dinner")
    await world.learning().run(FRIENDS)
    assert await world.sighted("dinner") == ["bea"]


async def test_removing_a_reference_hides_only_what_rested_on_it(world: World) -> None:
    await _dinner(world)
    await world.post("other", "ada", world.picture("bea"))
    await world.perception().tick()
    nearest = {name: (await _claim(world, name))["trace"].removeprefix("face_reference:")
               for name in ("dinner", "other")}
    [reference] = [ref for ref in await world.references.held(FRIENDS)
                   if ref.person_id == "bea" and ref.face.picture_sha256 == nearest["dinner"]]
    assert await remove(world.references, "bea", reference.id)
    assert await world.sighted("dinner") == []
    expected = [] if nearest["other"] == nearest["dinner"] else ["bea"]
    assert await world.sighted("other") == expected


async def test_not_me_takes_the_name_off_that_picture_for_good(world: World) -> None:
    await _dinner(world)
    item = await world.items.item("instagram", "dinner")
    assert item is not None
    await refuse(world.references, "bea", item.media[0].sha256)
    assert await world.sighted("dinner") == []
    await world.learning().run(FRIENDS)
    assert await world.sighted("dinner") == []
    assert (await world.held())["bea"] == 14, "one picture refused never turns anyone off"


class _HeldConsent:
    """The real consent, which then keeps its transaction and the person's lock until released."""

    def __init__(self, consent: Any) -> None:
        self._consent = consent
        self.holding, self.release = asyncio.Event(), asyncio.Event()

    async def nameable(self, conn: Any, **asked: Any) -> tuple[str, ...] | None:
        answer = await self._consent.nameable(conn, **asked)
        self.holding.set()
        await self.release.wait()
        return answer


async def _blocked(world: World) -> None:
    """Until another connection waits on an advisory lock."""
    async with world.engine.connect() as conn:
        for _ in range(200):
            if await conn.scalar(sa.text(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
                    "AND database = (SELECT oid FROM pg_database "
                    "WHERE datname = current_database())")):
                return
            await asyncio.sleep(0.05)
    raise AssertionError("no connection ever waited")


async def _name_with(world: World, consent: Any) -> None:
    naming = world.naming
    naming._sightings = world.book(consent)
    item = await world.items.item("instagram", "dinner")
    assert item is not None
    await naming.name(item)


async def test_an_off_during_naming_waits_for_the_name_then_hides_it(world: World) -> None:
    await world.learned("ada", "bea")
    await world.post("dinner", "ada", world.picture("bea"))
    consent = _HeldConsent(world.references)
    naming = asyncio.create_task(_name_with(world, consent))
    await consent.holding.wait()
    off = asyncio.create_task(_off(world))
    await _blocked(world)
    assert not off.done()
    consent.release.set()
    await asyncio.gather(naming, off)
    assert await world.sighted("dinner") == []
    assert await world.sighted("dinner", state="hidden") == ["bea"]


async def test_a_name_decided_before_an_off_is_not_written_after_it(world: World) -> None:
    await world.learned("ada", "bea")
    await world.post("dinner", "ada", world.picture("bea"))

    class OffFirst:
        async def nameable(self, conn: Any, **asked: Any) -> tuple[str, ...] | None:
            await _off(world)
            return await world.references.nameable(conn, **asked)

    await _name_with(world, OffFirst())
    assert await world.sighted("dinner") == []
    assert await world.sighted("dinner", state="hidden") == []


async def test_an_off_during_a_run_leaves_neither_reference_nor_sighting(world: World) -> None:
    await world.history("ada", "bea")
    await world.post("dinner", "ada", world.picture("bea"))

    async def off_meanwhile(faces: Any, settings: Any, **evidence: Any) -> Any:
        learned = await learn_here(faces, settings, **evidence)
        assert "bea" in learned.references
        await _off(world)
        return learned

    assert await world.learning(off_meanwhile).run(FRIENDS) == "complete"
    assert await world.held() == {"ada": 14}
    assert await world.sighted("dinner") == []


def test_only_recognition_writes_a_sighting() -> None:
    forged = CreateClaim(
        id="claim:forged", basis="inferred", reasoning="told", confidence="high",
        scope=Scope(PASS.unit), content="generated", part="sighting")
    refused = decide_admission(
        forged, replace(PASS, occasion="wake"), (), {}, ResolvedReferences({}, {}))
    assert refused == Refusal("occasion_part", "part")
