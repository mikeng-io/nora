"""Every claim a person may not dispute or forget answers one `no_such_claim`, byte for byte, and
is left as it was, through the real claims read, `SqlMemoryIntake` and Postgres."""

# ruff: noqa: F811 - pytest resolves the imported engine fixture.

from __future__ import annotations

import json
from typing import Any

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    DISPUTE,
    FORGET_REQUEST,
    GRAPH_RESTORE_REVOCATION,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.schema import MEMORY_OPERATION
from tests.infra.test_item_registration import (
    _UNIT,
    engine,  # noqa: F401
)
from tests.web.test_intake_operations_v1 import (
    HEADERS_B,
    NOW,
    OTHER_UNIT,
    World,
    count,
    make_claim,
    make_world,
    send,
    shown,
    state,
)


@pytest.fixture
async def world(engine: Any, aiohttp_client: Any) -> World:
    return await make_world(engine, aiohttp_client)


def _normalized(raw: str, body: dict[str, Any]) -> str:
    """The raw body with what it echoes, its times and its trace id taken out."""
    payload = body["payload"]
    for echoed in (payload["id"], payload["recorded_at"], body["when"], body["trace"]):
        if echoed:
            raw = raw.replace(json.dumps(echoed), '"_"')
    for echoed in (payload["subject"], payload["unit"]):
        raw = raw.replace(f'"subject": {json.dumps(echoed)}', '"subject": "_"')
        raw = raw.replace(f'"unit": {json.dumps(echoed)}', '"unit": "_"')
    return raw


async def _restore_revoke(engine: Any, claim_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=_UNIT, key_kind="graph", key_value=claim_id,
        ))


async def _claims(engine: Any) -> list[tuple[Any, ...]]:
    async with engine.connect() as conn:
        return list((await conn.execute(sa.select(
            CLAIM.c.id, CLAIM.c.state, CLAIM.c.identities,
        ).order_by(CLAIM.c.id))).tuples())


async def _cases(world: World) -> list[tuple[str, str]]:
    """Each claim `alice` may not act on, and the unit she names it in."""
    engine, intake = world.engine, world.intake
    await make_claim(engine, "other-unit", unit=OTHER_UNIT.id, room="signal:room-other")
    await make_claim(engine, "room-b", room="signal:room-b")
    await make_claim(engine, "dm-bob", room="signal:dm-bob")
    await make_claim(engine, "seen-old")
    await make_claim(engine, "seen-new", replaces="seen-old")
    await make_claim(engine, "unseen-old")
    await make_claim(engine, "unseen-new", replaces="unseen-old", room="signal:room-b")
    await make_claim(engine, "forgotten")
    await intake.forget(unit=_UNIT, author="alice", targets=("forgotten",), at=NOW)
    await make_claim(engine, "family-old")
    await make_claim(engine, "family-new", replaces="family-old")
    await intake.forget(unit=_UNIT, author="alice", targets=("family-old",), at=NOW)
    await make_claim(engine, "restored")
    await _restore_revoke(engine, "restored")
    await make_claim(engine, "restored-old")
    await make_claim(engine, "restored-new", replaces="restored-old")
    await _restore_revoke(engine, "restored-old")
    await make_claim(engine, "inherit-old")
    await intake.dispute(unit=_UNIT, author="alice", claim_id="inherit-old", at=NOW)
    await make_claim(engine, "inherit-new", replaces="inherit-old")
    await make_claim(engine, "internal", exposure="internal")
    for part in ("grade", "lesson", "skill"):
        await make_claim(engine, f"part-{part}", part=part)
    assert await state(engine, "inherit-new") == "hidden"
    assert await state(engine, "family-new") == "live"
    assert "restored-new" in await shown(world)  # the read shows it; acting on it is refused
    return [
        ("never-existed", _UNIT), ("claim-bob", _UNIT), ("other-unit", OTHER_UNIT.id),
        ("room-b", _UNIT), ("dm-bob", _UNIT), ("seen-old", _UNIT), ("unseen-old", _UNIT),
        ("forgotten", _UNIT), ("family-new", _UNIT), ("family-old", _UNIT),
        ("restored", _UNIT), ("restored-new", _UNIT), ("inherit-new", _UNIT),
        ("internal", _UNIT), ("part-grade", _UNIT), ("part-lesson", _UNIT),
        ("part-skill", _UNIT),
    ]


