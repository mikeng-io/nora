"""Forgotten inputs make held Rollup windows unavailable through real tools."""

import json

import pytest
import sqlalchemy as sa

from nora.analytics.__main__ import _run_built, _tick
from nora.analytics.composition import AnalyticsDependencies
from nora.analytics.runner import CODE_VERSION
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import (
    MESSAGE_REACTION,
    MESSAGES,
    ROLLUP_BUILD,
    ROLLUP_OUTING,
    SOURCE_HEALTH,
)
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.obs.metrics import Metrics
from nora.subject import sandbox_as_of
from nora.testing import FakeRosterSource
from tests.infra.test_item_registration import _registration
from tests.integration.snapshot_rows import ROWS
from tests.integration.test_rollup_builds import _WATERMARK, _runner, _t, _ts
from tests.integration.test_rollup_read import (
    _CONTROL_ROLLUP,
    _FORGOTTEN_ROLLUP,
    DAY0,
    DAY1,
    NOW,
    _call,
    _read_daybook_pair,
    _seed_daybook_pair,
    _store_rollup_pair,
    _tool,
)
from tests.integration.test_rollup_read import engine as engine


@pytest.mark.parametrize("mode", ["live", "restored"])
async def test_held_daybook_is_unavailable_after_forget(
    engine, clean_pg_url, pg_template, tmp_path, mode,
):
    units = await _seed_daybook_pair(engine)
    before = await _read_daybook_pair(engine, tmp_path)
    assert "Messages 2." in before[0] and "Messages 1." in before[1], before
    async with engine.connect() as conn:
        cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine))
    await intake.forget(unit="friends", author="a", targets=("generated-daybook-input-0",), at=cut)
    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _):
            restored = create_sql_engine(url)
            try:
                await _check_held_daybook(restored, tmp_path, before[1])
            finally:
                await restored.dispose()
    else:
        await _check_held_daybook(engine, tmp_path, before[1])
        runner = _runner(engine, units=units)
        await runner.run(build_id=await runner.ensure_build(through_ms=_WATERMARK),
                         through_ms=_WATERMARK)
        after = await _read_daybook_pair(engine, tmp_path)
        assert "Messages 1." in after[0] and after[1] == before[1], after


async def _check_held_daybook(engine, tmp_path, control):
    elsewhere = FakeRosterSource(groups={"group-3": (frozenset({"+85200000001"}),)})
    affected = await _call(_tool(engine, tmp_path), kind="daybook", subject="Ada", interval=DAY0)
    assert affected["status"] == "unavailable" and not affected.get("rows"), affected
    unaffected = await _call(
        _tool(engine, tmp_path, room_id="group-3", roster=elsewhere),
        kind="daybook", subject="Ada", interval=DAY0,
    )
    assert unaffected["status"] == "ok" and unaffected["rows"] == [control], unaffected


@pytest.mark.parametrize("family", ["daybook", "tie"])
async def test_held_rollup_tracks_touches_outside_the_forgotten_messages_window(
    engine, tmp_path, family,
):
    target = _t(-2, 10)
    later = _t(1, 10)
    control_interval = "2026-09-07"
    async with engine.begin() as conn:
        await _rollup_message(conn, "control", "a", _t(-14, 10))
        await _rollup_message(conn, "control-reply", "b", _t(-14, 11), quoted_ts=_t(-14, 10))
        native = await _rollup_message(conn, "forgotten-target", "a", target)
        if family == "daybook":
            await _rollup_message(conn, "later-unrelated-message", "a", _t(1, 11))
            await conn.execute(MESSAGE_REACTION.insert().values(
                message_id=native, sender_id="acct-b", person_id="b", emoji="like", ts=later,
                created_at=_ts(later + 1000).isoformat(),
            ))
        else:
            await _rollup_message(conn, "held-reply", "b", later, quoted_ts=target)
    await _runner(engine).rebuild(through_ms=_WATERMARK)
    tool = _tool(engine, tmp_path)
    subject = "Ben" if family == "daybook" else "Ada, Ben"
    before = await _call(tool, kind=family, subject=subject, interval=DAY1)
    control = await _call(tool, kind=family, subject=subject, interval=control_interval)
    assert before["status"] == control["status"] == "ok", (before, control)
    [row] = before["rows"]
    if family == "daybook":
        assert "Reactions 1." in row, row
    else:
        assert "Replies ba 1." in row, row
    intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine))
    await intake.forget(unit="friends", author="a", targets=("forgotten-target",), at=NOW)
    affected = await _call(tool, kind=family, subject=subject, interval=DAY1)
    assert affected["status"] == "unavailable" and not affected.get("rows"), affected
    unaffected = await _call(tool, kind=family, subject=subject, interval=control_interval)
    assert unaffected == control


