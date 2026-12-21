"""Production's withdrawals settled on the imported graph, over two generated databases."""

# ruff: noqa: F811 - pytest resolves the imported two-database fixture.

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_registration import aggregate_graph_id
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    CLAIM_SUPPORT,
    EDGE,
    ENTITY,
    EXPIRED_COVERAGE,
    FORGET_REQUEST,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    INTENTION,
    MEDIA_ITEM,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.graph_revocation_schema import GRAPH_AGGREGATE_REVOCATION
from nora.infra.sql.item_registration import item_graph_id
from nora.infra.sql.schema import (
    FETCHED_PAGES,
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGES,
    PLATFORM_OBJECT_STATE,
    PLATFORM_OBSERVATION,
    PRESENCE_FIXES,
    PRESENCE_STAYS,
    PROFILE_DISPUTE,
    ROLLUP_BUILD,
    ROLLUP_TIE,
    ROW_HISTORY,
    SOCIAL_ITEM,
    SOCIAL_ITEM_COUNT,
    SOCIAL_ITEM_STATE,
    SOURCE_HEALTH,
)
from nora.memory.adapters import cutover_import_io
from nora.memory.adapters.cutover_evidence import compare_items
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
PURGED, UNRECORDED, UNSENT_ONLY, UNSENT_PURGED, EARLY, FORGOTTEN = 207, 208, 209, 210, 211, 212
AGED = (EXPIRED, PURGED, UNRECORDED, UNSENT_PURGED, EARLY, FORGOTTEN)
#: When production removed each row that its history still names.
REMOVED = {
    EXPIRED: STOP, LOST: YOUNG + DAY, PURGED: STOP, UNSENT_PURGED: STOP, EARLY: OLD + DAY,
    FORGOTTEN: STOP,
}
HIDDEN_EDIT, EXPIRED_EDIT = 301, 302
DISPUTE = "60000000-0000-0000-0000-000000000001"


@dataclass(frozen=True, slots=True)
class World:
    source: AsyncEngine
    target: AsyncEngine
    ids: CutoverIds
    messages: dict[int, str]
    translations: dict[tuple[str, str], str]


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


async def _topic(conn: AsyncConnection, name: str, *, cites=(), about_from=()) -> None:
    await _reg(conn, name, UNIT_A, "entity", "entity", T0)
    await conn.execute(sa.insert(ENTITY).values(id=name, name=f"Generated {name}", **_plane(
        UNIT_A, "entity", "inferred", "admitted", "Admission", T0,
        reasoning="told", confidence="high",
    )))
    await _edges(conn, name, cites=cites)
    for source in about_from:
        await _edges(conn, source, about=[name])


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
    """The messages both sides were registered from, with an edit of the hidden and the expired."""
    out = {}
    for number in (HIDDEN, SEEN, LOST, KEPT, UNSENT, UNSENT_ONLY, *AGED):
        if number not in skipped:
            at = OLD if number in AGED else YOUNG
            out[number] = await _insert_message(
                conn, number, UNIT_A, f"Generated message {number}", number, at,
            )
    for number, message in ((HIDDEN_EDIT, HIDDEN), (EXPIRED_EDIT, EXPIRED)):
        if message not in skipped:
            edit = item_graph_id("message_edit", (number,), UNIT_A)
            await _reg(conn, edit, UNIT_A, "item", "message_edit", YOUNG)
            await conn.execute(sa.insert(MESSAGE_EDIT).values(
                id=number, message_id=message, body="Generated edit", ts=number, raw_json="{}",
                created_at=YOUNG.isoformat(), graph_id=edit,
                **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", YOUNG,
                         exposure="external"),
            ))
            out[number] = edit
    return out


async def _remove_before_registration(conn: AsyncConnection) -> None:
    """Rows production removed before the copy was registered: only their history is left."""
    for number, at in REMOVED.items():
        await conn.execute(sa.insert(MESSAGES).values(
            id=number, platform="signal", conversation_id=ROOM_A, conversation_type="group",
            sender_id=PERSON_A, ts=number, body="Generated words", raw_json="{}",
            created_at=OLD.isoformat(),
        ))
        if number == PURGED:
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == number).values(
                hidden_at=int(OLD.timestamp() * 1000),
            ))
        if number == UNSENT_PURGED:
            await _unsend(conn, number)
        await conn.execute(sa.delete(MESSAGES).where(MESSAGES.c.id == number))
        await conn.execute(sa.update(ROW_HISTORY).where(
            ROW_HISTORY.c.table_name == "messages", ROW_HISTORY.c.op == "delete",
            ROW_HISTORY.c.row_key["id"].as_integer() == number,
        ).values(recorded_at=at))


async def _unsend(conn: AsyncConnection, number: int) -> None:
    """Someone's own deletion, recorded without hiding the message, as when the hide fails."""
    await conn.execute(sa.insert(MESSAGE_DELETE).values(
        message_id=number, sender_id=PERSON_A, ts=number, raw_json="{}",
    ))


