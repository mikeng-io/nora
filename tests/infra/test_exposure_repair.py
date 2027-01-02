"""Repair stored exposures that only a pointer entity explains, on rows real admission wrote.

Each row is admitted by the rule that holds now, then stored as the older rule stored it:
`internal`, with every link written with it. The repair must give back what admission wrote.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.agent.egress import LeakGuard
from nora.doctrine.loader import Doctrine
from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    GRAPH_SEARCH,
    INTENTION,
)
from nora.infra.sql.schema import (
    MESSAGES,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
    ROW_HISTORY,
    SOCIAL_ITEM_STATE,
)
from nora.memory import wire
from nora.memory.adapters import exposure_repair
from nora.memory.adapters.exposure_repair import RowsChangedError, repair_exposures
from nora.memory.app.admission import Stored
from nora.memory.domain.admission_proposals import (
    Condition,
    CreateClaim,
    CreateIntention,
    Link,
    PassContext,
    Retire,
    Revise,
    Scope,
)
from nora.testing.room_slots import FakeRoomSlots
from tests.builders import HONG_KONG
from tests.infra.managed_member_access import claims_page
from tests.infra.test_graph_holdings_items import media, row
from tests.infra.test_retrieval_scope import AT, DM, OTHER, PERSON, ROOM, UNIT, Scenario
from tests.infra.test_retrieval_scope import scenario as scenario

POINTER = f"{UNIT}:identity:{PERSON}"
IN_ROOM = f"signal:{ROOM}"
PASS = PassContext(
    UNIT, None, False, "wake", "reflection", "pass-1", "trace", "model", "code", "instruction",
    "skill", "config", "identity", "policy", clock=AT,
)


def _link(kind: str, source: str, target: str, basis: str) -> Link:
    judged = {"reasoning": "deduced", "confidence": "high"} if basis == "inferred" else {}
    return Link(type=kind, source=source, target=target, basis=basis, **judged)


async def _admit(scenario: Scenario, proposal: Any, *shown: str) -> None:
    service = wire.admission(
        scenario.engine, scenario.persons, scenario.policy,
        LeakGuard(Doctrine((), "", "", "fixture-sha", "", 0), "fixture-canary"),
        room_slots=FakeRoomSlots({(UNIT, IN_ROOM): IN_ROOM}), content_checks=False, zone=HONG_KONG,
    )
    result = await service.admit((proposal,), PASS, (POINTER, *shown))
    assert [type(outcome) for outcome in result.outcomes] == [Stored], result.outcomes


async def _claim(
    scenario: Scenario, key: str, *cites: str, base: str | None = None, part: str = "fact",
    draws_on: str | None = None,
) -> None:
    links = [_link("about", key, POINTER, "inferred")]
    if draws_on is not None:
        links.append(_link("draws_on", key, draws_on, "inferred"))
    claim = CreateClaim(
        id=key, basis="inferred", reasoning="deduced", confidence="high", part=part,
        scope=Scope(UNIT, identities=(PERSON,), exposure=None), citations=cites,
        content={"text": key}, links=tuple(links),
    )
    shown = (*cites, *(ref for ref in (base, draws_on) if ref))
    await _admit(scenario, Revise(base=base, replacement=claim) if base else claim, *shown)


async def _intention(
    scenario: Scenario, key: str, *cites: str, base: str | None = None,
    rests_on: str | None = None,
) -> None:
    links = [_link("about", key, POINTER, "inferred")]
    if rests_on is not None:
        links.append(_link("rests_on", key, rests_on, "committed"))
    intention = CreateIntention(
        id=key, basis="committed", content=key, owner="nora", owed_to=PERSON, form="achieve",
        condition=Condition("untyped", "the fixture is done"), deadline=AT + timedelta(days=9),
        scope=Scope(UNIT, identities=(PERSON,), exposure=None), citations=cites,
        links=tuple(links),
    )
    shown = (*cites, *(ref for ref in (base, rests_on) if ref))
    await _admit(scenario, Revise(base=base, replacement=intention) if base else intention, *shown)


async def _exposures(scenario: Scenario) -> dict[tuple[str, ...], str]:
    """What every claim, intention, search row and link of theirs holds."""
    e, s = EDGE.c, GRAPH_SEARCH.c
    held: dict[tuple[str, ...], str] = {}
    async with scenario.engine.connect() as conn:
        for table in (CLAIM, INTENTION):
            for id_, exposure in await conn.execute(sa.select(table.c.id, table.c.exposure)):
                held["row", id_] = exposure
        for source, kind, target, basis, exposure in await conn.execute(sa.select(
            e.src_id, e.type, e.dst_id, e.basis, e.exposure,
        ).where(e.src_id.in_([key[1] for key in held]))):
            held["edge", source, kind, target, basis] = exposure
        for id_, exposure in await conn.execute(sa.select(s.graph_id, s.exposure).where(
            s.table_name.in_(("claim", "intention")),
        )):
            held["search", id_] = exposure
    return held


async def _store_as_before(scenario: Scenario) -> None:
    async with scenario.engine.begin() as conn:
        for table in (CLAIM, INTENTION):
            await conn.execute(sa.update(table).values(exposure="internal"))
            await conn.execute(sa.update(EDGE).where(
                EDGE.c.src_id.in_(sa.select(table.c.id)),
            ).values(exposure="internal"))


async def _versions(scenario: Scenario) -> int:
    async with scenario.engine.connect() as conn:
        return int(await conn.scalar(sa.select(sa.func.count()).select_from(ROW_HISTORY)))


def _outcomes(counts: Any) -> dict[str, int]:
    found: dict[str, int] = {}
    for (*_, outcome, _stored, _now), count in counts.items():
        found[outcome] = found.get(outcome, 0) + count
    return found


async def _native(scenario: Scenario, key: str) -> int:
    async with scenario.engine.connect() as conn:
        return int(await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == key)))


async def _observation(scenario: Scenario, key: str, target: int | None = None) -> None:
    await row(scenario, "platform_observation", key, at=AT, contract=1, source_kind="pin",
              event_id=key, source_digest=key, platform="signal", account_key="account",
              conversation_id=ROOM, object_ref=key, operation="create", actor_status="known",
              received_ms=0, time_quality="bridge_local", payload={}, coverage={},
              target_message_id=target)


async def _stay(scenario: Scenario, key: str, *, person: str = PERSON) -> None:
    ms = int(AT.timestamp() * 1000)
    async with scenario.engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="fixture", params_sha256="fixture", status="current", through_ms=ms,
            detail={},
        ).returning(ROLLUP_BUILD.c.id))
    await row(scenario, "presence_stays", key, room=None, at=AT, people=(person,),
              exposure="location", subject_id=person, person_id=person, circle_id="circle",
              started_ts=ms - 1000, ended_ts=ms, lat=1.0, lng=2.0, radius_m=5.0, fix_count=2,
              build_id=build,
              build_lineage=Lineage.of({ROW: (LineageEntry(PRESENCE, person),)}).to_json())


async def _tool_call(scenario: Scenario, key: str) -> None:
    await row(scenario, "nora_pass_output", key, at=AT, exposure="internal",
              id=key, output_kind="tool_call", content={"tool": "fixture"})


@pytest.fixture
async def world(scenario: Scenario) -> Scenario:
    await scenario.entity(POINTER, pointer_kind="identity", pointer_ref=PERSON,
                          identities=[PERSON])
    await scenario.item("said")
    return scenario


async def test_a_repaired_row_is_what_admission_writes_now(world: Scenario) -> None:
    await world.exchange("talk")
    await world.social("post", PERSON)
    await media(world, "picture", await _native(world, "said"), at=AT)
    await _observation(world, "pinned", await _native(world, "said"))
    await _stay(world, "stay")
    await _tool_call(world, "deed")
    for source in ("said", "talk", "post", "picture", "pinned", "stay", "deed"):
        await _claim(world, f"claim:{source}", source)
    await _claim(world, "claim:mixed", "said", "stay")
    await _claim(world, "claim:drawn", "said", draws_on="claim:stay")
    await _claim(world, "claim:second", "said", base="claim:said")
    await _claim(world, "claim:third", "talk", base="claim:second")
    await _intention(world, "want:first", "said", rests_on="claim:third")
    await _intention(world, "want:second", "said", base="want:first")
    await _intention(world, "want:stay", "said", rests_on="claim:stay")
    await _admit(world, Retire(
        id="want:dropped", basis="committed", scope=Scope(UNIT, exposure=None),
        base="want:second", ending="dropped", citations=("said",),
    ), "want:second", "said")
    written = await _exposures(world)
    assert {key[1]: exposure for key, exposure in written.items() if key[0] == "row"} == {
        "claim:said": "external", "claim:talk": "external", "claim:post": "external",
        "claim:picture": "external", "claim:pinned": "external", "claim:stay": "location",
        "claim:deed": "internal", "claim:mixed": "location", "claim:drawn": "location",
        "claim:second": "external", "claim:third": "external", "want:first": "external",
        "want:second": "external", "want:stay": "location", "want:dropped": "external",
    }

    await _store_as_before(world)
    before, versions = await _exposures(world), await _versions(world)
    assert set(before.values()) == {"internal"}
    dry = await repair_exposures(world.engine, apply=False)
    assert (await _exposures(world), await _versions(world)) == (before, versions)
    assert _outcomes(dry) == {"lowered": 14, "source_demands": 1}

    assert await repair_exposures(world.engine, apply=True) == dry
    assert await _exposures(world) == written

    # A changed row keeps the version it had; a second run finds nothing and writes nothing.
    h = ROW_HISTORY.c
    async with world.engine.connect() as conn:
        kept = (await conn.execute(sa.select(h.image["exposure"].astext).where(
            h.table_name == "claim", h.row_key["id"].astext == "claim:said",
        ).order_by(h.id))).scalars().all()
    assert kept[-2:] == ["internal", "external"]
    versions = await _versions(world)
    again = await repair_exposures(world.engine, apply=True)
    assert _outcomes(again) == {"external_already": 10, "source_demands": 5}
    assert (await _exposures(world), await _versions(world)) == (written, versions)


async def _sql(scenario: Scenario, *statements: Any) -> None:
    async with scenario.engine.begin() as conn:
        for statement in statements:
            await conn.execute(statement)


def _set(table: sa.Table, key: str, **values: Any) -> sa.Update:
    column = table.c.graph_id if "graph_id" in table.c else table.c.id
    return sa.update(table).where(column == key).values(**values)


async def _forget(world: Scenario) -> None:
    await row(world, "forget_request", "forget", at=AT, author=PERSON, targets=["other"],
              delete_now=False)


async def _hide_message(world: Scenario) -> None:
    await _sql(world, _set(MESSAGES, "other", hidden_at=1))


async def _tombstone(world: Scenario) -> None:
    await _sql(world, _set(MESSAGES, "other", state="tombstoned"))


async def _lose_row(world: Scenario) -> None:
    await _sql(world, sa.delete(MESSAGES).where(MESSAGES.c.graph_id == "other"))


async def _end_link(world: Scenario) -> None:
    await _sql(world, sa.update(EDGE).where(
        EDGE.c.src_id == "doubtful", EDGE.c.type == "cites").values(state="retired"))


async def _hide_base(world: Scenario) -> None:
    await _claim(world, "base", "said")
    await _sql(world, _set(CLAIM, "base", state="hidden"),
               _set(CLAIM, "doubtful", replaces="base"))


async def _only_pointers(world: Scenario) -> None:
    await _sql(world, sa.delete(EDGE).where(
        EDGE.c.src_id == "doubtful", EDGE.c.type == "cites"))


async def _hidden_from_nora(world: Scenario) -> None:
    await _sql(world, _set(CLAIM, "doubtful", exposure="operator"))


async def _lesson(world: Scenario) -> None:
    await _sql(world, _set(CLAIM, "doubtful", part="lesson"))


async def _no_pass(world: Scenario) -> None:
    await _sql(world, sa.update(CLAIM).where(CLAIM.c.id == "doubtful").values({"pass": None}))


async def _asked_for(world: Scenario) -> None:
    await _sql(world, sa.delete(EDGE).where(
        EDGE.c.src_id == "doubtful", EDGE.c.type == "about"))


async def _internal_source(world: Scenario) -> None:
    await _sql(world, _set(MESSAGES, "other", exposure="internal"))


@pytest.mark.parametrize(("doubt", "outcome"), [
    (_forget, "source_unavailable"),
    (_hide_message, "source_unavailable"),
    (_tombstone, "source_unavailable"),
    (_lose_row, "source_unavailable"),
    (_end_link, "source_unavailable"),
    (_hide_base, "source_unavailable"),
    (_only_pointers, "no_evidence"),
    (_hidden_from_nora, "operator"),
    (_lesson, "other_part"),
    (_no_pass, "not_admitted"),
    (_asked_for, "unexplained"),
    (_internal_source, "source_demands"),
])
async def test_a_row_with_any_doubt_left_stays_as_it_is(
    world: Scenario, doubt: Callable[[Scenario], Awaitable[None]], outcome: str,
) -> None:
    await world.item("other")
    await _claim(world, "certain", "said")
    await _claim(world, "doubtful", "other")
    await _store_as_before(world)
    await doubt(world)
    before = await _exposures(world)
    counts = await repair_exposures(world.engine, apply=True)
    after = await _exposures(world)
    assert after["row", "certain"] == "external"
    assert {key: value for key, value in after.items() if key[1] == "doubtful"} == {
        key: value for key, value in before.items() if key[1] == "doubtful"}
    assert _outcomes(counts)[outcome] == 1


@pytest.mark.parametrize(("source", "change", "outcome"), [
    ("picture", {"hidden_at": 1}, "source_unavailable"),
    ("picture", {"exposure": "internal"}, "source_demands"),
    ("pinned", {"hidden_at": 1}, "source_unavailable"),
    ("pinned", {"exposure": "internal"}, "source_demands"),
    ("post", None, "source_unavailable"),
])
async def test_a_source_is_no_more_open_than_what_it_belongs_to(
    world: Scenario, source: str, change: dict[str, Any] | None, outcome: str,
) -> None:
    await world.item("parent")
    native = await _native(world, "parent")
    await media(world, "picture", native, at=AT)
    await _observation(world, "pinned", native)
    await world.social("post", PERSON)
    await _claim(world, "certain", "said")
    await _claim(world, "doubtful", source)
    await _store_as_before(world)
    await _sql(world, _set(MESSAGES, "parent", **change) if change else sa.insert(
        SOCIAL_ITEM_STATE).values(network="instagram", item_id="post", source_state="gone"))
    counts = await repair_exposures(world.engine, apply=True)
    after = await _exposures(world)
    assert (after["row", "certain"], after["row", "doubtful"]) == ("external", "internal")
    assert _outcomes(counts)[outcome] == 1


async def test_a_computed_source_keeps_the_least_its_kind_demands(world: Scenario) -> None:
    """The stored exposure alone would let this stay's claim out."""
    await _stay(world, "stay")
    await _claim(world, "claim:stay", "stay")
    await _store_as_before(world)
    await _sql(world, _set(PRESENCE_STAYS, "stay", exposure="external"))
    await repair_exposures(world.engine, apply=True)
    assert (await _exposures(world))["row", "claim:stay"] == "location"


