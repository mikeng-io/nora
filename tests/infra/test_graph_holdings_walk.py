"""Walking holdings: hidden candidates never crowd a page, a cursor returns each row once, and
a page costs the same statements however many rows it holds."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy import event

from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, REGISTRY
from nora.memory.domain.holdings import HoldingCursor, Window
from tests.infra.test_graph_holdings import (
    NOW,
    _iso,
    ago,
    claim,
    intention,
)
from tests.infra.test_graph_holdings import door as door
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_threads import DM_A, DM_B, said_in
from tests.infra.test_retrieval_scope import ROOM, UNIT

#: What is of no room itself, and rests on words of the group room.
HERE = Lineage.of({ROW: (message(said_in(ROOM)),)}).to_json()


async def _bulk_claims(scenario: Any, keys: list[str], *, newest: timedelta,
                       mixed: bool = False, edges: bool = False) -> None:
    # Situations one second apart from `newest` back; a `mixed` one rests on B's direct room
    # too, so no member is shown it.
    lineage = Lineage.of({ROW: (message(f"signal:{ROOM}"), message(said_in(DM_B)))})
    rows = [{
        "id": key, "unit": UNIT, "kind": "claim", "basis": "inferred", "reasoning": "told",
        "confidence": "high", "part": "situation", "content": {"text": key}, "state": "live",
        "writer": "fixture", "exposure": "external", "origin_room": f"signal:{ROOM}",
        "asserted_at": NOW - newest - timedelta(seconds=index),
        "lineage": lineage.to_json() if mixed else {},
    } for index, key in enumerate(keys)]
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": key, "unit": UNIT, "kind": "claim", "table_name": "claim"} for key in keys])
        await conn.execute(sa.insert(CLAIM), rows)
        if edges:
            await conn.execute(sa.insert(REGISTRY), [
                {"id": f"edge:{key}", "unit": UNIT, "kind": "edge", "table_name": "edge"}
                for key in keys])
            await conn.execute(sa.insert(EDGE), [{
                "id": f"edge:{key}", "unit": UNIT, "kind": "edge", "basis": "computed",
                "state": "live", "exposure": "external", "writer": "fixture",
                "type": "draws_on", "src_id": key, "dst_id": keys[0], "asserted_at": NOW,
            } for key in keys])


async def test_hidden_candidates_never_push_a_visible_row_out_or_mark_the_page(door, scenario):
    """Done when 3: 900 newer rows the viewer may not see change no byte of a small page."""
    for n in range(7):
        await claim(scenario, f"claim:seen-{n}", at=ago(hours=2, minutes=n))
    asks = ({"limit": 5, "until": _iso(NOW)}, {"limit": 1, "until": _iso(NOW)})
    before = [await door.bytes_of(**query) for query in asks]
    await _bulk_claims(scenario, [f"claim:mixed-{n:04}" for n in range(900)],
                       newest=timedelta(minutes=1), mixed=True)
    after = [await door.bytes_of(**query) for query in asks]
    assert after == before
    page = await door.payload(limit=5, until=_iso(NOW))
    assert [item["id"] for item in page["items"]] == [f"claim:seen-{n}" for n in range(5)]
    assert page["complete"] is True


async def test_past_the_examined_bound_a_page_is_partial_and_names_no_hidden_row(door, scenario):
    """The bound the PR reports: past 4 batches of hidden candidates the page says partial,
    holds only what the viewer may see, and its cursor never names an examined row."""
    await claim(scenario, "claim:seen-newest", at=ago(seconds=10))
    await _bulk_claims(scenario, [f"claim:mixed-{n:04}" for n in range(1100)],
                       newest=timedelta(minutes=1), mixed=True)
    await claim(scenario, "claim:seen-oldest", at=ago(hours=5))
    page = await door.payload(limit=1, until=_iso(NOW))
    assert [item["id"] for item in page["items"]] == ["claim:seen-newest"]
    assert page["complete"] is True and page["next_cursor"]  # The walk goes on from here.
    following = await door.payload(limit=1, until=_iso(NOW), cursor=page["next_cursor"])
    assert following["items"] == [] and following["complete"] is False
    assert following["next_cursor"] is None
    whole = await door.payload(limit=1000, until=_iso(NOW))
    assert [item["id"] for item in whole["items"]] == ["claim:seen-newest", "claim:seen-oldest"]
    assert whole["complete"] is True


async def test_the_cursor_of_a_stopped_walk_brings_the_row_it_had_not_reached(door, scenario):
    await _bulk_claims(scenario, [f"claim:early-{n:04}" for n in range(600)],
                       newest=timedelta(minutes=1), mixed=True)
    await claim(scenario, "claim:seen-first", at=ago(hours=1))
    await _bulk_claims(scenario, [f"claim:late-{n:04}" for n in range(600)],
                       newest=timedelta(hours=2), mixed=True)
    await claim(scenario, "claim:seen-last", at=ago(hours=5))
    page = await door.payload(limit=2, until=_iso(NOW))
    assert [item["id"] for item in page["items"]] == ["claim:seen-first"]
    assert page["complete"] is True
    following = await door.payload(limit=2, until=_iso(NOW), cursor=page["next_cursor"])
    assert [item["id"] for item in following["items"]] == ["claim:seen-last"]
    assert following["complete"] is True and following["next_cursor"] is None


async def test_a_cursor_walk_returns_each_row_once_across_rooms_and_equal_times(
    door, scenario,
):
    """Done when 4: equal times, roomless rows and a direct room, two at a time."""
    tie = ago(hours=3)
    keys = [
        await claim(scenario, "claim:tie-room", at=tie),
        await claim(scenario, "claim:tie-roomless", room=None, at=tie, lineage=HERE),
        await claim(scenario, "claim:tie-direct", room=DM_A, at=tie),
        await intention(scenario, "intention:tie-room", at=tie),
        await intention(scenario, "intention:tie-roomless", room=None, at=tie, lineage=HERE),
        await claim(scenario, "claim:newer", at=ago(hours=1)),
        await claim(scenario, "claim:older", at=ago(hours=6)),
    ]
    walked, cursor = [], None
    while True:
        query = {"limit": 2, "until": _iso(NOW), **({"cursor": cursor} if cursor else {})}
        page = await door.payload(**query)
        walked += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert walked == ["claim:newer", *sorted(keys[:5]), "claim:older"]


async def test_two_windows_side_by_side_return_what_one_window_over_both_returns(
    door, scenario,
):
    """Done when 4: a row on the boundary falls in exactly one of the two."""
    middle = ago(hours=10)
    for n, at in enumerate((ago(hours=2), middle, middle, ago(hours=15), ago(hours=30))):
        await claim(scenario, f"claim:span-{n}", at=at)
    start, end = _iso(ago(days=2)), _iso(NOW)

    async def ids(since: str, until: str) -> list[str]:
        return [item["id"] for item in (await door.payload(since=since, until=until))["items"]]

    assert await ids(_iso(middle), end) + await ids(start, _iso(middle)) == await ids(start, end)


async def test_a_page_of_1000_costs_the_statements_of_a_page_of_100(door, scenario):
    """Done when 11: statements do not grow with the rows of a page."""
    await _bulk_claims(scenario, [f"claim:many-{n:04}" for n in range(1100)],
                       newest=timedelta(minutes=1), edges=True)
    counted: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        counted.append(statement)

    event.listen(scenario.engine.sync_engine, "before_cursor_execute", count)
    try:
        costs = {}
        for limit in (100, 1000):
            counted.clear()
            page = await door.payload(limit=limit, until=_iso(NOW))
            assert len(page["items"]) == limit
            assert all(item["lines"] for item in page["items"])
            costs[limit] = len(counted)
    finally:
        event.remove(scenario.engine.sync_engine, "before_cursor_execute", count)
    assert costs[1000] <= costs[100] + 2, costs


async def test_a_cursor_keeps_a_time_to_the_microsecond(door, scenario):
    """Rows a microsecond apart, two of them at the same instant, walk one at a time once."""
    base = ago(hours=2)
    times = (base + timedelta(microseconds=123457), base + timedelta(microseconds=123456),
             base + timedelta(microseconds=123456))
    keys = [await claim(scenario, f"claim:micro-{n}", at=at) for n, at in enumerate(times)]
    walked, cursor = [], None
    while True:
        query = {"limit": 1, "until": _iso(NOW), **({"cursor": cursor} if cursor else {})}
        page = await door.payload(**query)
        walked += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert walked == [keys[0], keys[1], keys[2]]


async def test_a_cursor_carrying_a_window_no_request_may_ask_is_a_bad_request(door, scenario):
    for since, until in ((ago(days=3650), NOW), (NOW, ago(days=1))):
        token = HoldingCursor(UNIT, Window(since, until), ago(hours=1), "claim:any").token()
        status, _ = await door.get(cursor=token)
        assert status == 400, (since, until)
