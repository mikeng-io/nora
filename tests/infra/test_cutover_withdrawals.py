"""Production's withdrawals settled on the imported graph, over two generated databases."""

# ruff: noqa: F811 - pytest resolves the imported two-database fixture.

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_registration import aggregate_graph_id
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    CLAIM_SUPPORT,
    EDGE,
    EXPIRED_COVERAGE,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    INTENTION,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.item_registration import item_graph_id
from nora.infra.sql.schema import MESSAGE_EDIT, MESSAGES, PROFILE_DISPUTE, ROW_HISTORY
from nora.memory.adapters import cutover_import_io
from nora.memory.adapters.cutover_import import import_graph
from nora.memory.adapters.cutover_withdrawals import UnitScope, settle_withdrawals
from nora.memory.adapters.graph_search import rebuild_graph_search
from nora.memory.domain.cutover_rules import GraphImportError
from nora.memory.domain.cutover_withdrawal import ListedItem, Rulings
from tests.infra.cutover_import_fixtures import (
    PERSON_A,
    PERSON_SHARED,
    ROOM_A,
    T0,
    T_IMPORT,
    UNIT_A,
    UNIT_B,
    CutoverIds,
    _insert_message,
    _plane,
    _reg,
    cutover_dbs,  # noqa: F401 — fixture
    table_digest,
)

DAY = timedelta(days=1)
STOP = T0 + 10 * DAY
HORIZON = {"messages": 10}
YOUNG, OLD = T0 + DAY, T0 - DAY
SCOPES = {
    unit: UnitScope(frozenset({PERSON_A, PERSON_SHARED}), frozenset({ROOM_A}))
    for unit in (UNIT_A, UNIT_B)
}
HIDDEN, SEEN, EXPIRED, LOST, KEPT, UNSENT = 201, 202, 203, 204, 205, 206
DISPUTE = "60000000-0000-0000-0000-000000000001"


@dataclass(frozen=True, slots=True)
class World:
    source: AsyncEngine
    target: AsyncEngine
    ids: CutoverIds
    messages: dict[int, str]
    translations: frozenset[tuple[str, str]]


async def _claim(
    conn: AsyncConnection, name: str, *, cites=(), draws_on=(), state="live", replaces=None,
    **extra,
) -> None:
    await _reg(conn, name, UNIT_A, "claim", "claim", T0)
    await conn.execute(sa.insert(CLAIM).values(
        id=name, part="fact", content={"text": f"Generated words of {name}"}, replaces=replaces,
        **{**_plane(UNIT_A, "claim", "inferred", state, "Admission", T0,
                    reasoning="told", confidence="high"), **extra},
    ))
    await _edges(conn, name, cites=cites, draws_on=draws_on)


async def _edges(conn: AsyncConnection, source: str, **targets) -> None:
    for kind, refs in targets.items():
        for ref in refs:
            edge = f"edge:{source}:{kind}:{ref}"
            await _reg(conn, edge, UNIT_A, "edge", "edge", T0)
            basis = "committed" if kind == "rests_on" else "inferred"
            detail = {} if basis == "committed" else {"reasoning": "told", "confidence": "high"}
            await conn.execute(sa.insert(EDGE).values(
                id=edge, type=kind, src_id=source, dst_id=ref,
                **_plane(UNIT_A, "edge", basis, "live", "Admission", T0, **detail),
            ))


async def _intention(conn: AsyncConnection, name: str, *, cites=(), rests_on=()) -> None:
    await _reg(conn, name, UNIT_A, "intention", "intention", T0)
    await conn.execute(sa.insert(INTENTION).values(
        id=name, owner="nora", owed_to=PERSON_A, form="achieve", content=f"Generated {name}",
        done_when_form="act_event", done_when={"own_delivery": True},
        delivery_mode="when_it_comes_up",
        **_plane(UNIT_A, "intention", "committed", "open", "Admission", T0),
    ))
    await _edges(conn, name, cites=cites, rests_on=rests_on)


async def _exchange(conn: AsyncConnection, members: list[tuple[int, str]]) -> str:
    key = (UNIT_A, "signal", ROOM_A, members[0][1])
    graph_id = aggregate_graph_id("graph_exchange", key, None)
    await _reg(conn, graph_id, UNIT_A, "aggregate", "graph_exchange", YOUNG)
    await conn.execute(sa.insert(GRAPH_EXCHANGE).values(
        platform="signal", conversation_id=ROOM_A, first_ts=members[0][0],
        first_id=members[0][0], last_ts=members[-1][0], last_id=members[-1][0],
        text="Generated lines", members=[ref for _, ref in members], graph_id=graph_id,
        **_plane(UNIT_A, "aggregate", "computed", "live", "SqlExchanges", YOUNG,
                 exposure="external"),
    ))
    return graph_id


