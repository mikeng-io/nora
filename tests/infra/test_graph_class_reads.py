"""A member's rows decided by class, on real Postgres.

Rows alike in all that decides who may see them are decided once. Each of them must be answered
as if it had been asked for alone, and as the read that decides every row by itself answers.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, ClassVar

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.domain.lineage import ROW, Lineage
from nora.domain.lineage import message as message_entry
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.query_engine_classes import _OWN, ClassedRows
from nora.memory.adapters.query_engine_member import _MemberSession
from nora.memory.adapters.query_engine_rows import GraphReadError, RowRoute
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.app.holdings import HOLDING_BUDGET
from nora.memory.domain.query_engine import GraphReadTime
from nora.memory.domain.sightings import SIGHTING_PART
from tests.infra.managed_member_access import managed_member_access
from tests.infra.test_graph_holdings import NOW, _iso, ago, claim, edge, forget, intention
from tests.infra.test_graph_holdings import door as door
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_items import every_form, message, row, touch
from tests.infra.test_graph_threads import DM_A, DM_B, A, B, _Graph, said_in
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT


class _HerPostsOff(IdentityAccess):
    async def social_off_ids(self, among: Iterable[str] | None = None) -> frozenset[str]:
        return frozenset({B}) & frozenset(among or ())


def _resting_on(*rooms: str) -> Any:
    return Lineage.of({ROW: [message_entry(said_in(room)) for room in rooms]}).to_json()


async def _pairs(scenario: Any) -> dict[str, str]:
    """By a row that A may see, its twin that A may not, alike but for one thing."""
    natives = {key: await message(scenario, key) for key in ("msg:kept", "msg:forgotten")}
    await message(scenario, "msg:sent", is_nora=1, delivery_status="sent", person=None)
    natives["msg:unsent"] = await message(
        scenario, "msg:unsent", is_nora=1, delivery_status="pending", person=None)
    await message(scenario, "msg:hidden", hidden_at=int(ago(minutes=5).timestamp() * 1000))
    await message(scenario, "msg:own-direct", room=DM_A)
    await message(scenario, "msg:her-direct", room=DM_B, person=B)
    for name in ("kept", "unsent", "forgotten"):
        await row(scenario, "message_reaction", f"reaction:{name}", people=(A,), person_id=A,
                  message_id=natives[f"msg:{name}"], sender_id="sender", emoji="🙂", ts=1,
                  removed=0)
    await claim(scenario, "claim:kept", lineage=_resting_on(ROOM))
    await claim(scenario, "claim:rests-elsewhere", lineage=_resting_on(ROOM, OTHER_ROOM))
    await claim(scenario, "claim:elsewhere", room=OTHER_ROOM, lineage=_resting_on(ROOM))
    await claim(scenario, "claim:forgotten", lineage=_resting_on(ROOM))
    await claim(scenario, "claim:internal", exposure="internal", lineage=_resting_on(ROOM))
    await claim(scenario, "claim:own-fact", part="fact", identities=[A])
    await claim(scenario, "claim:her-fact", part="fact", identities=[B])
    await claim(scenario, "claim:of-her", identities=[B])
    for person in (A, B):
        await row(scenario, "social_item", f"post:{person}", room=None, people=(A,), person=person,
                  network="instagram", item_id=f"post-{person}", account="fixture-account",
                  source_kind="post", taken_at=ago(hours=1), seen_at=ago(hours=1), origin="poll")
    await intention(scenario, "intention:kept")
    await intention(scenario, "intention:elsewhere", room=OTHER_ROOM)
    for target in ("claim:kept", "claim:elsewhere"):
        await edge(scenario, "intention:kept", target)
    for target in ("msg:forgotten", "claim:forgotten"):
        await forget(scenario, target)
    return {
        "msg:hidden": "msg:kept", "msg:forgotten": "msg:kept", "msg:unsent": "msg:sent",
        "msg:her-direct": "msg:own-direct", "reaction:unsent": "reaction:kept",
        "claim:rests-elsewhere": "claim:kept", "claim:elsewhere": "claim:kept",
        "claim:forgotten": "claim:kept", "claim:internal": "claim:kept",
        "claim:her-fact": "claim:of-her", f"post:{B}": f"post:{A}",
        "intention:elsewhere": "intention:kept",
    }


async def _admitted(graph: _Graph, ids: tuple[str, ...], *, each: bool = False) -> dict[str, Any]:
    """What A is admitted of `ids`: route, limits and kind of each; `each` decides row by row."""
    async with graph.engine.open_member(
            UNIT, A, GraphReadTime(datetime.now(UTC)), HOLDING_BUDGET) as read:
        session = read._session
        found = await (SqlGraphRead._read_live(session, ids, {}) if each
                       else session._read_live(ids, {}))
    return found


async def test_each_row_of_a_class_is_answered_as_if_it_were_asked_for_alone(scenario):
    pairs = await _pairs(scenario)
    async with scenario.engine.begin() as conn:
        # One that was deleted at its source, and one whose row is not there any more.
        await conn.execute(sa.insert(REGISTRY).values(
            id="msg:gone", unit=UNIT, kind="item", table_name="messages", state="tombstoned",
            tombstoned_at=ago(hours=1), content_hash="0" * 64))
        ids = tuple(await conn.scalars(sa.select(REGISTRY.c.id).where(
            REGISTRY.c.unit == UNIT, REGISTRY.c.table_name != "forget_request")))
    graph = _Graph(scenario, managed_member_access(
        scenario.persons, _HerPostsOff, policy=scenario.policy)[1])
    together, alone = await _admitted(graph, ids), {}
    for key in ids:
        alone |= await _admitted(graph, (key,))
    assert together == alone
    by_row = await _admitted(graph, ids, each=True)
    assert together.keys() == by_row.keys()
    for key, (route, image, removed) in by_row.items():
        assert together[key][0] == route and together[key][2] == removed
        # The same limits, and beside them only what the row's shape says.
        assert {name: together[key][1].get(name) for name in image} == image, key
    assert set(pairs.values()) <= together.keys() and "msg:gone" in together
    assert not pairs.keys() & together.keys()


async def test_a_shape_tells_of_every_kind_of_row_what_the_whole_row_tells(
    door, scenario, monkeypatch,
):
    await every_form(door, scenario)
    async with scenario.engine.connect() as conn:
        nora = await conn.scalar(sa.select(MESSAGES.c.id).where(
            MESSAGES.c.graph_id == "item:nora-message"))
    await touch(scenario, "message_edit", "item:nora-edit", nora, person=None, body="again")
    await claim(scenario, "claim:guess", part="guess", identities=[A], confidence="low")
    await intention(scenario, "intention:due", delivery_mode="choose_moment",
                    trigger={"kind": "time", "at": _iso(ago(hours=-5)), "zone": "UTC"})
    await intention(scenario, "intention:over", state="ended")
    asked = [{"until": _iso(NOW)}, {"open": "true"}]
    narrow = [await door.payload(**one) for one in asked]
    opened = _MemberSession.open_rows

    async def whole(session: Any, ids: Any, *, projection: str = "content") -> Any:
        return await opened(
            session, ids, projection="content" if projection == "shape" else projection)

    monkeypatch.setattr(_MemberSession, "open_rows", whole)
    assert narrow == [await door.payload(**one) for one in asked]
    by_id = {item["id"]: item for page in narrow for item in page["items"]}
    assert by_id["item:nora-edit"]["by"] == "nora"
    assert by_id["intention:due"]["due_at"] and by_id["intention:over"]["ending"] == "achieved"


class _Watched(dict):
    """An image that notes which of its fields are asked for."""

    asked: ClassVar[set[str]] = set()

    def get(self, name: Any, default: Any = None) -> Any:
        self.asked.add(name)
        return super().get(name, default)

    def __getitem__(self, name: Any) -> Any:
        self.asked.add(name)
        return super().__getitem__(name)


async def test_no_rule_asks_for_a_field_that_is_not_part_of_the_class(scenario, monkeypatch):
    await _pairs(scenario)
    await row(scenario, "nora_pass_output", "output:note", people=(A,), id="note",
              output_kind="handoff_note", content={"text": "handed over"})
    admit = SqlGraphRead._admit

    async def watched(session: Any, routes: Any, versions: Any) -> Any:
        return await admit(session, routes, {
            key: (_Watched(image), revoked) for key, (image, revoked) in versions.items()})

    monkeypatch.setattr(SqlGraphRead, "_admit", watched)
    _Watched.asked = set()
    async with scenario.engine.connect() as conn:
        ids = tuple(await conn.scalars(sa.select(REGISTRY.c.id).where(
            REGISTRY.c.unit == UNIT, REGISTRY.c.table_name != "forget_request")))
    await _admitted(
        _Graph(scenario, managed_member_access(
        scenario.persons, _HerPostsOff, policy=scenario.policy)[1]), ids)
    # When a row happened is asked for a replay's clock alone, which no member's read has.
    decides = _Watched.asked - {"occurred_at", "asserted_at"}
    assert {"exposure", "lineage", "state", "part", "conversation_type", "output_kind",
            "pointer_kind"} <= decides
    assert not decides & _OWN


def test_each_sighting_is_decided_alone():
    image = {"part": SIGHTING_PART, "state": "live"}
    keys = ("claim:one", "claim:two")
    rows = ClassedRows(
        {key: RowRoute(key, "claim", "claim", False, False, None) for key in keys},
        dict.fromkeys(keys, (image, False)), dict.fromkeys(keys, "alike"))
    assert rows.heads(set()) == {key: key for key in keys}


async def test_a_row_named_with_the_wrong_table_is_not_taken_to_be_missing(scenario):
    await claim(scenario, "claim:misnamed")
    async with _Graph(scenario).engine.open_member(
            UNIT, A, GraphReadTime(datetime.now(UTC)), HOLDING_BUDGET) as read:
        with pytest.raises(GraphReadError, match="row_version_unavailable"):
            await read._session._read_live(("claim:misnamed",), {"claim:misnamed": "intention"})


async def test_a_shape_is_read_without_the_words_of_any_row(scenario):
    said = "Words nobody asked for"
    await message(scenario, "msg:worded", said)
    await claim(scenario, "claim:worded", content={"text": said}, title=said)
    await intention(scenario, "intention:worded", content=said)
    keys = ("msg:worded", "claim:worded", "intention:worded")
    async with _Graph(scenario).engine.open_member(
            UNIT, A, GraphReadTime(datetime.now(UTC)), HOLDING_BUDGET) as read:
        opened = await read.open_rows(keys, projection="shape")
        assert opened.status == "ok" and len(opened.values) == 3
        assert said not in repr(opened.values)
        assert {row.graph_id: row.image["reasoning"] for row in opened.values}[
            "claim:worded"] == "told"
        whole = await read.open_rows(keys)
        assert repr(whole.values).count(said) >= 3