@pytest.fixture
async def world(cutover_dbs) -> World:
    """The finished copy learned from twelve messages, and production then withdrew or lost ten."""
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
        await _claim(conn, "claim:purged", cites=[m[PURGED]])
        await _claim(conn, "claim:unrecorded", cites=[m[UNRECORDED]])
        await _claim(conn, "claim:unsent", cites=[m[UNSENT_ONLY]])
        await _claim(conn, "claim:unsent-purged", cites=[m[UNSENT_PURGED]])
        await _claim(conn, "claim:early", cites=[m[EARLY]])
        await _claim(conn, "claim:forgotten", cites=[m[FORGOTTEN]])
        await _reg(conn, "item:forget", UNIT_A, "item", "forget_request", YOUNG)
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            author=PERSON_A, targets=[m[FORGOTTEN]], delete_now=False, graph_id="item:forget",
            **_plane(UNIT_A, "item", "observed", "live", "MemoryIntake", YOUNG),
        ))
        await _claim(conn, "claim:edit", cites=[m[HIDDEN_EDIT]])
        # The edit is young, but it expired with its message and isn't a lost row of its own.
        await _claim(conn, "claim:expired-edit", cites=[m[EXPIRED_EDIT]])
        await _claim(conn, "claim:led", cites=[led])
        await _claim(conn, "claim:rebuilt", cites=[rebuilt])
        await _claim(conn, "claim:topic", cites=[ids.topic_id])
        await _claim(conn, "claim:was", cites=[m[HIDDEN]], state="superseded")
        await _claim(conn, "claim:is", cites=[m[SEEN]], replaces="claim:was")
        await _intention(conn, "intention:hidden", rests_on=["claim:hidden"])
        await _intention(conn, "intention:seen", cites=[m[SEEN]])
        # No claim cites this exchange: only the intention's own edge names it.
        unsent = await _exchange(conn, [(UNSENT, m[UNSENT])])
        await _intention(conn, "intention:led", rests_on=[unsent])
        await _topic(conn, "topic:hidden", cites=[m[HIDDEN]])
        await _topic(conn, "topic:alone", about_from=["claim:hidden"])
        await _topic(conn, "topic:shared", cites=[m[HIDDEN]], about_from=["claim:mixed"])
        # Hidden before the copy was finished: its older wording and what drew on it stay away.
        await _claim(conn, "claim:before", cites=[m[SEEN]], state="superseded")
        await _claim(
            conn, "claim:gone", cites=[m[SEEN]], replaces="claim:before", state="hidden",
        )
        await _claim(conn, "claim:drew", draws_on=["claim:before"])
    async with target.begin() as conn:
        await _records(conn, LOST, *AGED)
        await _remove_before_registration(conn)
        await _unsend(conn, UNSENT_ONLY)
        await _exchange(conn, [(SEEN, m[SEEN])])
        assert await _exchange(conn, [(KEPT, m[KEPT])]) == rebuilt
        await conn.execute(sa.update(MESSAGES).where(
            MESSAGES.c.id.in_((HIDDEN, UNSENT)),
        ).values(hidden_at=int((STOP - DAY).timestamp() * 1000)))
    imported = await import_graph(source, target, now=T_IMPORT)
    return World(source, target, ids, m, dict(imported.social_translations))


async def _settle(world: World, rulings: Rulings | None = None, **options):
    return await settle_withdrawals(
        world.source, world.target, rulings=rulings,
        **{"stop": STOP, "horizon_days": HORIZON, "scopes": SCOPES,
           "translations": world.translations, **options},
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
        ListedItem("lost_row", UNIT_A, world.messages[UNRECORDED]),
        ListedItem("lost_row", UNIT_A, world.messages[EARLY]),
        ListedItem("lost_row", UNIT_A, world.ids.msg_expired),
        ListedItem("revision", UNIT_A, "claim:was"),
        ListedItem("intention", UNIT_A, "intention:hidden"),
        ListedItem("intention", UNIT_A, "intention:led"),
        ListedItem("topic", UNIT_A, "topic:hidden"),
        ListedItem("topic", UNIT_A, "topic:alone"),
    }


KEPT_CLAIMS = {
    "claim:mixed", "claim:follows-both", "claim:expired", "claim:expired-edit", "claim:topic",
}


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
    assert (report.hidden_claims, report.tombstoned_intentions) == (14, 2)
    assert report.tombstoned_topics == 2
    assert (report.recounted_claims, report.coverage_rows) == (1, 2)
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
        topics = (await conn.execute(sa.select(ENTITY.c.name).where(
            ENTITY.c.id.like("topic:%"),
        ).order_by(ENTITY.c.id))).scalars().all()
        assert topics == [None, None, "Generated topic:shared"]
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
        "claim:edit", "claim:before", "intention:hidden", "topic:hidden",
        world.messages[HIDDEN], world.messages[HIDDEN_EDIT],
    })