async def test_a_repaired_claim_still_hides_a_private_room_and_where_another_was(
    world: Scenario,
) -> None:
    await world.item("told-by-other", room=DM, dm=True, person=OTHER)
    await _stay(world, "stay", person=OTHER)
    await _claim(world, "from-group", "said", part="trait")
    await _claim(world, "from-other-dm", "told-by-other")
    await _claim(world, "from-place", "stay")
    await _store_as_before(world)
    claims = claims_page(world, UNIT)

    async def shown() -> set[str]:
        return {claim["id"] for claim in await claims.read(
            unit=UNIT, viewer=PERSON, viewer_rooms=(("signal", ROOM),))}

    assert await shown() == set()
    await repair_exposures(world.engine, apply=True)
    held = await _exposures(world)
    assert held["row", "from-other-dm"] == "external"  # Its room hides it, not its exposure.
    assert held["row", "from-place"] == "location"
    assert await shown() == {"from-group"}


async def test_a_row_that_changed_since_it_was_read_undoes_the_run(
    world: Scenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _claim(world, "first", "said")
    await _claim(world, "second", "said")
    await _store_as_before(world)
    write = exposure_repair._write

    async def raced(*args: Any) -> None:
        await _sql(world, _set(CLAIM, "second", exposure="operator"))
        await write(*args)

    monkeypatch.setattr(exposure_repair, "_write", raced)
    with pytest.raises(RowsChangedError):
        await repair_exposures(world.engine, apply=True)
    held = await _exposures(world)
    assert (held["row", "first"], held["row", "second"]) == ("internal", "operator")
