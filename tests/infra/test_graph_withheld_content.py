"""What the member's reads answer while one summary's input is taken back and it is not rebuilt."""

import sqlalchemy as sa

from nora.domain.api import ReadOutcome
from nora.infra.sql.graph_revocation_schema import GRAPH_AGGREGATE_REVOCATION
from nora.infra.sql.schema import ROLLUP_BUILD, ROLLUP_RESPONSE
from nora.memory.domain.threads import thread_address
from tests.infra.test_graph_holdings import NOW, _iso, ago, claim, edge, intention
from tests.infra.test_graph_holdings import door as door
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_items import message, row
from tests.infra.test_graph_threads import A, _Graph, _reads
from tests.infra.test_retrieval_scope import ROOM, UNIT

COUNT = "aggregate:taken-back"


async def _taken_back_count(scenario) -> None:
    """A real count of the current build beside a message, its input taken back since."""
    native = await message(scenario, "item:kept", at=ago(minutes=10))
    async with scenario.engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="fixture", params_sha256="fixture", status="current",
        ).returning(ROLLUP_BUILD.c.id))
    await row(scenario, "rollup_response", COUNT, at=ago(minutes=20), build_id=build,
              build_lineage=[], valid_from_ms=0, valid_to_ms=0, as_of_ms=0, message_id=native,
              platform="signal", conversation_id=ROOM, sent_ts=0, replies=1, reactions=1, edits=0,
              follows=0, responders=[A], named_persons=[], outcome="responded")
    async with scenario.engine.begin() as conn:
        key = await conn.scalar(sa.select(ROLLUP_RESPONSE.c.id))
        await conn.execute(sa.insert(GRAPH_AGGREGATE_REVOCATION).values(
            unit=UNIT, family="rollup_response", native_key=str(key), build_id=build,
            revoked_at=NOW, restored=False,
        ))


async def test_holdings_leave_out_a_taken_back_count_and_say_they_are_not_complete(door, scenario):
    await _taken_back_count(scenario)
    await claim(scenario, "claim:cites", at=ago(minutes=5))
    await edge(scenario, "claim:cites", "item:kept", "cites")
    await edge(scenario, "claim:cites", COUNT, "cites")
    ids = f"claim:cites,item:kept,{COUNT}"
    for query in ({"until": _iso(NOW)}, {"ids": ids}):
        page = await door.payload(**query)
        assert [item["id"] for item in page["items"]] == ["claim:cites", "item:kept"]
        assert page["items"][0]["lines"] == [{"type": "cites", "to": "item:kept"}]
        assert page["complete"] is False
        assert COUNT not in str(page)
    status, body = await door.get("/claim:cites")
    assert (status, body["from"]["complete"]) == (200, False) and COUNT not in str(body)
    # Asked for alone it is not known to be absent.
    for path, query in (("", {"ids": COUNT}), (f"/{COUNT}", {})):
        status, body = await door.get(path, **query)
        assert (status, body["outcome"]) == (503, "unavailable")


async def test_only_the_page_that_would_hold_the_taken_back_count_is_not_complete(door, scenario):
    await _taken_back_count(scenario)
    await message(scenario, "item:older", at=ago(minutes=30))
    first = await door.payload(until=_iso(NOW), limit=1)
    assert ([item["id"] for item in first["items"]], first["complete"]) == (["item:kept"], True)
    rest = await door.payload(cursor=first["next_cursor"])
    assert ([item["id"] for item in rest["items"]], rest["complete"]) == (["item:older"], False)
    # With nothing after it, the last page names it.
    last = await door.payload(until=_iso(NOW), since=_iso(ago(minutes=25)), limit=1)
    assert ([item["id"] for item in last["items"]], last["complete"]) == (["item:kept"], False)


async def test_a_thread_that_rests_on_a_taken_back_count_shows_the_rest(scenario):
    await _taken_back_count(scenario)
    await intention(scenario, "intention:plan")
    await edge(scenario, "intention:plan", "item:kept")
    await edge(scenario, "intention:plan", COUNT)
    # An exchange, which a thread does show, one of whose messages is gone.
    await row(scenario, "graph_exchange", "aggregate:talk", at=ago(minutes=1), platform="signal",
              conversation_id=ROOM, first_ts=0, first_id=0, last_ts=0, last_id=0,
              text="A: words taken back", members=["item:gone"])
    await edge(scenario, "intention:plan", "aggregate:talk")
    reads = _reads(_Graph(scenario))
    read = await reads.get_thread(
        A, thread_id=thread_address(UNIT, "intention:plan"))
    assert read.outcome is ReadOutcome.OK
    assert [entry.id for entry in read.payload.rests_on] == ["item:kept"]
    assert not read.complete and COUNT not in repr(read)
    assert "aggregate:talk" not in repr(read) and "words taken back" not in repr(read)
    listed, = (await reads.list_threads(A, unit=UNIT)).payload.items
    assert listed.changed_at == read.payload.changed_at