async def test_rulings_decide_the_listed_cases(world) -> None:
    rulings = Rulings({
        ListedItem("lost_row", UNIT_A, world.messages[LOST]): "expired",
        ListedItem("lost_row", UNIT_A, world.messages[UNRECORDED]): "withdrawn",
        ListedItem("lost_row", UNIT_A, world.messages[EARLY]): "withdrawn",
        ListedItem("lost_row", UNIT_A, world.ids.msg_expired): "withdrawn",
        ListedItem("revision", UNIT_A, "claim:was"): "keep",
        ListedItem("intention", UNIT_A, "intention:hidden"): "keep",
        ListedItem("intention", UNIT_A, "intention:led"): "keep",
        ListedItem("topic", UNIT_A, "topic:hidden"): "keep",
        ListedItem("topic", UNIT_A, "topic:alone"): "keep",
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
    assert (report.tombstoned_intentions, report.tombstoned_topics) == (0, 0)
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


POST, COUNT, STATE = (f"70000000-0000-0000-0000-00000000000{n}" for n in (1, 2, 3))


async def _post(conn: AsyncConnection, *, copy: str = POST) -> tuple[str, str]:
    """One registered post with its counts. The two sides may have given its row another id."""
    ids = []
    for table, key, values in (
        (SOCIAL_ITEM, copy, {
            "person": PERSON_A, "account": "generated", "source_kind": "post", "taken_at": YOUNG,
            "caption": "Generated caption", "seen_at": YOUNG, "origin": "poll",
        }),
        (SOCIAL_ITEM_COUNT, COUNT, {"likes": 2, "likes_hidden": False}),
    ):
        graph_id = item_graph_id(table.name, (key,), UNIT_A)
        await _reg(conn, graph_id, UNIT_A, "item", table.name, YOUNG)
        await conn.execute(sa.insert(table).values(
            id=key, network="instagram", item_id="post-withdrawn", graph_id=graph_id, **values,
            **_plane(UNIT_A, "item", "observed", "live", "SqlSocialStreamStore", YOUNG,
                     exposure="external", identities=[PERSON_A]),
        ))
        ids.append(graph_id)
    return ids[0], ids[1]


@pytest.mark.parametrize(("state", "pruned", "paired"), [
    ("gone", (), False),
    ("hidden", (SOCIAL_ITEM_STATE,), False),
    ("gone", (SOCIAL_ITEM_STATE, SOCIAL_ITEM), False),
    ("gone", (), True),
    ("place", (), False),
])
async def test_a_post_taken_down_by_a_later_state_is_withdrawn(
    world, state, pruned, paired,
) -> None:
    """The post's own row doesn't change, and the finished copy never saw the new state."""
    async with world.source.begin() as conn:
        old, _ = await _post(conn)
    async with world.target.begin() as conn:
        post, count = await _post(conn, copy="70000000-0000-0000-0000-000000000009" if paired
                                  else POST)
        await _claim(conn, "claim:post", cites=[post])
        await _claim(conn, "claim:count", cites=[count])
        await conn.execute(sa.insert(SOCIAL_ITEM_STATE).values(
            id=STATE, network="instagram", item_id="post-withdrawn", source_state=state,
        ))
        for table in pruned:
            await conn.execute(sa.delete(table).where(table.c.item_id == "post-withdrawn"))
    report = await _settle(world, translations={
        **world.translations, **({(UNIT_A, old): post} if paired else {}),
    })
    assert ListedItem("lost_row", UNIT_A, old) not in report.listed
    readable = await _readable_claims(world.target)
    assert readable == KEPT_CLAIMS | ({"claim:post", "claim:count"} if state == "place" else set())


PAGE = "https://example.invalid/page"


async def _page(conn: AsyncConnection, expires) -> str:
    page = item_graph_id("fetched_pages", (ROOM_A, PAGE), UNIT_A)
    await _reg(conn, page, UNIT_A, "item", "fetched_pages", YOUNG)
    await conn.execute(sa.insert(FETCHED_PAGES).values(
        conversation_id=ROOM_A, url=PAGE, blob_key="generated", fetched_at=YOUNG,
        expires_at=expires, graph_id=page,
        **_plane(UNIT_A, "item", "observed", "live", "SqlFetchedPageStore", YOUNG,
                 exposure="external"),
    ))
    return page


@pytest.mark.parametrize(("expires", "removed", "expired"), [
    (YOUNG + DAY, None, True),
    (YOUNG + DAY, YOUNG + 2 * DAY, True),
    (YOUNG + 3 * DAY, YOUNG + 2 * DAY, False),
    (STOP + DAY, None, False),
])
async def test_a_page_expires_at_its_own_time(world, expires, removed, expired) -> None:
    async with world.source.begin() as conn:
        page = await _page(conn, expires)
    async with world.target.begin() as conn:
        await _reg(conn, page, UNIT_A, "item", "fetched_pages", YOUNG)
        await _claim(conn, "claim:page", cites=[page])
        if removed is not None:
            await conn.execute(sa.insert(FETCHED_PAGES).values(
                conversation_id=ROOM_A, url=PAGE, blob_key="generated", fetched_at=YOUNG,
                expires_at=expires,
            ))
            await conn.execute(sa.delete(FETCHED_PAGES).where(FETCHED_PAGES.c.url == PAGE))
            await conn.execute(sa.update(ROW_HISTORY).where(
                ROW_HISTORY.c.table_name == "fetched_pages", ROW_HISTORY.c.op == "delete",
            ).values(recorded_at=removed))
    report = await _settle(world)
    assert (ListedItem("lost_row", UNIT_A, page) in report.listed) is not expired
    assert ("claim:page" in await _readable_claims(world.target)) is expired


async def test_a_unit_that_holds_only_topics_is_settled(world) -> None:
    unit = "generated-unit-topics"
    number = 250
    for engine in (world.source, world.target):
        async with engine.begin() as conn:
            message = await _insert_message(conn, number, unit, "Generated words", number, YOUNG)
    async with world.target.begin() as conn:
        for graph_id, kind, table in (
            ("topic:only", "entity", "entity"), ("edge:only", "edge", "edge"),
        ):
            await _reg(conn, graph_id, unit, kind, table, T0)
        detail = {"reasoning": "told", "confidence": "high"}
        await conn.execute(sa.insert(ENTITY).values(id="topic:only", name="Generated", **_plane(
            unit, "entity", "inferred", "admitted", "Admission", T0, **detail,
        )))
        await conn.execute(sa.insert(EDGE).values(
            id="edge:only", type="cites", src_id="topic:only", dst_id=message,
            **_plane(unit, "edge", "inferred", "live", "Admission", T0, **detail),
        ))
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == number).values(hidden_at=1))
    report = await _settle(world)
    assert ListedItem("topic", unit, "topic:only") in report.unruled
    async with world.target.connect() as conn:
        assert (await conn.execute(sa.select(ENTITY.c.state, ENTITY.c.name).where(
            ENTITY.c.id == "topic:only",
        ))).one() == ("tombstoned", None)


async def _forget(conn: AsyncConnection, *targets: str) -> None:
    await _reg(conn, "item:forget-more", UNIT_A, "item", "forget_request", YOUNG)
    await conn.execute(sa.insert(FORGET_REQUEST).values(
        author=PERSON_A, targets=list(targets), delete_now=False, graph_id="item:forget-more",
        **_plane(UNIT_A, "item", "observed", "live", "MemoryIntake", YOUNG),
    ))


