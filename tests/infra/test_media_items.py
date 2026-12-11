"""A derived media item is a new item: its derivation raises its stimulus."""

import hashlib
import json
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus, StimulusKind
from nora.domain.media import MediaBlob
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_SEARCH,
    GRAPH_SEARCH_PLANES,
    GRAPH_STIMULUS,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_READY_INPUT
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.media_items import derivation, derive_media_items, write_media_items
from nora.infra.sql.schema import MESSAGES
from nora.subject.sandbox_index import _rebuild
from nora.subject.sandbox_trial import _refresh_graph
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

LATER = AT + timedelta(minutes=1)


def blob(graph_id: str) -> MediaBlob:
    return MediaBlob(hashlib.sha256(graph_id.encode()).hexdigest(), "image/png", 8, "generated.png")


async def visual_message(
    conn, graph_id: str, *, at, stimulus: StimulusKind | None = "strong_cue", is_nora: int = 0,
) -> int:
    """A registered message carrying one image, with the stimulus registration raised."""
    media = blob(graph_id)
    await conn.execute(sa.insert(REGISTRY).values(
        id=graph_id, unit=UNIT, kind="item", table_name="messages",
    ))
    message_id = await conn.scalar(sa.insert(MESSAGES).values(
        graph_id=graph_id, unit=UNIT, platform="signal", conversation_id=ROOM,
        conversation_type="group", origin_room=ROOM, sender_id="generated-sender",
        ts=int(at.timestamp() * 1000), occurred_at=at, asserted_at=at, valid_from=at,
        person_id=PERSON, identities=[PERSON], body="Generated photo", is_nora=is_nora,
        media_json=json.dumps([{
            "sha256": media.sha256, "media_type": media.media_type, "size": media.size,
            "filename": media.filename,
        }]),
    ).returning(MESSAGES.c.id))
    if stimulus is not None:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            UNIT, stimulus, graph_id, at, "messages", ROOM, PERSON, ("generated-cue",),
        ))
    return message_id


async def media_stimuli(engine) -> list[tuple]:
    s, m = GRAPH_STIMULUS.c, MEDIA_ITEM.c
    async with engine.connect() as conn:
        return (await conn.execute(
            sa.select(m.message_id, s.kind, s.eligible_at, s.source, s.room, s.cues)
            .select_from(GRAPH_STIMULUS.join(MEDIA_ITEM, m.graph_id == s.graph_id))
            .order_by(m.message_id),
        )).all()


async def test_media_derivation_raises_one_stimulus(scenario):
    engine = scenario.engine
    async with engine.begin() as conn:
        live = await visual_message(conn, "live-photo", at=AT)
        await write_media_items(conn, live, (blob("live-photo"),))
        own = await visual_message(conn, "own-photo", at=AT, stimulus=None, is_nora=1)
        await write_media_items(conn, own, (blob("own-photo"),))
        # A restore copies the message and its stimulus; the derivation runs over all of them.
        restored = await visual_message(conn, "restored-photo", at=LATER, stimulus="new_item")
    async with engine.begin() as conn:
        assert await derive_media_items(conn) == 1
    expected = [
        (live, "strong_cue", AT, "media_item", ROOM, ["generated-cue"]),
        (restored, "new_item", LATER, "media_item", ROOM, ["generated-cue"]),
    ]
    assert await media_stimuli(engine) == expected

    async with engine.begin() as conn:
        assert await derive_media_items(conn) == 0
        assert await derive_media_items(conn, message_id=live) == 0
    assert await media_stimuli(engine) == expected
    ready, m = GRAPH_REPLAY_READY_INPUT.c, MEDIA_ITEM.c
    async with engine.connect() as conn:
        queued = (await conn.execute(
            sa.select(m.message_id, ready.event_time, ready.source)
            .join_from(GRAPH_REPLAY_READY_INPUT, MEDIA_ITEM, m.graph_id == ready.graph_id)
            .order_by(m.message_id),
        )).all()
    assert queued == [(live, AT, "media_item"), (restored, LATER, "media_item")]


