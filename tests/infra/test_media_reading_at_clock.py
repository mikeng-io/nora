"""A media item's reading is joined once, and at a past clock only as proven then."""

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from alembic import command

from nora.agent.social_read import render_items
from nora.infra.sql.history import CAPTURE_SETTING
from nora.infra.sql.migrations_runner import alembic_config
from nora.infra.sql.schema import MEDIA_OBJECTS, ROW_HISTORY
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.subject.sandbox_apply_time import apply_time_receipt, measure_apply_times
from tests.infra.test_media_item_search import _append_scenario_visual
from tests.infra.test_retrieval_scope import AT, PERSON, READ, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_social_stream_store import item

#: 0068 dates a media_objects backfill version at the object's birth.
BIRTH = datetime(1970, 1, 1, 0, 0, 0, 1000, tzinfo=UTC)
#: The fixture's apply time: its earliest captured media_objects version.
APPLY = AT + timedelta(hours=1)
MINUTE = timedelta(minutes=1)


def _digest(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def _object(sha256: str, title: str) -> dict:
    return {
        "sha256": sha256, "media_type": "image/png", "size": 8, "source": "inbound",
        "title": title, "description": f"{title}, described", "content": "",
        "describe_model": None, "provenance": {}, "created_at_ms": 1,
    }


async def _reading_history(engine, sha256: str, versions) -> None:
    """Write `sha256`'s head and its chain: (op, recorded_at, title), oldest first."""
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        previous = None
        for op, recorded_at, title in versions:
            version = await conn.scalar(sa.text("SELECT nextval('row_history_id_seq')"))
            if previous is not None:
                await conn.execute(sa.update(ROW_HISTORY).where(
                    ROW_HISTORY.c.id == previous,
                ).values(superseded_at=recorded_at, superseded_by=version))
            await conn.execute(sa.insert(ROW_HISTORY).values(
                id=version, table_name="media_objects", row_key={"sha256": sha256}, op=op,
                image=_object(sha256, title), recorded_at=recorded_at,
            ))
            previous = version
        if versions[-1][0] != "delete":
            await conn.execute(sa.insert(MEDIA_OBJECTS).values(_object(sha256, versions[-1][2])))


async def _visual(scenario, name: str, *, media_type: str = "image/png") -> str:
    sha256 = _digest(name)
    await _append_scenario_visual(scenario, ROOM, PERSON, sha256, media_type=media_type)
    async with scenario.engine.connect() as conn:
        return await conn.scalar(sa.text(
            "SELECT graph_id FROM media_item WHERE sha256 = :sha256"
        ), {"sha256": sha256})


async def _title(scenario, graph_id: str, at: datetime | None) -> str:
    bounds = (
        declaration("wake").bounds(AT) if at is None
        else declaration("wake_history").bounds(at, clock=at)
    )
    result = await scenario.service().retrieve(
        READ, RetrievalAnchors(graph_ids=(graph_id,)), bounds,
    )
    [row] = [row for row in result.rows if row.graph_id == graph_id]
    assert row.content["description"] == (
        f"{row.content['title']}, described" if row.content["title"] else ""
    )
    return row.content["title"]


async def _apply_anchor(scenario) -> None:
    """Another object captured at APPLY: the table's earliest trigger version."""
    await _reading_history(scenario.engine, _digest("anchor"), [("insert", APPLY, "Anchor")])


async def test_media_reading_backfill_live_but_not_past(scenario):
    graph_id = await _visual(scenario, "backfilled")
    await _reading_history(scenario.engine, _digest("backfilled"), [
        ("backfill", BIRTH, "Red square"),
    ])
    await _apply_anchor(scenario)

    assert await _title(scenario, graph_id, None) == "Red square"
    assert await _title(scenario, graph_id, APPLY - MINUTE) == ""


async def test_media_reading_version_in_effect_at_tau(scenario):
    graph_id = await _visual(scenario, "revised")
    first, second, removed, third = (AT + timedelta(hours=hours) for hours in (1, 2, 3, 4))
    await _reading_history(scenario.engine, _digest("revised"), [
        ("insert", first, "First look"),
        ("update", second, "Second look"),
        ("delete", removed, "Second look"),
        ("insert", third, "Third look"),
    ])

    assert await _title(scenario, graph_id, first - MINUTE) == ""
    assert await _title(scenario, graph_id, first + MINUTE) == "First look"
    assert await _title(scenario, graph_id, second + MINUTE) == "Second look"
    assert await _title(scenario, graph_id, removed + MINUTE) == ""
    assert await _title(scenario, graph_id, third + MINUTE) == "Third look"
    assert await _title(scenario, graph_id, None) == "Third look"


async def test_backfill_version_proves_only_after_apply_time(scenario):
    graph_id = await _visual(scenario, "backfilled")
    await _reading_history(scenario.engine, _digest("backfilled"), [
        ("backfill", BIRTH, "Red square"),
    ])
    await _apply_anchor(scenario)

    assert await _title(scenario, graph_id, APPLY - MINUTE) == ""
    assert await _title(scenario, graph_id, APPLY) == "Red square"
    assert await _title(scenario, graph_id, APPLY + MINUTE) == "Red square"

    # A backfill dated after the earliest captured version breaks the bound.
    await _reading_history(scenario.engine, _digest("late"), [
        ("backfill", APPLY + MINUTE, "Late backfill"),
    ])
    assert await _title(scenario, graph_id, APPLY + 2 * MINUTE) == ""
    assert await _title(scenario, graph_id, None) == "Red square"


async def _history_row(engine, table: str, op: str, recorded_at: datetime) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        await conn.execute(sa.insert(ROW_HISTORY).values(
            table_name=table, row_key={"id": f"{table}-{op}"}, op=op, image={},
            recorded_at=recorded_at,
        ))


async def test_apply_time_measured_and_receipted(scenario):
    engine = scenario.engine
    await _history_row(engine, "media_objects", "backfill", BIRTH)
    await _history_row(engine, "media_objects", "insert", APPLY)
    await _history_row(engine, "media_objects", "delete", APPLY - MINUTE)
    await _history_row(engine, "presence_stays", "update", APPLY + MINUTE)
    await _history_row(engine, "presence_trips", "backfill", BIRTH)
    await _history_row(engine, "presence_places", "insert", APPLY)
    await _history_row(engine, "presence_places", "backfill", APPLY + MINUTE)

    async with engine.connect() as conn:
        receipt = apply_time_receipt(await measure_apply_times(conn))

    assert receipt == {
        "media_objects": {"status": "ok", "apply_time": APPLY.isoformat()},
        "social_item_state": {"status": "unknown", "cause": "no_captured_version"},
        "presence_derived_places": {"status": "unknown", "cause": "no_captured_version"},
        "messages": {"status": "unknown", "cause": "no_captured_version"},
        "message_edit": {"status": "unknown", "cause": "no_captured_version"},
        "rollup_build": {"status": "unknown", "cause": "no_captured_version"},
        "presence_stays": {"status": "ok", "apply_time": (APPLY + MINUTE).isoformat()},
        "presence_trips": {"status": "unknown", "cause": "no_captured_version"},
        "presence_places": {"status": "unknown", "cause": "backfill_after_capture"},
        "rollup_colocation": {"status": "unknown", "cause": "no_captured_version"},
        "rollup_outing": {"status": "unknown", "cause": "no_captured_version"},
    }


async def test_the_version_in_effect_wins_over_a_later_recorded_one(scenario):
    graph_id = await _visual(scenario, "reordered")
    sha256 = _digest("reordered")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        later, earlier = [await conn.scalar(sa.text("SELECT nextval('row_history_id_seq')"))
                          for _ in range(2)]
        # A trigger version recorded at A_t, superseded a minute later by a 0068
        # backfill image dated at the object's birth: ordering alone picks the wrong one.
        await conn.execute(sa.insert(ROW_HISTORY), [
            {"id": later, "table_name": "media_objects", "row_key": {"sha256": sha256},
             "op": "insert", "image": _object(sha256, "Superseded look"), "recorded_at": APPLY,
             "superseded_at": APPLY + MINUTE, "superseded_by": earlier},
            {"id": earlier, "table_name": "media_objects", "row_key": {"sha256": sha256},
             "op": "backfill", "image": _object(sha256, "Held look"), "recorded_at": BIRTH,
             "superseded_at": None, "superseded_by": None},
        ])
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(_object(sha256, "Held look")))

    assert await _title(scenario, graph_id, APPLY + 2 * MINUTE) == "Held look"