@pytest.mark.parametrize("withdrawn", [None, "hide", "forget"])
async def test_media_leaves_with_another_message_that_carried_the_same_bytes(
    world, withdrawn,
) -> None:
    """Nothing is derived again for either message, and the cited one is itself still readable."""
    digest, other, cited = "e" * 64, 260, 261
    attached = json.dumps([{"sha256": digest, "media_type": "image/png", "size": 8}])
    ids = {}
    for engine in (world.source, world.target):
        async with engine.begin() as conn:
            for number in (other, cited):
                ids[number] = await _insert_message(
                    conn, number, UNIT_A, "Generated photo", number, YOUNG,
                )
            await conn.execute(sa.update(MESSAGES).where(
                MESSAGES.c.id.in_((other, cited)),
            ).values(media_json=attached))
    photo = item_graph_id("media_item", (cited, digest), UNIT_A)
    async with world.source.begin() as conn:
        await _reg(conn, photo, UNIT_A, "item", "media_item", YOUNG)
        await conn.execute(sa.insert(MEDIA_ITEM).values(
            message_id=cited, sha256=digest, media_type="image/png", graph_id=photo,
            **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", YOUNG,
                     exposure="external"),
        ))
    async with world.target.begin() as conn:
        await _reg(conn, photo, UNIT_A, "item", "media_item", YOUNG)
        await _claim(conn, "claim:photo", cites=[photo])
        if withdrawn == "hide":
            await conn.execute(sa.update(MESSAGES).where(
                MESSAGES.c.id == other,
            ).values(hidden_at=1))
        if withdrawn == "forget":
            await _forget(conn, ids[other])
    await _settle(world)
    assert ("claim:photo" in await _readable_claims(world.target)) is (withdrawn is None)


async def _stay(conn: AsyncConnection, graph_id: str, key: int) -> None:
    build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
        code_version="t", params_sha256=graph_id, status="superseded", through_ms=2,
    ).returning(ROLLUP_BUILD.c.id))
    await _reg(conn, graph_id, UNIT_A, "aggregate", "presence_stays", YOUNG)
    await conn.execute(sa.insert(PRESENCE_STAYS).values(
        id=key, subject_id=PERSON_A, person_id=PERSON_A, circle_id="generated", started_ts=1,
        ended_ts=2, lat=1.0, lng=2.0, radius_m=3.0, fix_count=1, build_id=build,
        build_lineage=[], graph_id=graph_id, **_plane(
            UNIT_A, "aggregate", "computed", "live", "SqlMobilityStore", YOUNG,
            exposure="location",
        ),
    ))


@pytest.mark.parametrize(("marked", "reused", "stands"), [
    (None, False, True), ("source", False, False), ("target", False, False),
    ("target", True, True),
])
async def test_a_missing_aggregate_built_from_withdrawn_input_is_withdrawn(
    world, marked, reused, stands,
) -> None:
    key = 9_000
    async with world.source.begin() as conn:
        await _stay(conn, "agg:stay", key)
    async with world.target.begin() as conn:
        await _reg(conn, "agg:stay", UNIT_A, "aggregate", "presence_stays", YOUNG)
        await _claim(conn, "claim:stay", cites=["agg:stay"])
        if reused:
            await _stay(conn, "agg:other-stay", key)
    if marked is not None:
        async with getattr(world, marked).begin() as conn:
            await conn.execute(sa.insert(GRAPH_AGGREGATE_REVOCATION).values(
                unit=UNIT_A, family="presence_stays", native_key=str(key), build_id=1,
                revoked_at=YOUNG, restored=False,
            ))
    await _settle(world)
    assert ("claim:stay" in await _readable_claims(world.target)) is stands


async def test_a_forgotten_message_takes_its_exchange_and_its_expired_edit(world) -> None:
    edit = item_graph_id("message_edit", (303,), UNIT_A)
    async with world.target.begin() as conn:
        said = await _insert_message(conn, 270, UNIT_A, "Generated words", 270, YOUNG)
    async with world.source.begin() as conn:
        await _insert_message(conn, 270, UNIT_A, "Generated words", 270, YOUNG)
        alone = await _exchange(conn, [(270, said)])
        await _reg(conn, edit, UNIT_A, "item", "message_edit", YOUNG)
        await conn.execute(sa.insert(MESSAGE_EDIT).values(
            id=303, message_id=FORGOTTEN, body="Generated edit", ts=303, raw_json="{}",
            created_at=YOUNG.isoformat(), graph_id=edit,
            **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", YOUNG,
                     exposure="external"),
        ))
    async with world.target.begin() as conn:
        await _reg(conn, alone, UNIT_A, "aggregate", "graph_exchange", YOUNG)
        await _claim(conn, "claim:exchange", cites=[alone])
        await _reg(conn, edit, UNIT_A, "item", "message_edit", YOUNG)
        await _claim(conn, "claim:forgotten-edit", cites=[edit])
        await _forget(conn, said)
    await _settle(world)
    readable = await _readable_claims(world.target)
    assert readable.isdisjoint({"claim:exchange", "claim:forgotten-edit"})


@pytest.mark.parametrize("forgotten", [False, True])
async def test_an_expired_page_someone_asked_to_forget_is_withdrawn(world, forgotten) -> None:
    async with world.source.begin() as conn:
        page = await _page(conn, YOUNG + DAY)
    async with world.target.begin() as conn:
        await _reg(conn, page, UNIT_A, "item", "fetched_pages", YOUNG)
        await _claim(conn, "claim:page", cites=[page])
        if forgotten:
            await _forget(conn, page)
    await _settle(world)
    assert ("claim:page" in await _readable_claims(world.target)) is not forgotten


async def _tie(conn: AsyncConnection, graph_id: str, at_ms: int) -> None:
    """A weekly tie built from the room's messages around one moment."""
    build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
        code_version="t", params_sha256=graph_id, status="superseded", through_ms=999,
    ).returning(ROLLUP_BUILD.c.id))
    await _reg(conn, graph_id, UNIT_A, "aggregate", "rollup_tie", YOUNG)
    await conn.execute(sa.insert(ROLLUP_TIE).values(
        build_id=build, build_lineage=[["message", None, f"signal:{ROOM_A}"]], as_of_ms=999,
        valid_from_ms=at_ms, valid_to_ms=at_ms, person_a="a", person_b="b", iso_week="2026-W01",
        replies_ab=1, replies_ba=0, mentions_ab=0, mentions_ba=0, reactions_ab=0,
        reactions_ba=0, colocation_ms=0, graph_id=graph_id,
        **_plane(UNIT_A, "aggregate", "computed", "live", "SqlRollups", YOUNG,
                 exposure="external"),
    ))