async def _records(conn: AsyncConnection, *skipped: int) -> dict[int, str]:
    """The messages both sides were registered from, and the edit of the hidden one."""
    out = {}
    for number in (HIDDEN, SEEN, EXPIRED, LOST, KEPT, UNSENT):
        if number not in skipped:
            at = OLD if number == EXPIRED else YOUNG
            out[number] = await _insert_message(
                conn, number, UNIT_A, f"Generated message {number}", number, at,
            )
    edit = item_graph_id("message_edit", (301,), UNIT_A)
    await _reg(conn, edit, UNIT_A, "item", "message_edit", YOUNG)
    await conn.execute(sa.insert(MESSAGE_EDIT).values(
        id=301, message_id=HIDDEN, body="Generated edit", ts=301, raw_json="{}",
        created_at=YOUNG.isoformat(), graph_id=edit,
        **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", YOUNG,
                 exposure="external"),
    ))
    out[301] = edit
    return out


@pytest.fixture
async def world(cutover_dbs) -> World:
    """The finished copy learned from six messages; production then hid two and lost two."""
    source, target, ids = cutover_dbs
    async with source.begin() as conn:
        m = await _records(conn)
        led = await _exchange(conn, [(HIDDEN, m[HIDDEN]), (SEEN, m[SEEN])])
        rebuilt = await _exchange(conn, [(KEPT, m[KEPT]), (UNSENT, m[UNSENT])])
        await _claim(conn, "claim:older", cites=[m[SEEN]], state="superseded")
        await _claim(conn, "claim:hidden", cites=[m[HIDDEN]], replaces="claim:older")
        await _claim(conn, "claim:mixed", cites=[m[HIDDEN], m[SEEN]])
        await _claim(conn, "claim:follows", draws_on=["claim:hidden"])
        await _claim(conn, "claim:follows-both", draws_on=["claim:hidden", "claim:mixed"])
        await _claim(conn, "claim:expired", cites=[m[EXPIRED]])
        await _claim(conn, "claim:lost", cites=[m[LOST]])
        await _claim(conn, "claim:edit", cites=[m[301]])
        await _claim(conn, "claim:led", cites=[led])
        await _claim(conn, "claim:rebuilt", cites=[rebuilt])
        await _claim(conn, "claim:topic", cites=[ids.topic_id])
        await _claim(conn, "claim:was", cites=[m[HIDDEN]], state="superseded")
        await _claim(conn, "claim:is", cites=[m[SEEN]], replaces="claim:was")
        await _intention(conn, "intention:hidden", rests_on=["claim:hidden"])
        await _intention(conn, "intention:seen", cites=[m[SEEN]])
    async with target.begin() as conn:
        await _records(conn, EXPIRED, LOST)
        await _exchange(conn, [(SEEN, m[SEEN])])
        assert await _exchange(conn, [(KEPT, m[KEPT])]) == rebuilt
        await conn.execute(sa.update(MESSAGES).where(
            MESSAGES.c.id.in_((HIDDEN, UNSENT)),
        ).values(hidden_at=int((STOP - DAY).timestamp() * 1000)))
    imported = await import_graph(source, target, now=T_IMPORT)
    return World(source, target, ids, m, frozenset(imported.social_translations))


async def _settle(world: World, rulings: Rulings | None = None, **options):
    return await settle_withdrawals(
        world.source, world.target, rulings=rulings, translations=world.translations,
        **{"stop": STOP, "horizon_days": HORIZON, "scopes": SCOPES, **options},
    )


async def _readable_claims(engine: AsyncEngine) -> set[str]:
    async with engine.connect() as conn:
        return set(await conn.scalars(sa.select(CLAIM.c.id).where(
            CLAIM.c.id.like("claim:%-%") | CLAIM.c.id.op("~")("^claim:[a-z]+$"),
            CLAIM.c.unit == UNIT_A, CLAIM.c.state.not_in(("hidden", "tombstoned")),
            visible_to_reads(CLAIM),
        )))