async def test_search_trigger_and_engine_share_one_reading_definition(scenario):
    from sqlalchemy.dialects import postgresql

    from nora.memory.adapters.graph_search import projected_graph_search_rows
    from nora.memory.adapters.query_engine_rows import media_reading

    graph_id = await _visual(scenario, "shared")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(
            _object(_digest("shared"), "Shared look"),
        ))
    async with scenario.engine.connect() as conn:
        indexed = await conn.scalar(sa.text(
            "SELECT text FROM graph_search WHERE graph_id = :id"
        ), {"id": graph_id})
        projected = {row[0]: row[2] for row in await projected_graph_search_rows(conn, UNIT)}
        refresh = await conn.scalar(sa.text(
            "SELECT pg_get_functiondef('nora_graph_search_refresh(text,text,text)'::regprocedure)"
        ))

    assert indexed == projected[graph_id] == "Shared look Shared look, described"
    assert await _title(scenario, graph_id, None) == "Shared look"
    # One definition: the trigger reads the reading only through it, as the engine does.
    assert "nora_media_reading(" in refresh and "media_objects" not in refresh
    live = str(media_reading(sa.literal_column("item.sha256"), None).compile(
        dialect=postgresql.dialect(),
    ))
    assert live.startswith("nora_media_reading(item.sha256")