async def _copy_state(engine: AsyncEngine) -> dict[str, object]:
    async with engine.connect() as conn:
        state: dict[str, object] = {
            table: await conn.scalar(sa.text(f"SELECT count(*) FROM {table}"))  # noqa: S608
            for table in ("forget_request", "registry", "graph_aggregate_revocation",
                          "graph_media_revocation", "graph_claim_revocation", "row_history")
        }
        state["sequences"] = dict((await conn.execute(sa.text(
            "SELECT sequencename, last_value FROM pg_sequences",
        ))).tuples().all())
        return state


async def test_a_rollup_over_a_withdrawn_message_goes_and_the_copy_is_left_as_it_was(
    world,
) -> None:
    """Production rebuilds a rollup in the normal course too, so its absence says nothing."""
    async with world.source.begin() as conn:
        await _tie(conn, "agg:tie", HIDDEN)
        await _tie(conn, "agg:fine", 5)
    async with world.target.begin() as conn:
        for name in ("agg:tie", "agg:fine"):
            await _reg(conn, name, UNIT_A, "aggregate", "rollup_tie", YOUNG)
            await _claim(conn, f"claim:{name[4:]}", cites=[name])
    before = await _copy_state(world.source)
    await _settle(world)
    readable = await _readable_claims(world.target)
    assert "claim:tie" not in readable
    assert "claim:fine" in readable
    after = await _copy_state(world.source)
    moved = after.pop("sequences")
    kept = before.pop("sequences")
    assert after == before
    assert all((moved[name] or 0) >= (position or 0) for name, position in kept.items())


async def test_a_retired_aggregate_keeps_the_mark_production_gave_it(world) -> None:
    for engine in (world.source, world.target):
        async with engine.begin() as conn:
            await _stay(conn, "agg:stay", 9_000)
    async with world.target.begin() as conn:
        await conn.execute(sa.update(PRESENCE_STAYS).where(PRESENCE_STAYS.c.id == 9_000).values(
            state="tombstoned",
        ))
        await _claim(conn, "claim:stay", cites=["agg:stay"])
        await conn.execute(sa.insert(GRAPH_AGGREGATE_REVOCATION).values(
            unit=UNIT_A, family="presence_stays", native_key="9000", build_id=1,
            revoked_at=YOUNG, restored=False,
        ))
    await _settle(world)
    assert "claim:stay" not in await _readable_claims(world.target)


@pytest.mark.parametrize("left", [False, True])
async def test_media_goes_with_bytes_production_withdrew_from_another_message(
    world, left: bool,
) -> None:
    """The bytes left with a message the finished copy never had, also where the copy let go."""
    digest, other, cited = "e" * 64, 260, 261
    attached = json.dumps([{"sha256": digest, "media_type": "image/png", "size": 8}])
    async with world.target.begin() as conn:
        await _insert_message(conn, other, UNIT_A, "Generated", other, YOUNG)
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == other).values(
            media_json=attached,
        ))
    photo = item_graph_id("media_item", (cited, digest), UNIT_A)
    async with world.source.begin() as conn:
        await _insert_message(conn, other, UNIT_A, "Generated", other, YOUNG)
        await _insert_message(conn, cited, UNIT_A, "Generated", cited, OLD)
        await _reg(conn, photo, UNIT_A, "item", "media_item", YOUNG)
        await conn.execute(sa.insert(MEDIA_ITEM).values(
            message_id=cited, sha256=digest, media_type="image/png", graph_id=photo,
            **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", YOUNG,
                     exposure="external"),
        ))
        if left:
            await conn.execute(sa.delete(MEDIA_ITEM).where(MEDIA_ITEM.c.graph_id == photo))
    async with world.target.begin() as conn:
        await _reg(conn, photo, UNIT_A, "item", "media_item", YOUNG)
        await _claim(conn, "claim:photo", cites=[photo])
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == other).values(
            hidden_at=1,
        ))
    await _settle(world)
    assert "claim:photo" not in await _readable_claims(world.target)


async def test_a_derived_row_nothing_in_the_copy_explains_is_listed(world) -> None:
    async with world.target.begin() as conn:
        await _reg(conn, "agg:unknown", UNIT_A, "aggregate", "rollup_tie", YOUNG)
        await _claim(conn, "claim:unknown", cites=["agg:unknown"])
    item = ListedItem("lost_row", UNIT_A, "agg:unknown")
    report = await _settle(world)
    assert item in report.unruled
    assert "claim:unknown" not in await _readable_claims(world.target)


async def test_readings_and_fixes_production_pruned_leave_their_coverage(world) -> None:
    at, later = 1_700_000_000_000, 1_700_000_060_000
    reading = {"source": "generated", "event": "poll", "outcome": "ok"}
    fix = {"circle_id": "generated", "lat": 1.0, "lng": 2.0, "wire_state": "{}",
           "recorded_at": 1_700_000_000_000}
    async with world.source.begin() as conn:
        await conn.execute(sa.insert(SOURCE_HEALTH), [
            {"id": 9_001, "at_ms": at, "units": [UNIT_A, UNIT_B], **reading},
            {"id": 9_002, "at_ms": later, "units": [UNIT_A], **reading},
            {"id": 9_003, "at_ms": later, "units": [UNIT_A], **reading},
        ])
        await conn.execute(sa.insert(PRESENCE_FIXES), [
            {"id": 9_001, "unit": UNIT_A, "person_id": PERSON_A, "ts": at, **fix},
            {"id": 9_002, "unit": None, "person_id": PERSON_A, "ts": at, **fix},
        ])
    async with world.target.begin() as conn:
        await conn.execute(sa.insert(SOURCE_HEALTH), [
            # The same id under another time is another reading.
            {"id": 9_002, "at_ms": at, "units": [UNIT_A], **reading},
            {"id": 9_003, "at_ms": later, "units": [UNIT_A], **reading},
        ])
    await _settle(world)
    e = EXPIRED_COVERAGE.c
    async with world.target.connect() as conn:
        rows = set((await conn.execute(sa.select(e.unit, e.source, e.identity, e["from"], e["to"])
                    .where(e.source.in_(("source_health", "presence_fixes"))))).tuples())
    first, last = (datetime.fromtimestamp(ms / 1000, tz=UTC) for ms in (at, later))
    assert rows == {
        (UNIT_A, "source_health", None, first, last),
        (UNIT_B, "source_health", None, first, first),
        (UNIT_A, "presence_fixes", PERSON_A, first, first),
    }