def _listed(world: World) -> set[ListedItem]:
    return {
        ListedItem("lost_row", UNIT_A, world.messages[LOST]),
        ListedItem("lost_row", UNIT_A, world.ids.msg_expired),
        ListedItem("revision", UNIT_A, "claim:was"),
        ListedItem("intention", UNIT_A, "intention:hidden"),
    }


KEPT_CLAIMS = {"claim:mixed", "claim:follows-both", "claim:expired", "claim:topic"}


@pytest.mark.parametrize("page", [None, 1])
async def test_every_row_of_the_table_has_its_effect(world, monkeypatch, page) -> None:
    if page is not None:
        monkeypatch.setitem(cutover_import_io.keyset_batches.__kwdefaults__, "batch_size", page)
        monkeypatch.setattr("nora.memory.adapters.cutover_evidence._CHUNK", page)
        monkeypatch.setattr("nora.memory.adapters.cutover_withdrawals._CHUNK", page)
    before = await table_digest(world.source, ("claim", "edge", "messages", "row_history"))

    report = await _settle(world)

    assert await _readable_claims(world.target) == KEPT_CLAIMS
    assert set(report.listed) == set(report.unruled) == _listed(world)
    assert report.unused_rulings == ()
    assert (report.hidden_claims, report.tombstoned_intentions) == (7, 1)
    assert (report.recounted_claims, report.coverage_rows) == (1, 1)
    async with world.target.connect() as conn:
        support = dict((await conn.execute(sa.select(
            CLAIM_SUPPORT.c.claim_id, CLAIM_SUPPORT.c.support_count,
        ).where(CLAIM_SUPPORT.c.claim_id.in_(KEPT_CLAIMS)))).tuples().all())
        # What expired is not counted again: what was learned from it stands.
        assert support == {"claim:mixed": 1}
        assert (await conn.execute(sa.select(
            EXPIRED_COVERAGE.c["from"], EXPIRED_COVERAGE.c["to"], EXPIRED_COVERAGE.c.identity,
        ).where(EXPIRED_COVERAGE.c["from"] == OLD))).one() == (OLD, OLD, PERSON_A)
        kept = (await conn.execute(sa.select(INTENTION.c.state, INTENTION.c.content).where(
            INTENTION.c.id.in_(("intention:hidden", "intention:seen")),
        ).order_by(INTENTION.c.id))).all()
        assert kept == [("tombstoned", None), ("open", "Generated intention:seen")]
    assert await table_digest(
        world.source, ("claim", "edge", "messages", "row_history"),
    ) == before


async def test_a_hidden_claim_keeps_its_history_and_never_returns_to_search(world) -> None:
    await _settle(world)
    async with world.target.begin() as conn:
        versions = (await conn.execute(sa.select(
            ROW_HISTORY.c.image["state"].astext, ROW_HISTORY.c.superseded_at.is_(None),
        ).where(
            ROW_HISTORY.c.table_name == "claim",
            ROW_HISTORY.c.row_key["id"].astext == "claim:hidden",
        ).order_by(ROW_HISTORY.c.id))).all()
        assert versions == [("live", False), ("hidden", True)]
        # The older wording leaves as well, though its own row keeps its state.
        assert await conn.scalar(sa.select(sa.func.nora_graph_revoked(UNIT_A, "claim:older")))
        await rebuild_graph_search(conn, UNIT_A)
        found = set(await conn.scalars(sa.select(GRAPH_SEARCH.c.graph_id).where(
            GRAPH_SEARCH.c.unit == UNIT_A,
        )))
    assert "claim:mixed" in found
    assert found.isdisjoint({
        "claim:hidden", "claim:older", "claim:follows", "claim:led", "claim:rebuilt",
        "claim:edit", "intention:hidden", world.messages[HIDDEN], world.messages[301],
    })


async def test_rulings_decide_the_listed_cases(world) -> None:
    rulings = Rulings({
        ListedItem("lost_row", UNIT_A, world.messages[LOST]): "expired",
        ListedItem("lost_row", UNIT_A, world.ids.msg_expired): "withdrawn",
        ListedItem("revision", UNIT_A, "claim:was"): "keep",
        ListedItem("intention", UNIT_A, "intention:hidden"): "keep",
        ListedItem("intention", UNIT_A, "intention:never-listed"): "keep",
    })
    report = await _settle(world, rulings)

    assert await _readable_claims(world.target) == KEPT_CLAIMS | {
        "claim:lost", "claim:was", "claim:is",
    }
    assert report.unruled == ()
    assert report.unused_rulings == (
        ListedItem("intention", UNIT_A, "intention:never-listed"),
    )
    assert report.tombstoned_intentions == 0
    async with world.target.connect() as conn:
        # The span covers both rows that expired, the younger one by the operator's word.
        assert (await conn.execute(sa.select(
            EXPIRED_COVERAGE.c["from"], EXPIRED_COVERAGE.c["to"],
        ).where(EXPIRED_COVERAGE.c["from"] == OLD))).one() == (OLD, YOUNG)