async def _rollup_message(conn, graph_id, person, ts, *, quoted_ts=None):
    await conn.execute(REGISTRY.insert().values(
        id=graph_id, unit="friends", kind="item", table_name="messages",
    ))
    return await conn.scalar(MESSAGES.insert().values(
        unit="friends", graph_id=graph_id, platform="signal", conversation_id="group-1",
        conversation_type="group", sender_id=f"acct-{person}", person_id=person,
        state="live", body="Synthetic touch evidence", ts=ts, quoted_ts=quoted_ts,
        origin_room="signal:group-1", created_at=_ts(ts + 1000).isoformat(),
    ).returning(MESSAGES.c.id))


async def test_forgotten_stay_leaves_its_held_outing_unavailable(engine, tmp_path):
    stay = await _store_rollup_pair(engine, "stay")
    async with engine.begin() as conn:
        for index, people in enumerate((("a", "b"), ("b", "c"))):
            key = f"held-outing-{index}"
            await conn.execute(REGISTRY.insert().values(
                id=key, unit="friends", kind="aggregate", table_name="rollup_outing",
            ))
            await conn.execute(ROLLUP_OUTING.insert().values({
                **ROWS["rollup_outing"](index), "unit": "friends", "graph_id": key,
                "persons": list(people), "build_lineage": [["presence", "b", None]],
                "valid_from_ms": _t(0, 12 + index), "valid_to_ms": _t(0, 12.1 + index),
                "place_label": (_FORGOTTEN_ROLLUP, _CONTROL_ROLLUP)[index],
            }))
    tool = _tool(engine, tmp_path)
    query = {"kind": "outing", "subject": "Ben", "interval": DAY0}
    before = await _call(tool, **query)
    assert before["status"] == "ok" and len(before["rows"]) == 2, before
    assert _FORGOTTEN_ROLLUP in json.dumps(before) and _CONTROL_ROLLUP in json.dumps(before)
    intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine))
    await intake.forget(unit="friends", author="a", targets=(stay,), at=NOW)
    after = await _call(tool, **query)
    assert after["status"] == "partial", after
    assert after["rows"] == [before["rows"][1]], after
    # The status-note scan cannot see this partial: its status is a variable and
    # its note joins in a later step, so the note is asserted here.
    assert "evidence that is no longer available" in after.get("note", ""), after
    assert _FORGOTTEN_ROLLUP not in json.dumps(after), after


async def test_after_two_rebuild_commands_the_first_start_builds_nothing(engine):
    """The graph cutover's order: an old build that ends after the last reading, and that a
    withdrawal reached, needs the second command, or the first start builds once more."""
    async with engine.begin() as conn:
        await _rollup_message(conn, "said", "a", _t(0, 9))
        await conn.execute(SOURCE_HEALTH.insert().values(
            source="presence", scope="c1", event="poll", outcome="ok", at_ms=_t(0, 9),
            recorded_at=_ts(_t(0, 9)),
        ))
    runner = _runner(engine)
    end = await runner.projection_time() + 86_400_000
    old = await runner.rebuild(through_ms=end)
    async with engine.begin() as conn:
        await conn.execute(ROLLUP_BUILD.update().values(code_version="old"))
    await SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine)).forget(
        unit="friends", author="a", targets=("said",), at=NOW)
    deps = AnalyticsDependencies(
        runner=runner, persons=None, subjects=(), metrics=Metrics(), metrics_port=0,
        tick_seconds=0.0,
    )

    await _run_built(deps, rebuild=True)
    async with engine.connect() as conn:
        current = (await conn.execute(ROLLUP_BUILD.select().where(
            ROLLUP_BUILD.c.status == "current"))).mappings().one()
    assert (current["code_version"], current["through_ms"]) == (CODE_VERSION, end)
    assert current["id"] > old
    await _run_built(deps, rebuild=True)
    built = await _builds(engine)
    await _tick(deps, {}, {})
    assert await _builds(engine) == built


async def _builds(engine) -> list[int]:
    async with engine.connect() as conn:
        return list(await conn.scalars(sa.select(ROLLUP_BUILD.c.id).order_by(ROLLUP_BUILD.c.id)))