@pytest.mark.parametrize(("member", "stands"), [(KEPT, True), (HIDDEN, False)])
async def test_an_exchange_the_copy_let_go_is_judged_by_its_members(
    world, member, stands,
) -> None:
    async with world.source.begin() as conn:
        # Production let the first message expire: that withdraws nothing.
        gone = await _exchange(conn, [
            (EXPIRED, world.messages[EXPIRED]), (member, world.messages[member]),
        ])
        await conn.execute(sa.delete(GRAPH_EXCHANGE).where(GRAPH_EXCHANGE.c.graph_id == gone))
    async with world.target.begin() as conn:
        await _reg(conn, gone, UNIT_A, "aggregate", "graph_exchange", YOUNG)
        await _claim(conn, "claim:let-go", cites=[gone])
    report = await _settle(world)
    assert ListedItem("lost_row", UNIT_A, gone) not in report.listed
    assert ("claim:let-go" in await _readable_claims(world.target)) is stands


@pytest.mark.parametrize(("message", "stands"), [(SEEN, True), (HIDDEN, False)])
async def test_media_the_copy_let_go_is_judged_by_its_message(world, message, stands) -> None:
    digest = "f" * 64
    photo = item_graph_id("media_item", (message, digest), UNIT_A)
    async with world.source.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == message).values(
            media_json=json.dumps([{"sha256": digest, "media_type": "image/png", "size": 8}]),
        ))
        await _reg(conn, photo, UNIT_A, "item", "media_item", YOUNG)
        await conn.execute(sa.insert(MEDIA_ITEM).values(
            message_id=message, sha256=digest, media_type="image/png", graph_id=photo,
            **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", YOUNG,
                     exposure="external"),
        ))
        await conn.execute(sa.delete(MEDIA_ITEM).where(MEDIA_ITEM.c.graph_id == photo))
    async with world.target.begin() as conn:
        await _reg(conn, photo, UNIT_A, "item", "media_item", YOUNG)
        await _claim(conn, "claim:photo", cites=[photo])
    report = await _settle(world)
    assert ListedItem("lost_row", UNIT_A, photo) not in report.listed
    assert ("claim:photo" in await _readable_claims(world.target)) is stands


async def test_a_forget_request_on_a_derived_row_itself_withdraws_it(world) -> None:
    """Production can name a rollup outright: no message of it was withdrawn."""
    async with world.source.begin() as conn:
        await _tie(conn, "agg:named", 5)
    async with world.target.begin() as conn:
        await _reg(conn, "agg:named", UNIT_A, "aggregate", "rollup_tie", YOUNG)
        await _claim(conn, "claim:named", cites=["agg:named"])
        await _reg(conn, "item:forget-named", UNIT_A, "item", "forget_request", YOUNG)
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            author=PERSON_A, targets=["agg:named"], delete_now=False,
            graph_id="item:forget-named",
            **_plane(UNIT_A, "item", "observed", "live", "MemoryIntake", YOUNG),
        ))
    await _settle(world)
    assert "claim:named" not in await _readable_claims(world.target)


@pytest.mark.parametrize(("hidden", "kept_by"), [
    (False, "both"), (True, "both"), (True, "production"), (False, "none"),
])
async def test_a_message_both_sides_pruned_is_judged_by_its_history(
    world, hidden: bool, kept_by: str,
) -> None:
    """Retention took it from both, so only history says it was hidden, or nothing does."""
    number = 270
    graph_id = ""
    for engine in (world.source, world.target):
        kept = kept_by == "both" or (kept_by == "production" and engine is world.target)
        async with engine.begin() as conn:
            if not kept:
                await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
            graph_id = await _insert_message(conn, number, UNIT_A, "Generated", number, OLD)
            if hidden and engine is world.target:
                await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == number).values(
                    hidden_at=int(OLD.timestamp() * 1000),
                ))
            await conn.execute(sa.delete(MESSAGES).where(MESSAGES.c.id == number))
    async with world.target.begin() as conn:
        await _claim(conn, "claim:pruned", cites=[graph_id])
    report = await _settle(world)
    unexplained = kept_by == "none"
    assert (ListedItem("lost_row", UNIT_A, graph_id) in report.listed) is unexplained
    assert ("claim:pruned" in await _readable_claims(world.target)) is not (
        hidden or unexplained
    )


