"""The text of a question is written once and serves every member, on real Postgres. Whose it is,
which rooms, which unit and when are bound each time, so no answer is ever another member's."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.memory.adapters import query_engine_holdings as holdings
from nora.memory.adapters import query_engine_ranges as ranges
from nora.memory.adapters import query_engine_told as told
from nora.memory.adapters.query_engine_reuse import _live_contents, read_contents
from nora.memory.adapters.query_engine_rows import RowRoute
from nora.memory.domain.holdings import Window
from nora.memory.domain.query_engine import GraphReadTime
from tests.infra.test_graph_holdings import NOW, ago, claim
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_threads import A, B
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT

SPAN = Window(ago(days=30), NOW + timedelta(days=1))


async def _ask(scenario, viewer: str, room: str, *, unit: str = UNIT, span: Window = SPAN) -> set:
    async with scenario.engine.connect() as conn:
        found = await conn.execute(holdings._candidates(1, False, False), {
            "holding_unit": unit, "viewer_ids": [viewer], "room_0": f"signal:{room}",
            "since": span.since, "until": span.until, "taken": 50, "size": 50})
    return {row.id for row in found if row.id.startswith("claim:")}


async def test_one_text_answers_two_members_each_with_their_own(scenario):
    for viewer, room in ((A, ROOM), (B, OTHER_ROOM)):
        await claim(scenario, f"claim:shared-{room}", room=room)
        for place in (ROOM, OTHER_ROOM):
            await claim(scenario, f"claim:fact-{viewer}-{place}", room=place, part="fact",
                        identities=[viewer])
    holdings._candidates.cache_clear()
    of_a = {f"claim:shared-{ROOM}", f"claim:fact-{A}-{ROOM}"}
    of_b = {f"claim:shared-{OTHER_ROOM}", f"claim:fact-{B}-{OTHER_ROOM}"}
    assert await _ask(scenario, A, ROOM) == of_a
    assert await _ask(scenario, B, OTHER_ROOM) == of_b
    # Side by side, many times over, on connections of their own.
    answers = await asyncio.gather(*(
        _ask(scenario, *one) for one in ((A, ROOM), (B, OTHER_ROOM)) * 5))
    assert answers == [of_a, of_b] * 5
    assert holdings._candidates.cache_info().currsize == 1, "both were asked by the same text"
    # Nor does it keep the unit or the time of whoever asked before.
    assert await _ask(scenario, A, ROOM, unit="another unit") == set()
    assert await _ask(scenario, A, ROOM, span=Window(ago(days=30), ago(days=20))) == set()
    assert await _ask(scenario, A, ROOM) == of_a


async def test_a_read_of_an_earlier_time_is_not_answered_by_what_stands_now(scenario):
    key = await claim(scenario, "claim:later")
    route = RowRoute(key, "claim", "claim", False, False, ago(hours=1))
    async with scenario.engine.connect() as conn:
        now = await read_contents(conn, UNIT, [route], time=GraphReadTime(NOW))
        before = await read_contents(
            conn, UNIT, [route], time=GraphReadTime(NOW, system_at=ago(days=300)))
    assert (now.keys(), before) == ({key}, {})


PAGE = {"holding_unit", "viewer_ids", "room_0", "room_1", "since", "until", "after_at",
        "after_key", "taken", "size"}


@pytest.mark.parametrize(("text", "left_open"), [
    (lambda: holdings._candidates(2, True, True), PAGE),
    (holdings._facts, {"holding_unit", "native_ids"}),
    (holdings._leaving, {"holding_unit", "sources", "after", "cap"}),
    (told._alone, {"told_unit", "told_ids"}),
    (told._saying_nothing, {"told_unit", "told_ids"}),
    (ranges._unsent, {"unsent_unit", "unsent_keys"}),
    (lambda: ranges._kinds(2), {"platform_0", "ref_0", "platform_1", "ref_1"}),
    (lambda: _live_contents(("claim", "messages")),
     {"graph_route_unit", "ids_claim", "ids_messages"}),
])
def test_a_kept_text_leaves_open_all_that_differs_between_questions(text, left_open):
    """It holds no value of whoever asked, each part of it asks for the unit or the room anew, and
    a question that lacks one of its values is refused."""
    kept = text()
    compiled = kept.compile()
    assert {name for name, value in compiled.params.items() if value is None} == left_open
    whose = {name for name in left_open if name.endswith("_unit") or name.startswith("ref_")}
    for part in getattr(kept, "selects", [kept]):
        assert whose & part.compile().params.keys()
    for name in left_open:
        with pytest.raises(sa.exc.InvalidRequestError, match=name):
            compiled.construct_params(dict.fromkeys(left_open - {name}, "given"), _check=True)
    assert text() is kept