@pytest.mark.parametrize("kind", ["dispute", "forget"])
async def test_every_claim_that_cannot_be_acted_on_answers_one_body_and_stays_as_it_was(
    world: World, kind: str,
) -> None:
    cases = await _cases(world)
    claims, effects = await _claims(world.engine), (
        await count(world.engine, DISPUTE), await count(world.engine, FORGET_REQUEST))
    _, unknown, raw = await send(world, "never-existed", kind=kind)
    assert unknown["payload"]["reason"] == "no_such_claim"
    expected = _normalized(raw, unknown)
    for subject, unit in cases:
        status, body, raw = await send(world, subject, kind=kind, unit=unit)
        assert status == 200 and _normalized(raw, body) == expected, (subject, raw)
    assert await _claims(world.engine) == claims
    assert (await count(world.engine, DISPUTE), await count(world.engine, FORGET_REQUEST)) == (
        effects)
    assert await count(world.engine, MEMORY_OPERATION) == len(cases) + 1
    assert await count(world.engine, MEMORY_OPERATION, MEMORY_OPERATION.c.reason.is_distinct_from(
        "no_such_claim")) == 0


async def test_a_claim_about_two_people_is_refused_to_one_after_the_other_disputed_or_forgot(
    world: World,
) -> None:
    for claim_id in ("pair-disputed", "pair-forgotten"):
        await make_claim(world.engine, claim_id, about=("alice", "bob"))
    for kind, claim_id in (("dispute", "pair-disputed"), ("forget", "pair-forgotten")):
        status, body, _ = await send(world, claim_id, kind=kind, headers=HEADERS_B)
        assert status == 200 and body["outcome"] == "complete", body
    for claim_id in ("pair-disputed", "pair-forgotten"):
        for kind in ("dispute", "forget"):
            _, unknown, raw = await send(world, "never-existed", kind=kind)
            expected = _normalized(raw, unknown)
            status, body, raw = await send(world, claim_id, kind=kind)
            assert status == 200 and _normalized(raw, body) == expected, (claim_id, kind, raw)
    assert await count(world.engine, DISPUTE, DISPUTE.c.author == "alice") == 0
    assert await count(world.engine, FORGET_REQUEST, FORGET_REQUEST.c.author == "alice") == 0


async def test_the_person_who_disputed_a_claim_may_forget_it_once_and_then_no_revision_reads(
    world: World,
) -> None:
    await make_claim(world.engine, "mine-old")
    await make_claim(world.engine, "mine", replaces="mine-old")
    assert (await send(world, "mine"))[1]["outcome"] == "complete"
    assert (await send(world, "mine"))[1]["payload"]["reason"] == "no_such_claim"
    status, body, _ = await send(world, "mine", kind="forget")
    assert status == 200 and body["outcome"] == "complete", body
    status, body, _ = await send(world, "mine", kind="forget")
    assert body["payload"]["reason"] == "no_such_claim", body
    assert await count(world.engine, FORGET_REQUEST, FORGET_REQUEST.c.author == "alice") == 1
    assert not {"mine", "mine-old"} & await shown(world)
    async with world.engine.connect() as conn:
        readable = set(await conn.scalars(sa.select(CLAIM.c.id).where(
            CLAIM.c.id.in_(("mine", "mine-old")), visible_to_reads(CLAIM),
        )))
    assert readable == set()


async def _forget_by_bob(world: World, claim_id: str) -> None:
    await world.intake.forget(unit=_UNIT, author="bob", targets=(claim_id,), at=NOW)


async def _dispute_by_bob(world: World, claim_id: str) -> None:
    await world.intake.dispute(unit=_UNIT, author="bob", claim_id=claim_id, at=NOW)


async def _supersede(world: World, claim_id: str) -> None:
    await make_claim(world.engine, f"{claim_id}-next", about=("alice", "bob"), replaces=claim_id)


@pytest.mark.parametrize("kind", ["dispute", "forget"])
@pytest.mark.parametrize("between", [_forget_by_bob, _dispute_by_bob, _supersede])
async def test_a_change_between_the_check_and_the_write_applies_nothing(
    world: World, kind: str, between: Any,
) -> None:
    await make_claim(world.engine, "shared", about=("alice", "bob"))

    async def _change() -> None:
        await between(world, "shared")

    world.claims.between = _change
    status, body, _ = await send(world, "shared", kind=kind)
    assert world.claims.between is None  # the change ran after the check said yes
    assert status == 200 and body["payload"]["reason"] == "no_such_claim", body
    assert await count(world.engine, DISPUTE, DISPUTE.c.author == "alice") == 0
    assert await count(world.engine, FORGET_REQUEST, FORGET_REQUEST.c.author == "alice") == 0