@pytest.mark.parametrize("forgotten", [None, "edit", "message"])
async def test_a_forgotten_edit_takes_the_rollup_over_it(world, forgotten) -> None:
    """Production forgets an edit, not its message: only the edit's moment lies in the tie."""
    number, parent = 310, 280
    edit = item_graph_id("message_edit", (number,), UNIT_A)
    message = ""
    for engine in (world.source, world.target):
        async with engine.begin() as conn:
            message = await _insert_message(conn, parent, UNIT_A, "Generated", parent, YOUNG)
            await _reg(conn, edit, UNIT_A, "item", "message_edit", YOUNG)
            await conn.execute(sa.insert(MESSAGE_EDIT).values(
                id=number, message_id=parent, body="Generated edit", ts=number, raw_json="{}",
                created_at=YOUNG.isoformat(), graph_id=edit,
                **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", YOUNG,
                         exposure="external"),
            ))
    async with world.source.begin() as conn:
        await _tie(conn, "agg:edit-tie", number)
    async with world.target.begin() as conn:
        await _reg(conn, "agg:edit-tie", UNIT_A, "aggregate", "rollup_tie", YOUNG)
        await _claim(conn, "claim:edittie", cites=["agg:edit-tie"])
        if forgotten is not None:
            await _forget(conn, edit if forgotten == "edit" else message)
    report = await _settle(world)
    assert ListedItem("lost_row", UNIT_A, edit) not in report.listed
    assert ("claim:edittie" in await _readable_claims(world.target)) is (forgotten is None)


@pytest.mark.parametrize("production", ["kept", "hidden", "hidden-pruned", "hidden-unrecorded"])
async def test_a_message_the_copy_pruned_still_takes_the_rollup_over_it(
    world, production: str,
) -> None:
    """The copy let the message go, so only its history says which rollup it went into."""
    number = 280
    for engine in (world.source, world.target):
        async with engine.begin() as conn:
            await _insert_message(conn, number, UNIT_A, "Generated", number, OLD)
    async with world.source.begin() as conn:
        await _tie(conn, "agg:pruned-tie", number)
        await conn.execute(sa.delete(MESSAGES).where(MESSAGES.c.id == number))
    async with world.target.begin() as conn:
        if production == "hidden-unrecorded":
            await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
        if production != "kept":
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == number).values(
                hidden_at=int(OLD.timestamp() * 1000),
            ))
        if production == "hidden-unrecorded":
            await conn.execute(sa.text("SET LOCAL nora.row_history = 'on'"))
        if production == "hidden-pruned":
            await conn.execute(sa.delete(MESSAGES).where(MESSAGES.c.id == number))
        await _reg(conn, "agg:pruned-tie", UNIT_A, "aggregate", "rollup_tie", YOUNG)
        await _claim(conn, "claim:prunedtie", cites=["agg:pruned-tie"])
    await _settle(world)
    assert ("claim:prunedtie" in await _readable_claims(world.target)) is (production == "kept")


async def test_the_trace_marks_rollups_even_where_history_is_off_by_default(world) -> None:
    async with world.source.begin() as conn:
        await _tie(conn, "agg:quiet", HIDDEN)
        database = await conn.scalar(sa.text("SELECT current_database()"))
        await conn.execute(sa.text(f'ALTER DATABASE "{database}" SET nora.row_history = \'off\''))
    await world.source.dispose()
    async with world.target.begin() as conn:
        await _reg(conn, "agg:quiet", UNIT_A, "aggregate", "rollup_tie", YOUNG)
        await _claim(conn, "claim:quiet", cites=["agg:quiet"])
    await _settle(world)
    assert "claim:quiet" not in await _readable_claims(world.target)


@pytest.mark.parametrize("hidden", [False, True])
async def test_media_of_a_message_both_sides_pruned_follows_its_hiding(world, hidden) -> None:
    number, digest = 290, "d" * 64
    attached = json.dumps([{"sha256": digest, "media_type": "image/png", "size": 8}])
    photo = item_graph_id("media_item", (number, digest), UNIT_A)
    for engine in (world.source, world.target):
        async with engine.begin() as conn:
            await _insert_message(conn, number, UNIT_A, "Generated", number, OLD)
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == number).values(
                media_json=attached,
            ))
    async with world.source.begin() as conn:
        await _reg(conn, photo, UNIT_A, "item", "media_item", YOUNG)
        await conn.execute(sa.insert(MEDIA_ITEM).values(
            message_id=number, sha256=digest, media_type="image/png", graph_id=photo,
            **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", YOUNG,
                     exposure="external"),
        ))
        await conn.execute(sa.delete(MEDIA_ITEM).where(MEDIA_ITEM.c.graph_id == photo))
        await conn.execute(sa.delete(MESSAGES).where(MESSAGES.c.id == number))
    async with world.target.begin() as conn:
        if hidden:
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == number).values(
                hidden_at=int(OLD.timestamp() * 1000),
            ))
        await conn.execute(sa.delete(MESSAGES).where(MESSAGES.c.id == number))
        await _reg(conn, photo, UNIT_A, "item", "media_item", YOUNG)
        await _claim(conn, "claim:old-photo", cites=[photo])
    await _settle(world)
    assert ("claim:old-photo" in await _readable_claims(world.target)) is not hidden


@pytest.mark.parametrize("production", ["kept", "forgot-its-copy", "took-down"])
async def test_a_paired_post_production_withdrew_is_traced(world, production) -> None:
    """Production holds the post under its own id: its withdrawal must still reach the copy's."""
    async with world.source.begin() as conn:
        old, _ = await _post(conn)
    async with world.target.begin() as conn:
        post, _ = await _post(conn, copy="70000000-0000-0000-0000-000000000009")
        if production == "forgot-its-copy":
            await _forget(conn, post)
        if production == "took-down":
            await conn.execute(sa.insert(SOCIAL_ITEM_STATE).values(
                id=STATE, network="instagram", item_id="post-withdrawn", source_state="gone",
            ))
    async with world.source.connect() as source, world.target.connect() as target:
        changes = await compare_items(
            source, target, stop=STOP, horizon_days=HORIZON,
            translations={**world.translations, (UNIT_A, old): post}, rulings=Rulings(),
        )
    assert changes.standing.get((UNIT_A, old)) == (None if production == "kept" else "withdrawn")


