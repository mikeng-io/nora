"""Scoped graph reads of generated Rollup builds."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.tool_deps import (
    LocationDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tools
from nora.agent.whereis import Circle
from nora.domain.lineage import LiveRoom
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.mobility import SqlMobilityStore
from nora.infra.sql.schema import (
    MESSAGES,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_PLACES,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROLLUP_BUILD,
    ROLLUP_OUTING,
)
from nora.memory import GraphReadBudget, GraphReadTime, ReadingRoom, wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.policy import load_policy
from nora.subject import sandbox_as_of
from nora.testing import FakeRecordStore, FakeRosterSource
from tests.builders import HONG_KONG
from tests.fakes import SinkSender
from tests.infra.test_item_registration import _registration
from tests.integration.snapshot_rows import ROWS
from tests.integration.test_rollup_builds import _WATERMARK, UNIT, _runner, _t, _ts

DAY = 86_400_000
NOW = datetime(2026, 9, 30, 4, 0, tzinfo=UTC)

# Room 1 lists both members and is location-trusted; room 2 (same unit) lists
# one of them and is not; room 3 is another unit.
_POLICY = '''
default = "deny"

[[conversations]]
platform = "signal"
id = "group-1"
label = "Big room"
persons = ["a", "b"]
unit = "friends"
location = true

[[conversations]]
platform = "discord"
id = "group-2"
label = "Small room"
persons = ["a"]
unit = "friends"

[[conversations]]
platform = "signal"
id = "group-3"
label = "Other unit"
persons = ["a"]
unit = "elsewhere"
location = true
'''

_IDENTITY = '''
[persons.a]
name = "Ada"
[[persons.a.signal]]
phone = "+85200000001"
[[persons.a.discord]]
user_id = "1001"

[persons.b]
name = "Ben"
[[persons.b.signal]]
phone = "+85200000002"
'''

_BOTH = FakeRosterSource(groups={"group-1": (frozenset({"+85200000001"}),
                                             frozenset({"+85200000002"}))})
_ADA_ONLY = FakeRosterSource(groups={"group-2": (frozenset({"1001"}),)})
DAY0, DAY1 = "2026-09-21", "2026-09-22"


@pytest.fixture
async def engine(clean_pg_url):
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


def _world(tmp_path):
    (tmp_path / "policy.toml").write_text(_POLICY)
    (tmp_path / "identity.toml").write_text(_IDENTITY)
    return load_policy(tmp_path / "policy.toml"), load_persons(tmp_path / "identity.toml")


def _tool(engine, tmp_path, *, room_id="group-1", platform="signal", roster=_BOTH,
          rollup=True, lineage=True, metrics=None, name="graph_search", now=NOW):
    policy, persons = _world(tmp_path)
    circle = Circle(
        circle_id="c1", person_ids=frozenset({"a", "b"}),
        people=tuple(persons.by_person[p] for p in ("a", "b")),
    )
    access = IdentityAccess.for_files(persons, policy)
    chosen_lineage = LineagePolicy.from_policy(policy, circles=(circle,), access=access)
    room = Room(platform=platform, conversation_id=room_id, roster_source=roster,
                persons=persons, access=access)
    tools = build_tools(
        deps=ToolDeps(
            zone=HONG_KONG,
            turn=TurnDeps(
                store=FakeRecordStore(),
                conversation_id=room_id,
                conversation_type="group",
                persons=persons,
                deliverer=SinkSender(),
                metrics=metrics or Metrics(),
                room=room,
                supplied_unit="friends" if name == "location_query" else None,
                location_trusted=True,
            ),
            collaborators=ToolCollaborators(
                location=LocationDeps(
                    mobility=(SqlMobilityStore(engine, tz_name=HONG_KONG.key)
                              if name == "location_query" else None),
                    presence_circles=(circle,) if name == "location_query" else (),
                ),
                memory=MemoryDeps(
                    graph_retrieval=wire.graph_read_tools(
                        engine, access, chosen_lineage, None, None, zone=HONG_KONG,
                    )
                    if rollup and lineage
                    else None,
                    lineage=chosen_lineage if lineage else None,
                ),
                runtime=RuntimeDeps(clock=lambda: now),
            ),
        ),
    )
    return {t.tool_name: t for t in tools}[name]


async def _call(tool, **kwargs):
    if tool.tool_name != "graph_search":
        return await tool._tool_func(**kwargs)
    start, _, end = kwargs["interval"].partition("/")
    result = await _search(
        tool, kind=kwargs["kind"], person=kwargs["subject"].split(",")[0].strip(),
        since=start, until=end or start,
    )
    result["rows"] = result["rows"].splitlines()
    return result


async def _search(tool, **kwargs):
    root = ElementTree.fromstring(await tool._tool_func(**kwargs))  # noqa: S314
    assert root.tag == "graph_search"
    result = dict(root.attrib)
    for key in ("match_count", "match_count_at_least"):
        if key in result:
            result[key] = int(result[key])
    lines = (root.text or "").splitlines()
    return {**result, "rows": "\n".join(line for line in lines if line.startswith("[")),
            "note": "\n".join(line for line in lines if not line.startswith("["))}


_FORGOTTEN_ROLLUP = "Generated private rollup place"
_CONTROL_ROLLUP = "Generated unrelated rollup place"


async def _store_rollup_pair(engine, kind, *, starts=None):
    table = {"outing": ROLLUP_OUTING, "stay": PRESENCE_STAYS,
             "trip": PRESENCE_TRIPS, "place": PRESENCE_DERIVED_PLACES}[kind]
    starts = starts or (_t(0, 12), _t(0, 13))
    async with engine.begin() as conn:
        await conn.execute(ROLLUP_BUILD.insert().values(
            **{**ROWS["rollup_build"](0), "status": "current", "through_ms": _WATERMARK},
        ))
        for index, label in enumerate((_FORGOTTEN_ROLLUP, _CONTROL_ROLLUP)):
            start = starts[index]
            end = start + 600_000
            lineage = [["presence", "a", None]]
            graph_id = f"generated-{kind}-{index}"
            if kind in ("stay", "place"):
                place_id = f"generated-place-{index}"
                await conn.execute(REGISTRY.insert().values(
                    id=place_id, unit="friends", kind="aggregate",
                    table_name=PRESENCE_DERIVED_PLACES.name,
                ))
                place = {
                    **ROWS["presence_derived_places"](index), "subject_id": "a", "circle_id": "c1",
                    "label": label, "source_kind": "home", "build_lineage": lineage,
                    "lineage": lineage,
                    "unit": "friends", "graph_id": place_id,
                    "first_seen_ts": start, "last_seen_ts": end,
                    **({"occurred_at": _ts(start), "valid_from": _ts(start),
                        "valid_to": _ts(end)} if kind == "place" else {}),
                }
                await conn.execute(PRESENCE_DERIVED_PLACES.insert().values(place))
                if kind == "place":
                    continue
                fields = {"subject_id": "a", "person_id": "a", "circle_id": "c1",
                          "started_ts": start, "ended_ts": end, "place_id": place["id"]}
            elif kind == "trip":
                fields = {"subject_id": "a", "circle_id": "c1", "started_ts": start,
                          "ended_ts": end, "distance_m": 1000 * (index + 1)}
            else:
                fields = {"place_label": label, "valid_from_ms": start, "valid_to_ms": end}
            await conn.execute(REGISTRY.insert().values(
                id=graph_id, unit="friends", kind="aggregate", table_name=table.name,
            ))
            await conn.execute(table.insert().values({
                **ROWS[table.name](index), **fields, "unit": "friends", "graph_id": graph_id,
                "build_lineage": lineage, "lineage": lineage,
            }))
    return f"generated-{kind}-0"


def _rollup_query(kind):
    return {"kind": kind, "subject": "Ada, Ben" if kind == "outing" else "Ada", "interval": DAY0}


@pytest.mark.parametrize("kind", ["outing", "stay"])
@pytest.mark.parametrize("mode", ["current", "restored"])
async def test_called_rollup_omits_a_named_forgotten_aggregate(
    engine, clean_pg_url, pg_template, tmp_path, kind, mode,
):
    graph_id = await _store_rollup_pair(engine, kind)
    query = _rollup_query(kind)
    before = await _call(_tool(engine, tmp_path), **query)
    assert before["status"] == "ok" and len(before["rows"]) == 2, before
    assert _FORGOTTEN_ROLLUP in json.dumps(before) and _CONTROL_ROLLUP in json.dumps(before)
    async with engine.connect() as conn:
        cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine), zone=HONG_KONG)
    await intake.forget(unit="friends", author="a", targets=(graph_id,), at=cut)
    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _):
            restored = create_sql_engine(url)
            try:
                after = await _call(_tool(restored, tmp_path), **query)
            finally:
                await restored.dispose()
    else:
        after = await _call(_tool(engine, tmp_path), **query)
    assert after["status"] == "ok", after
    assert _CONTROL_ROLLUP in json.dumps(after), after
    assert _FORGOTTEN_ROLLUP not in json.dumps(after), after
    assert len(after["rows"]) == 1, after


@pytest.mark.parametrize("kind", ["outing", "stay"])
async def test_live_system_as_of_omits_the_named_forgotten_aggregate(
    engine, tmp_path, kind,
):
    hidden = await _store_rollup_pair(engine, kind)
    control = f"generated-{kind}-1"
    async with engine.connect() as conn:
        cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    policy, people = _world(tmp_path)
    access = IdentityAccess.for_files(people, policy)
    circles = (Circle(circle_id="c1", person_ids=frozenset({"a", "b"})),)
    lineage = LineagePolicy.from_policy(policy, access=access, circles=circles)
    graph = wire.graph_query_engine(engine, access, lineage, zone=HONG_KONG)
    budget = GraphReadBudget(4, 4, 4, 4, 10)
    time = GraphReadTime(cut, system_at=cut)
    room = ReadingRoom("signal", "group-1", LiveRoom(frozenset({"a"})))
    async with graph.open_audience(room, frozenset(), time, budget) as read:
        before = await read.open_rows((hidden, control))
        assert before.status == "ok"
        assert {row.graph_id for row in before.values} == {hidden, control}
    intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine), zone=HONG_KONG)
    await intake.forget(unit="friends", author="a", targets=(hidden,), at=cut)
    async with graph.open_audience(room, frozenset(), time, budget) as read:
        after = await read.open_rows((hidden, control))
        assert after.status == "ok"
        assert [row.graph_id for row in after.values] == [control]


@pytest.mark.parametrize("kind", ["stay", "trip", "place"])
@pytest.mark.parametrize("mode", ["current", "restored"])
async def test_called_location_query_omits_a_named_forgotten_aggregate(
    engine, clean_pg_url, pg_template, tmp_path, kind, mode,
):
    now = datetime.now(UTC)
    local_day = now.astimezone(ZoneInfo("Asia/Hong_Kong")).date() - timedelta(days=1)
    noon = datetime(local_day.year, local_day.month, local_day.day, 12,
                    tzinfo=ZoneInfo("Asia/Hong_Kong"))
    starts = (int(noon.timestamp() * 1000), int((noon + timedelta(hours=1)).timestamp() * 1000))
    graph_id = await _store_rollup_pair(engine, kind, starts=starts)
    query = {"name": "Ada", "what": "places" if kind == "place" else "day",
             "date": local_day.isoformat()}
    view = {"stay": "stays", "trip": "trips", "place": "places"}[kind]

    async def read(store):
        return await _call(_tool(store, tmp_path, name="location_query", now=now), **query)

    before = await read(engine)
    assert before["status"] == "ok" and len(before["people"][0][view]) == 2, before
    observed = before["people"][0][view]
    if kind == "trip":
        times = {item["started_ts"]: item["started_iso"] for item in observed}
        sentinel, control = (times[start] for start in starts)
    else:
        sentinel, control = _FORGOTTEN_ROLLUP, _CONTROL_ROLLUP
    assert sentinel in json.dumps(before) and control in json.dumps(before), before
    async with engine.connect() as conn:
        cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine), zone=HONG_KONG)
    await intake.forget(unit="friends", author="a", targets=(graph_id,), at=cut)
    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _):
            restored = create_sql_engine(url)
            try:
                after = await read(restored)
            finally:
                await restored.dispose()
    else:
        after = await read(engine)
    assert after["status"] == "ok" and control in json.dumps(after), after
    assert sentinel not in json.dumps(after) and len(after["people"][0][view]) == 1, after


async def _seed_daybook_pair(engine):
    unrelated = type(UNIT)(
        unit="elsewhere", rooms=(("signal", "group-3"),), members=("a",),
        accounts={("signal", "acct-a"): "a"},
    )
    units = (UNIT, unrelated)
    async with engine.begin() as conn:
        for index, (unit, room) in enumerate((
            ("friends", "group-1"), ("friends", "group-1"), ("elsewhere", "group-3"),
        )):
            ts = _t(0, 9 + index)
            graph_id = f"generated-daybook-input-{index}"
            await conn.execute(REGISTRY.insert().values(
                id=graph_id, unit=unit, kind="item", table_name="messages",
            ))
            await conn.execute(MESSAGES.insert().values(
                platform="signal", conversation_id=room, conversation_type="group",
                sender_id="acct-a", person_id="a", ts=ts, created_at=_ts(ts + 1000).isoformat(),
                body=f"Generated daybook observation {index}", is_nora=0, unit=unit,
                origin_room=f"signal:{room}", graph_id=graph_id, identities=["a"],
                lineage=[["message", None, f"signal:{room}"]],
            ))
    await _runner(engine, units=units).rebuild(through_ms=_WATERMARK)
    return units


@pytest.mark.parametrize("mode", ["live", "restored"])
async def test_rollup_rebuild_leaves_forgotten_inputs_out_of_the_daybook(
    engine, clean_pg_url, pg_template, tmp_path, mode,
):
    units = await _seed_daybook_pair(engine)
    before = await _read_daybook_pair(engine, tmp_path)
    assert "Messages 2." in before[0] and "Messages 1." in before[1], before
    async with engine.connect() as conn:
        cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine), zone=HONG_KONG)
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
                await _runner(restored, units=units).rebuild(through_ms=_WATERMARK)
                after = await _read_daybook_pair(restored, tmp_path)
            finally:
                await restored.dispose()
    else:
        await _runner(engine, units=units).rebuild(through_ms=_WATERMARK)
        after = await _read_daybook_pair(engine, tmp_path)
    assert "Messages 1." in after[0], after
    assert after[1] == before[1]


async def _read_daybook_pair(engine, tmp_path):
    elsewhere = FakeRosterSource(groups={"group-3": (frozenset({"+85200000001"}),)})
    tools = (_tool(engine, tmp_path), _tool(engine, tmp_path, room_id="group-3", roster=elsewhere))
    out = []
    for tool in tools:
        result = await _call(tool, kind="daybook", subject="Ada", interval=DAY0)
        assert result["status"] == "ok" and len(result["rows"]) == 1, result
        out.append(result["rows"][0])
    return out


async def test_graph_search_folds_the_rollup_kind_and_calendar_window(engine, tmp_path):
    await _store_rollup_pair(engine, "outing")
    result = await _call(_tool(engine, tmp_path), kind="outing", subject="Ada", interval=DAY0)
    assert result["status"] == "ok"
    assert len(result["rows"]) == 2
    assert all(any(place in row for row in result["rows"])
               for place in (_FORGOTTEN_ROLLUP, _CONTROL_ROLLUP))
    empty = await _call(_tool(engine, tmp_path), kind="outing", subject="Ada", interval=DAY1)
    assert empty["status"] == "nothing_found"


@pytest.mark.parametrize(("kind", "status", "count_field"), [
    ("outing", "ok", "match_count"),
    ("aggregate", "partial", "match_count_at_least"),
])
async def test_graph_search_counts_a_term_present_only_in_a_rollup(
    engine, tmp_path, kind, status, count_field,
):
    await _store_rollup_pair(engine, "outing")
    tool = _tool(engine, tmp_path)
    result = await _search(
        tool, kind=kind, since=DAY0, until=DAY0, exact_terms=[_CONTROL_ROLLUP],
    )
    assert result["status"] == status and result[count_field] == 1
    assert _CONTROL_ROLLUP in result["rows"] and _FORGOTTEN_ROLLUP not in result["rows"]


async def test_exact_search_names_default_scope_and_reports_unmeasured_aggregates(engine, tmp_path):
    await _store_rollup_pair(engine, "outing")
    term = "Generated label exclusive to a saved place"
    graph_id = "generated-saved-place"
    at = _ts(_t(0, 12))
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=graph_id, unit=UNIT.unit, kind="aggregate", table_name=PRESENCE_PLACES.name,
        ))
        await conn.execute(sa.insert(PRESENCE_PLACES).values(
            **{**ROWS["presence_places"](0), "unit": UNIT.unit, "name": term},
            graph_id=graph_id, occurred_at=at, asserted_at=at, valid_from=at,
        ))
    tool = _tool(engine, tmp_path)
    default = await _search(tool, since=DAY0, until=DAY0, exact_terms=[term])
    assert default["status"] == "nothing_found" and default["match_count"] == 0, default
    assert default["coverage"] == "complete"
    assert (
        "This covers exchanges, claims, entities, intentions, episodes, "
        "social posts, pages, and her own outputs." in default["note"]
    )
    assert "Places and other rollups require an explicit kind." in default["note"]
    assert "all graph rows" not in default["note"].lower()

    aggregate = await _search(tool, kind="aggregate", since=DAY0, until=DAY0, exact_terms=[term])
    assert aggregate["status"] == "partial" and aggregate["match_count_at_least"] == 0, aggregate
    assert "match_count" not in aggregate


@pytest.mark.parametrize("query", ["", "home"], ids=["listed", "by-word"])
async def test_graph_search_finds_a_persons_home_place(engine, tmp_path, query):
    await _store_rollup_pair(engine, "place")
    async with engine.begin() as conn:
        await conn.execute(sa.update(PRESENCE_DERIVED_PLACES).where(
            PRESENCE_DERIVED_PLACES.c.graph_id == "generated-place-1",
        ).values(source_kind="work"))
    tool = _tool(engine, tmp_path)

    found = await _search(tool, kind="place", person="Ada", query=query, since=DAY0, until=DAY0)

    assert found["status"] == "ok", found
    assert "Place at " in found["rows"] and "Place type home" in found["rows"]
    assert _FORGOTTEN_ROLLUP in found["rows"]
    assert (_CONTROL_ROLLUP in found["rows"]) is (not query), found
    if query:
        assert found["match_count"] == 1 and found["coverage"] == "complete", found


async def test_no_current_build_is_unavailable_not_nothing_found(engine, tmp_path):
    result = await _call(_tool(engine, tmp_path), kind="daybook", subject="Ada", interval=DAY0)
    assert result["status"] == "unavailable"
    assert "rollup_build_unavailable" in result["note"]
