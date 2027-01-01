"""Holdings on real Postgres, through the public door, under the member authority.

The world is the threads world: A and B both view the group room, each holds a direct room,
and only B views the other room. Rows are written as live passes write them, with no
`occurred_at`, except where a test says a row was backfilled.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door
from nora.domain.authentication import PersonSession
from nora.domain.managed import check_unavailable
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, FORGET_REQUEST, INTENTION, REGISTRY
from nora.infra.sql.schema import MESSAGES
from nora.memory import holdings_route
from nora.memory.app.threads import ThreadReads
from nora.obs.metrics import Metrics
from nora.testing.session_authority import FakeSessionAuthority
from tests.infra.test_graph_threads import (
    DM_A,
    DM_B,
    A,
    B,
    _Bindings,
    _Graph,
    _label,
    _screen,
    said_in,
)
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT

NOW = datetime.now(UTC).replace(microsecond=0)
TOKENS = {A: "synthetic-holdings-token-a", B: "synthetic-holdings-token-b"}
SENTENCE = "Nora's own sentence"


def ago(**delta: float) -> datetime:
    return NOW - timedelta(**delta)


async def claim(scenario: Any, key: str, *, room: str | None = ROOM, part: str = "situation",
                state: str = "live", at: datetime | None = None, **fields: Any) -> str:
    row: dict[str, Any] = {
        "id": key, "unit": UNIT, "kind": "claim", "basis": "inferred", "reasoning": "told",
        "confidence": "high", "part": part, "content": {"text": f"{SENTENCE}: {key}"},
        "state": state, "writer": "fixture", "exposure": "external",
        "origin_room": said_in(room) if room else None, "asserted_at": at or ago(hours=1),
    }
    if part == "guess":
        row |= {"prediction": "it rains", "window_end": NOW + timedelta(days=1)}
    if part == "grade":
        row |= {"grade": "holds"}
    await scenario.graph.create(CLAIM, row | fields)
    return key


async def intention(scenario: Any, key: str, *, room: str | None = ROOM, state: str = "open",
                    at: datetime | None = None, **fields: Any) -> str:
    row: dict[str, Any] = {
        "id": key, "unit": UNIT, "kind": "intention", "basis": "committed", "state": state,
        "writer": "fixture", "exposure": "external", "origin_room": said_in(room) if room
        else None, "asserted_at": at or ago(hours=1), "owner": "nora", "owed_to": A,
        "identities": [A], "form": "achieve", "content": f"{SENTENCE}: {key}",
        "done_when_form": "act_event", "done_when": {"act": "fixture"},
        "delivery_mode": "when_it_comes_up",
    }
    if state == "ended":
        row |= {"ending": "achieved", "ended_at": ago(minutes=30)}
    await scenario.graph.create(INTENTION, row | fields)
    return key


async def edge(scenario: Any, source: str, target: str, kind: str = "rests_on", *,
               at: datetime | None = None, **fields: Any) -> None:
    await scenario.graph.create(EDGE, {
        "id": f"edge:{kind}:{source}:{target}", "unit": UNIT, "kind": "edge",
        "basis": "computed", "state": "live", "exposure": "external", "writer": "fixture",
        "type": kind, "src_id": source, "dst_id": target,
        "asserted_at": at or ago(hours=2), **fields,
    })


async def forget(scenario: Any, target: str) -> None:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=f"forget:{target}", unit=UNIT, kind="item", table_name="forget_request"))
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            graph_id=f"forget:{target}", unit=UNIT, author=A, delete_now=False,
            targets=[target], asserted_at=NOW))


class Door:
    """The public door serving holdings, with the member engine reading real Postgres."""

    def __init__(self, client: Any, graph: _Graph, metrics: Metrics) -> None:
        self.client, self.graph, self.metrics = client, graph, metrics

    async def get(self, path: str = "", viewer: str = A, **query: Any) -> tuple[int, Any]:
        query = {"unit": UNIT, **query} if not path else query
        url = f"/v1/graph/holdings{path}" + (f"?{urlencode(query)}" if query else "")
        response = await self.client.get(
            url, headers={"Authorization": f"Bearer {TOKENS[viewer]}"})
        body = await response.json()
        return response.status, body

    async def payload(self, path: str = "", viewer: str = A, **query: Any) -> Any:
        status, body = await self.get(path, viewer, **query)
        assert status == 200 and body["outcome"] == "ok", body
        return body["payload"]

    async def bytes_of(self, path: str = "", viewer: str = A, **query: Any) -> str:
        """The whole answer but its read time and trace."""
        status, body = await self.get(path, viewer, **query)
        return json.dumps({"status": status, **{k: v for k, v in body.items()
                                                 if k not in ("when", "trace")}})


def route_of(graph: Any, *, names: Any = None, engine: Any = None) -> Any:
    return holdings_route(
        graph=engine or graph.engine, bindings=names or _Bindings(),
        viewer_access=graph.ask, screen=_screen(), room_label=_label,
        read_timeout=60)  # what is tested is the answer, not how busy the machine is


async def make_door(
    scenario: Any, aiohttp_client: Any, *, names: Any = None,
    engine: Callable[[Any], Any] | None = None,
) -> Door:
    """The door over `scenario`; `names` answers who people are, `engine` wraps the engine."""
    async with scenario.engine.begin() as conn:
        # Each room's recorded line tells what it is; it happened before any window a test
        # reads, so a window holds only what the test writes.
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id.like("line:%"))
                           .values(occurred_at=ago(days=800)))
    graph = _Graph(scenario)
    sessions = FakeSessionAuthority()
    for person, token in TOKENS.items():
        sessions.mint(token, PersonSession(
            session_id=f"sess-{person}", external_id=person, authenticated_at=NOW,
            expires_at=NOW + timedelta(days=1), methods=("code",)))
    metrics = Metrics()
    route = route_of(graph, names=names, engine=engine(graph.engine) if engine else None)
    app = build_public_door(routes=(route,), metrics=metrics, bindings=graph.bindings,
                            sessions=sessions)
    return Door(await aiohttp_client(app), graph, metrics)


@pytest.fixture
async def door(scenario: Any, aiohttp_client: Any) -> Door:
    return await make_door(scenario, aiohttp_client)


def _rows(page: Mapping[str, Any]) -> list[tuple[str, str, str | None]]:
    return [(item["id"], item["state"], item["ended_at"]) for item in page["items"]]


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


async def test_every_kind_and_state_answers_as_the_states_table_says(door, scenario):
    """Done when 1: through the real door, each row is sent as the table says, or not."""
    valid_end, retired_at = ago(hours=20), ago(hours=3)
    sent = {
        "claim:current": await claim(scenario, "claim:current", at=ago(hours=1)),
        "claim:own-fact": await claim(scenario, "claim:own-fact", part="fact", identities=[A],
                                      at=ago(hours=2)),
        "claim:disputed": await claim(scenario, "claim:disputed", state="awaiting_weighing",
                                      at=ago(hours=4)),
        "claim:ended": await claim(scenario, "claim:ended", valid_to=valid_end, at=ago(hours=5)),
        "intention:open": await intention(scenario, "intention:open", at=ago(hours=6)),
        "intention:ended": await intention(scenario, "intention:ended", state="ended",
                                           at=ago(hours=7)),
        # Backfilled: its time is when it happened, not when it was written.
        "claim:backfilled": await claim(scenario, "claim:backfilled", at=ago(minutes=1),
                                        occurred_at=ago(hours=8)),
    }
    await claim(scenario, "claim:sit-base", state="superseded", at=ago(hours=9))
    await claim(scenario, "claim:sit-retired", state="retired", replaces="claim:sit-base",
                at=retired_at)
    await claim(scenario, "claim:sit-retired-valid", state="retired", valid_to=valid_end,
                at=ago(hours=3, minutes=30))
    for key, fields in {
        "claim:retired-fact": {"part": "fact", "state": "retired", "identities": [A]},
        "claim:retired-trait": {"part": "trait", "state": "retired", "identities": [A]},
        "claim:retired-guess": {"part": "guess", "state": "retired", "identities": [A]},
        "claim:hidden": {"state": "hidden"},
        "claim:tombstoned": {"state": "tombstoned"},
        "claim:superseded": {"state": "superseded"},
        "claim:lesson": {"part": "lesson"},
        "claim:grade": {"part": "grade", "identities": [A]},
        "claim:skill": {"part": "skill"},
    }.items():
        await claim(scenario, key, **fields)
    await intention(scenario, "intention:superseded", state="superseded")
    page = await door.payload()
    assert _rows(page) == [
        ("claim:current", "current", None),
        ("claim:own-fact", "current", None),
        ("claim:sit-retired", "settled", _iso(retired_at)),
        ("claim:sit-retired-valid", "settled", _iso(valid_end)),
        ("claim:disputed", "disputed", None),
        ("claim:ended", "settled", _iso(valid_end)),
        ("intention:open", "open", None),
        ("intention:ended", "ended", _iso(ago(minutes=30))),
        ("claim:backfilled", "current", None),
    ]
    assert page["order"] == "at desc,id" and page["complete"] and page["next_cursor"] is None
    by_id = {item["id"]: item for item in page["items"]}
    assert by_id["claim:backfilled"]["at"] == _iso(ago(hours=8))
    assert by_id["claim:own-fact"]["form"] == "fact"
    assert by_id["intention:open"]["form"] == "achieve"
    assert by_id["claim:current"]["confidence"] == "high"
    assert by_id["intention:open"]["confidence"] is None
    assert by_id["intention:ended"]["ending"] == "achieved"
    assert by_id["intention:open"]["people"] == [{"id": A, "name": "A"}]
    room = by_id["claim:current"]["room"]
    assert room["name"] == "Friday crew" and room["id"].startswith("room:")
    assert all(item["text"] is None for item in page["items"])
    assert set(sent) <= set(by_id)


async def _hidden_world(scenario: Any, visible: str) -> None:
    """One hidden row of each kind, and an edge from a visible row to each."""
    hidden = [
        await claim(scenario, "claim:b-fact", part="fact", identities=[B]),
        await claim(scenario, "claim:b-direct", room=DM_B),
        await intention(scenario, "intention:b-direct", room=DM_B, identities=[B]),
        await claim(scenario, "claim:other-room", room=OTHER_ROOM),
        await claim(scenario, "claim:internal", exposure="internal"),
        await claim(scenario, "claim:subject-disputed", state="hidden"),
        await claim(scenario, "claim:forgotten"),
        await claim(scenario, "claim:lesson", part="lesson"),
    ]
    await forget(scenario, "claim:forgotten")
    for target in hidden:
        await edge(scenario, visible, target, "draws_on")


async def _visible_world(scenario: Any) -> dict[str, str]:
    situation = await claim(scenario, "claim:shown", at=ago(minutes=50))
    plan = await intention(scenario, "intention:plan", at=ago(minutes=40))
    await edge(scenario, plan, situation)
    return {"situation": situation, "plan": plan}


async def test_hidden_rows_and_edges_to_them_change_no_byte_of_any_answer(door, scenario):
    """Done when 2: shape, open, ids and by id, byte for byte with and without them."""
    keys = await _visible_world(scenario)
    # A cursor carries its window: `until` is pinned so two reads ask the same one.
    asks = [
        ("", {"until": _iso(NOW)}), ("", {"limit": 1, "until": _iso(NOW)}),
        ("", {"open": "true"}), ("", {"open": "true", "limit": 1}),
        ("", {"ids": f"{keys['plan']},{keys['situation']}"}), (f"/{keys['plan']}", {}),
    ]
    before = [await door.bytes_of(path, **query) for path, query in asks]
    await _hidden_world(scenario, keys["plan"])
    after = [await door.bytes_of(path, **query) for path, query in asks]
    for one, other in zip(before, after, strict=True):
        assert other == one
    assert all("b-" not in answer and "other-room" not in answer for answer in after)
    # Positive control: B sees their own direct room's rows, and the other room.
    seen = {item["id"] for item in (await door.payload(viewer=B))["items"]}
    assert {"claim:b-direct", "intention:b-direct", "claim:other-room"} <= seen


async def test_an_old_open_intention_and_situation_come_only_with_open(door, scenario):
    """Done when 5: open rows however old come with open=true and in no window."""
    old = await intention(scenario, "intention:old", at=ago(days=730))
    situation = await claim(scenario, "claim:old-situation", at=ago(days=500))
    recent = await claim(scenario, "claim:recent")
    ended = await intention(scenario, "intention:ended-old", state="ended", at=ago(days=600))
    opened = await door.payload(open="true")
    assert [item["id"] for item in opened["items"]] == sorted([old, situation, recent])
    assert ended not in {item["id"] for item in opened["items"]}
    assert opened["order"] == "id"
    year = await door.payload(since=_iso(ago(days=366)), until=_iso(NOW))
    assert [item["id"] for item in year["items"]] == [recent]
    status, _ = await door.get(since=_iso(ago(days=732)), until=_iso(ago(days=365)))
    assert status == 400


async def test_a_line_outside_the_window_keeps_its_id_and_a_hidden_one_is_absent(door, scenario):
    """Done when 6."""
    old = await claim(scenario, "claim:before-window", at=ago(days=200))
    plan = await intention(scenario, "intention:now", at=ago(hours=1))
    hidden = await claim(scenario, "claim:not-theirs", room=OTHER_ROOM)
    await edge(scenario, plan, old)
    await edge(scenario, plan, hidden)
    page = await door.payload()
    assert [item["id"] for item in page["items"]] == [plan]
    assert page["items"][0]["lines"] == [{"type": "rests_on", "to": old}]


async def test_by_id_gives_the_thread_an_anchor_opens_and_null_otherwise(door, scenario):
    """Done when 7: the address opens in the threads read."""
    plan = await intention(scenario, "intention:anchor", at=ago(hours=2))
    child = await intention(scenario, "intention:child", at=ago(hours=1))
    await edge(scenario, child, plan, "serves")
    anchored = await door.payload(f"/{plan}")
    assert anchored["thread"] is not None and anchored["text"] == f"{SENTENCE}: {plan}"
    assert anchored["unit"] == UNIT
    assert (await door.payload(f"/{child}"))["thread"] is None
    threads = ThreadReads(graph=door.graph.engine, bindings=_Bindings(),
                          viewer_access=door.graph.ask, screen=_screen(), room_label=_label)
    opened = await threads.get_thread(A, thread_id=anchored["thread"])
    assert opened.payload is not None and opened.payload.text == f"{SENTENCE}: {plan}"
    assert opened.payload.anchor == plan


async def test_access_lost_is_nothing_found_and_undecided_is_unavailable(door, scenario):
    """Done when 8."""
    key = await claim(scenario, "claim:shared")
    assert [item["id"] for item in (await door.payload())["items"]] == [key]
    door.graph.scopes[A] = replace(door.graph.scopes[A], rooms=frozenset(),
                                   room_units={})
    for path, query in ((f"/{key}", {}), ("", {"ids": key})):
        status, body = await door.get(path, **query)
        assert (status, body["outcome"], body["payload"]) == (200, "nothing_found", None)

    async def undecided(viewer: str) -> Any:
        return check_unavailable()

    door.graph.ask = undecided  # type: ignore[method-assign]
    door.graph.engine._viewer_access = undecided
    for path, query in (("", {}), ("", {"open": "true"}), ("", {"ids": key}), (f"/{key}", {})):
        status, body = await door.get(path, **query)
        assert (status, body["outcome"], body["payload"]) == (503, "unavailable", None)


async def test_only_the_holder_with_direct_reads_her_sentence_on_their_direct_room(door, scenario):
    """Done when 9: what people said is never here; her sentence is, to its holder."""
    key = await claim(scenario, "claim:direct-a", room=DM_A)
    words = await door.payload(ids=key)
    assert [(item["id"], item["text"], item["room"]) for item in words["items"]] == [
        (key, f"{SENTENCE}: {key}", None)]
    _, body = await door.get(f"/{key}", viewer=B)
    assert body["outcome"] == "nothing_found"
    door.graph.scopes[A] = replace(door.graph.scopes[A], direct_units=frozenset())
    _, body = await door.get(ids=key)
    assert body["outcome"] == "nothing_found"
    assert (await door.payload())["items"] == []


@pytest.mark.parametrize("query", [
    {"limit": 1001},
    {"ids": ",".join(f"claim:{n}" for n in range(51))},
    {"since": _iso(ago(days=367)), "until": _iso(NOW)},
    {"since": _iso(ago(days=367))},
    {"since": _iso(ago(days=1)), "until": _iso(ago(days=2))},
    {"open": "true", "since": _iso(ago(days=1))},
    {"ids": "claim:a", "open": "true"},
])
async def test_limits_and_impossible_windows_are_bad_requests(door, scenario, query):
    """Done when 10."""
    status, _ = await door.get(**query)
    assert status == 400


async def test_a_cursor_of_another_query_is_a_bad_request(door, scenario):
    """Done when 10: a cursor walks only the query that gave it."""
    for n in range(3):
        await claim(scenario, f"claim:walk-{n}", at=ago(hours=n + 1))
    windowed = (await door.payload(limit=1))["next_cursor"]
    opened = (await door.payload(open="true", limit=1))["next_cursor"]
    assert windowed and opened
    for query in ({"cursor": windowed, "open": "true"}, {"cursor": opened},
                  {"cursor": windowed, "since": _iso(ago(days=2))},
                  {"cursor": windowed, "unit": "another-unit"},
                  {"cursor": windowed, "ids": "claim:walk-0"}):
        status, _ = await door.get(**query)
        assert status == 400, query
    assert (await door.get(cursor=windowed))[0] == 200


async def test_no_log_span_or_metric_names_a_row_a_person_a_room_or_words(
    door, scenario, caplog, exported_spans,
):
    """Done when 12."""
    keys = await _visible_world(scenario)
    caplog.set_level("DEBUG")
    door.graph.engine._viewer_access = door.graph.ask
    for path, query in (("", {}), ("", {"open": "true"}), ("", {"ids": keys["plan"]}),
                        (f"/{keys['plan']}", {}), (f"/{keys['situation']}", {"x": "1"})):
        await door.get(path, **query)
    # The test server logs each request line; the public door is served without that log.
    logged = [record.getMessage() for record in caplog.records if record.name != "aiohttp.access"]
    spans = [span.to_json() for span in exported_spans.get_finished_spans()]
    told = json.dumps([logged, spans, door.metrics.render()])
    assert "holdings" in told  # the metrics were read: the door counts each read by collection
    for secret in (*keys.values(), A, B, ROOM, SENTENCE, "Friday crew"):
        assert secret not in told