@pytest.mark.parametrize(("withdrawn", "message_pruned"), [
    (None, False), ("forgot", False), (None, True), ("forgot", True), ("hid", False),
    ("hid", True),
])
async def test_an_edit_the_copy_pruned_follows_its_withdrawn_message(
    world, withdrawn, message_pruned,
) -> None:
    """Edits have their own horizon, so the copy may prune them while their message stays."""
    parent, edits = 281, (311, 312)
    message = ""
    for engine in (world.source, world.target):
        async with engine.begin() as conn:
            message = await _insert_message(conn, parent, UNIT_A, "Generated", parent, YOUNG)
            for number in edits:
                edit = item_graph_id("message_edit", (number,), UNIT_A)
                await _reg(conn, edit, UNIT_A, "item", "message_edit", YOUNG)
                await conn.execute(sa.insert(MESSAGE_EDIT).values(
                    id=number, message_id=parent, body="Generated edit", ts=number,
                    raw_json="{}", created_at=YOUNG.isoformat(), graph_id=edit,
                    **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", YOUNG,
                             exposure="external"),
                ))
    moments = (parent, *edits)
    async with world.source.begin() as conn:
        for at in moments:
            await _tie(conn, f"agg:pruned-tie-{at}", at)
        await conn.execute(sa.delete(MESSAGE_EDIT).where(MESSAGE_EDIT.c.id.in_(edits)))
        if message_pruned:
            await conn.execute(sa.delete(MESSAGES).where(MESSAGES.c.id == parent))
    async with world.target.begin() as conn:
        for at in moments:
            await _reg(conn, f"agg:pruned-tie-{at}", UNIT_A, "aggregate", "rollup_tie", YOUNG)
            await _claim(conn, f"claim:pruned-tie-{at}", cites=[f"agg:pruned-tie-{at}"])
        if withdrawn == "forgot":
            await _forget(conn, message)
        elif withdrawn == "hid":
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == parent).values(
                hidden_at=int((STOP - DAY).timestamp() * 1000),
            ))
    await _settle(world)
    readable = await _readable_claims(world.target)
    assert {f"claim:pruned-tie-{at}" for at in moments} & readable == (
        set() if withdrawn else {f"claim:pruned-tie-{at}" for at in moments}
    )


@pytest.mark.parametrize(("retire", "hide", "stands"), [
    (False, True, False), (True, False, True), (True, True, False),
])
async def test_an_exchange_the_copy_retired_keeps_its_members(world, retire, hide, stands) -> None:
    """Retiring an exchange keeps its row but clears its members."""
    ids = {}
    for engine in (world.source, world.target):
        async with engine.begin() as conn:
            for number in (400, 401):
                ids[number] = await _insert_message(
                    conn, number, UNIT_A, f"Generated {number}", number, YOUNG,
                )
    async with world.source.begin() as conn:
        retired = await _exchange(conn, [(400, ids[400]), (401, ids[401])])
        if retire:
            await conn.execute(sa.update(GRAPH_EXCHANGE).where(
                GRAPH_EXCHANGE.c.graph_id == retired,
            ).values(state="tombstoned", text="", members=[]))
    async with world.target.begin() as conn:
        await _reg(conn, retired, UNIT_A, "aggregate", "graph_exchange", YOUNG)
        await _claim(conn, "claim:retired", cites=[retired])
        if hide:
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == 401).values(
                hidden_at=int((STOP - DAY).timestamp() * 1000),
            ))
    await _settle(world)
    assert ("claim:retired" in await _readable_claims(world.target)) is stands


@pytest.mark.parametrize("case", ["held", "state-let-go", "observation-pruned", "other-kind"])
@pytest.mark.parametrize("forgotten", [False, True])
async def test_an_object_state_goes_with_an_observation_it_folded(world, case, forgotten) -> None:
    """No rule marks an object's state, so the observations folded into it decide."""
    observation = item_graph_id("platform_observation", (7001,), UNIT_A)
    ref = {"platform": "signal", "account_key": "generated", "conversation_id": ROOM_A,
           "thread": "", "source_kind": "reaction", "object_ref": "generated-object"}
    seen = {**ref, "source_kind": "message_metadata"} if case == "other-kind" else ref
    for engine in (world.source, world.target):
        async with engine.begin() as conn:
            await _reg(conn, observation, UNIT_A, "item", "platform_observation", YOUNG)
            await conn.execute(sa.insert(PLATFORM_OBSERVATION).values(
                id=7001, contract=1, event_id="generated-event", source_digest="d" * 64,
                operation="add", actor_status="known", received_ms=1, time_quality="upstream",
                payload={"emoji": "generated"}, coverage={}, occurred_ms=1, graph_id=observation,
                **seen, **_plane(UNIT_A, "item", "observed", "live", "SqlObservationStore", YOUNG,
                                 exposure="external"),
            ))
    async with world.source.begin() as conn:
        await _reg(conn, "agg:object", UNIT_A, "aggregate", "platform_object_state", YOUNG)
        await conn.execute(sa.insert(PLATFORM_OBJECT_STATE).values(
            id=7101, source_state={"emoji": "generated"}, applied=1, head_observation_id=7001,
            graph_id="agg:object", **ref,
            **_plane(UNIT_A, "aggregate", "computed", "live", "SqlObservationStore", YOUNG,
                     exposure="external"),
        ))
        if case == "state-let-go":
            await conn.execute(sa.delete(PLATFORM_OBJECT_STATE))
        elif case == "observation-pruned":
            await conn.execute(sa.delete(PLATFORM_OBSERVATION))
    async with world.target.begin() as conn:
        await _reg(conn, "agg:object", UNIT_A, "aggregate", "platform_object_state", YOUNG)
        await _claim(conn, "claim:object", cites=["agg:object"])
        if forgotten:
            await _forget(conn, observation)
    # Even an operator who rules the let-go state expired can't keep it past a withdrawal.
    await _settle(world, Rulings({ListedItem("lost_row", UNIT_A, "agg:object"): "expired"}))
    assert ("claim:object" in await _readable_claims(world.target)) is not (
        forgotten and case != "other-kind"
    )