async def _dispute(engine: AsyncEngine) -> ListedItem:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PROFILE_DISPUTE).values(
            id=DISPUTE, profile_key="generated-key", disputed_by=PERSON_A, kind="forget",
            claim="Generated objection", message_id=SEEN, unit=UNIT_A, written_at=1,
        ))
    return ListedItem("dispute", UNIT_A, DISPUTE)


async def test_a_dispute_is_listed_until_a_person_names_its_claims(world) -> None:
    item = await _dispute(world.target)
    report = await _settle(world)
    assert item in report.unruled
    assert "claim:topic" in await _readable_claims(world.target)

    report = await _settle(world, Rulings(disputes={item: ("claim:topic",)}))
    assert item in report.listed
    assert item not in report.unruled
    assert "claim:topic" not in await _readable_claims(world.target)


async def test_a_dispute_the_finished_copy_has_is_not_listed(world) -> None:
    item = await _dispute(world.target)
    await _dispute(world.source)
    assert item not in (await _settle(world)).listed


@pytest.mark.parametrize(("unit", "claim_id"), [
    (UNIT_A, "claim:unknown"), (UNIT_B, "claim:topic"), ("generated-no-unit", "claim:topic"),
])
async def test_a_ruling_on_a_claim_the_unit_does_not_have_changes_nothing(
    world, unit, claim_id,
) -> None:
    await _dispute(world.target)
    async with world.target.begin() as conn:
        await conn.execute(sa.update(PROFILE_DISPUTE).values(unit=unit))
    tables = ("claim", "claim_support", "intention", "registry", "expired_coverage", "row_history")
    before = await table_digest(world.target, tables)
    with pytest.raises(GraphImportError) as refused:
        await _settle(world, Rulings(
            disputes={ListedItem("dispute", unit, DISPUTE): (claim_id,)},
        ))
    assert refused.value.code == "unknown_claim"
    assert refused.value.details == (f"claim:{unit}:{claim_id}",)
    assert await table_digest(world.target, tables) == before


@pytest.mark.parametrize(("kind", "ref", "plane"), [
    ("person", "generated-person-gone", {"identities": [PERSON_A, "generated-person-gone"]}),
    ("room", "generated-room-gone", {"origin_room": "generated-room-gone"}),
])
async def test_someone_or_a_room_no_longer_in_the_unit_is_listed(
    world, kind, ref, plane,
) -> None:
    async with world.target.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == "claim:topic").values(**plane))
    item = ListedItem(kind, UNIT_A, ref)
    assert item in (await _settle(world)).unruled
    assert "claim:topic" in await _readable_claims(world.target)

    report = await _settle(world, Rulings({item: "withdrawn"}))
    assert item not in report.unruled
    assert await _readable_claims(world.target) == KEPT_CLAIMS - {"claim:topic"}


async def test_a_message_whose_room_changed_unit_is_neither_lost_nor_withdrawn(world) -> None:
    """Production registers the row for its new unit, so the old id has no row behind it."""
    async with world.target.begin() as conn:
        moved = item_graph_id("messages", (SEEN,), UNIT_B)
        await _reg(conn, moved, UNIT_B, "item", "messages", YOUNG)
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == SEEN).values(
            unit=UNIT_B, graph_id=moved,
        ))
    report = await _settle(world, Rulings({
        ListedItem("revision", UNIT_A, "claim:was"): "keep",
    }))
    assert ListedItem("lost_row", UNIT_A, world.messages[SEEN]) not in report.listed
    readable = await _readable_claims(world.target)
    assert "claim:is" in readable
    # Nothing readable is left beside the hidden message.
    assert "claim:mixed" not in readable


async def test_settling_refuses_a_database_behind_the_schema(world) -> None:
    async with world.source.begin() as conn:
        await conn.execute(sa.text("UPDATE alembic_version SET version_num = 'generated'"))
    with pytest.raises(GraphImportError) as refused:
        await _settle(world)
    assert refused.value.code == "source_not_at_head"