async def _migration_backfill(conn) -> None:
    for statement in derivation():  # what migration 0215's backfill runs
        await conn.execute(statement)


async def _index_rebuild(conn) -> None:
    await _rebuild(conn)  # the sandbox index's rebuild of every unit


async def _trial_refresh(conn) -> None:
    await conn.execute(sa.text(
        "CREATE TEMP TABLE trial_graph_delta (unit text, id text, source text) ON COMMIT DROP"
    ))
    await conn.execute(sa.text(
        "INSERT INTO trial_graph_delta SELECT unit, graph_id, 'media_item' FROM media_item"
    ))
    await _refresh_graph(conn)


async def _advisory_locks(conn) -> int:
    # Advisory locks last until commit; one per row filled the shared lock table.
    return await conn.scalar(sa.text(
        "SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND locktype = 'advisory'"
    ))


async def _searched_items(conn) -> list[tuple]:
    s = GRAPH_SEARCH.c
    return (await conn.execute(
        sa.select(s.unit, s.graph_id, s.text, *(s[plane] for plane in GRAPH_SEARCH_PLANES))
        .where(s.table_name == "media_item").order_by(s.graph_id),
    )).all()


@pytest.mark.parametrize(("project", "derived"), [
    (_migration_backfill, False), (derive_media_items, False),
    (_index_rebuild, True), (_trial_refresh, True),
])
async def test_media_item_backfill_holds_bounded_locks(scenario, project, derived):
    items = 500
    async with scenario.engine.begin() as conn:
        for index in range(items):
            await visual_message(conn, f"bulk-photo-{index}", at=AT, stimulus=None)
    if derived:
        async with scenario.engine.begin() as conn:
            await derive_media_items(conn)
            await conn.execute(sa.delete(GRAPH_SEARCH))
    async with scenario.engine.begin() as conn:
        await project(conn)
        held = await _advisory_locks(conn)
        searched = await _searched_items(conn)
    assert held <= 1
    assert len(searched) == items

    # The item trigger's own path, one item at a time, projects the same rows.
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.delete(GRAPH_SEARCH).where(GRAPH_SEARCH.c.table_name == "media_item"))
        await conn.execute(sa.text(
            "SELECT nora_graph_search_refresh(unit, graph_id, 'media_item') FROM media_item"
        ))
        assert await _searched_items(conn) == searched


async def test_episode_build_switch_holds_bounded_locks(scenario):
    stays = 500
    async with scenario.engine.begin() as conn:
        build = await conn.scalar(sa.text(
            "INSERT INTO rollup_build (code_version, params_sha256, status)"
            " VALUES ('generated', 'generated', 'building') RETURNING id"
        ))
        await conn.execute(sa.text(
            "INSERT INTO registry (id, unit, kind, table_name)"
            " SELECT 'stay:' || n, :unit, 'aggregate', 'presence_stays'"
            " FROM generate_series(1, :stays) n"
        ), {"unit": UNIT, "stays": stays})
        await conn.execute(sa.text(
            "INSERT INTO presence_stays (subject_id, person_id, circle_id, started_ts, ended_ts,"
            " build_id, build_lineage, graph_id, unit, lat, lng, radius_m, fix_count)"
            " SELECT :person, :person, 'generated-circle', n, n + 1, :build, '{}', 'stay:' || n,"
            " :unit, 0, 0, 1, 1 FROM generate_series(1, :stays) n"
        ), {"person": PERSON, "build": build, "unit": UNIT, "stays": stays})
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE rollup_build SET status = 'current' WHERE id = :build"
        ), {"build": build})
        held = await _advisory_locks(conn)
        searched = await conn.scalar(sa.text(
            "SELECT count(*) FROM graph_search WHERE table_name = 'presence_stays'"
        ))
    assert held <= 1
    assert searched == stays