async def _indexed_text(engine, graph_id):
    async with engine.connect() as conn:
        return await conn.scalar(sa.text(
            "SELECT text FROM graph_search WHERE graph_id = :id",
        ), {"id": graph_id})


async def test_a_videos_reading_shows_everywhere(scenario):
    engine = scenario.engine
    store = SqlSocialStreamStore(engine)
    sha256 = _digest("video")
    graph_id = await _visual(scenario, "video", media_type="video/mp4")
    assert await store.insert_item(item(), person=PERSON, origin="poll", seen_at=AT,
                                   media_ref=sha256)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values({
            **_object(sha256, ""), "media_type": "video/mp4", "description": "",
            "content": "First window",
        }))
    before = await store.now()
    prefix = "The second window shows " + "雪" * 976
    caveat = "The final window was unavailable."
    async with engine.begin() as conn:
        await conn.execute(sa.update(MEDIA_OBJECTS).where(MEDIA_OBJECTS.c.sha256 == sha256)
                           .values(content=prefix + "Hidden tail"))
    assert await _indexed_text(engine, graph_id) == prefix + "…"
    async with engine.begin() as conn:
        await conn.execute(sa.update(MEDIA_OBJECTS).where(MEDIA_OBJECTS.c.sha256 == sha256)
                           .values(provenance={"media_caveat": caveat}))
    after = await store.now()
    expected = prefix + "…\n" + caveat
    assert await _indexed_text(engine, graph_id) == expected

    for bounds, description in (
        (declaration("wake").bounds(after), expected),
        (declaration("wake_history").bounds(after, clock=after), expected),
        (declaration("wake_history").bounds(before, clock=before), "First window"),
    ):
        result = await scenario.service().retrieve(READ, RetrievalAnchors(graph_ids=(graph_id,)),
                                                   bounds)
        [row] = [row for row in result.rows if row.graph_id == graph_id]
        assert row.content["description"] == description

    [post] = await store.items_of(persons=[PERSON], start=datetime(2026, 1, 1, tzinfo=UTC),
                                  end=after, limit=1)
    [reading] = post.perception
    assert reading.description == prefix + "…" and reading.caveat == caveat
    shown, _, _ = render_items([post], by="Fixture", place=False, now=after)
    assert shown[0]["seen"] == [prefix[:800] + "…\n" + caveat]
    async with engine.begin() as conn:
        await conn.execute(sa.update(MEDIA_OBJECTS).where(MEDIA_OBJECTS.c.sha256 == sha256)
                           .values(title="A video", description="A short description"))
    assert await _indexed_text(engine, graph_id) == f"A video A short description\n{caveat}"


async def test_exactly_a_thousand_characters_of_media_content_are_not_marked_cut(scenario):
    sha256 = _digest("exact content boundary")
    graph_id = await _visual(scenario, "exact content boundary", media_type="video/mp4")
    content = "雪" * 1000
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values({
            **_object(sha256, ""), "media_type": "video/mp4", "description": "", "content": content,
        }))
    assert await _indexed_text(scenario.engine, graph_id) == content


@pytest.mark.fresh_database
async def test_the_media_reading_migration_refreshes_an_existing_video_both_ways(
    scenario, clean_pg_url,
):
    cfg = alembic_config(clean_pg_url)
    command.downgrade(cfg, "0220_room_roster")
    sha256 = _digest("existing video")
    graph_id = await _visual(scenario, "existing video", media_type="video/mp4")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values({
            **_object(sha256, "Existing video"), "media_type": "video/mp4", "description": "",
            "content": "A visible pier", "provenance": {"media_caveat": "One window missing"},
        }))
    assert await _indexed_text(scenario.engine, graph_id) == "Existing video"

    command.upgrade(cfg, "head")
    assert await _indexed_text(scenario.engine, graph_id) == (
        "Existing video A visible pier\nOne window missing"
    )
    command.downgrade(cfg, "0220_room_roster")
    assert await _indexed_text(scenario.engine, graph_id) == "Existing video"
