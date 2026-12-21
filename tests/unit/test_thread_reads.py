"""Thread assembly over the in-memory member read: what times and rows a thread may show."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any

from nora.domain.managed import ManagedPerson, PersonLifecycle
from nora.memory.app.threads import ThreadReads
from nora.memory.domain.graph import EdgeType
from nora.memory.domain.query_engine import GraphEdge, GraphRow
from nora.memory.domain.threads import thread_address
from nora.people import ViewerScopes
from nora.testing import FakeGraphQueryEngine, FakeGraphVersion

UNIT, VIEWER = "unit-threads", "fixture-viewer"
GROUP, DIRECT = "group-room", "direct-room"
SAID = datetime(2026, 11, 1, 9, tzinfo=UTC)
ENDED = SAID + timedelta(hours=1)
LATER = SAID + timedelta(days=3)
NOW = SAID + timedelta(days=10)


async def _access(viewer: str) -> ViewerScopes:
    return ViewerScopes(
        units=frozenset({UNIT}), rooms=frozenset({("signal", GROUP)}),
        direct_units=frozenset({UNIT}), room_units=MappingProxyType({("signal", GROUP): UNIT}),
    )


class _Bindings:
    async def canonical_person(self, person: str) -> str | None:
        return person

    async def person(self, person: str) -> ManagedPerson:
        return ManagedPerson(person, PersonLifecycle.ACTIVE, display_name="Viewer")

    async def identity_held(self, person: str) -> bool:
        return False


def _engine(*rows: GraphRow) -> FakeGraphQueryEngine:
    engine = FakeGraphQueryEngine(
        {("signal", GROUP): UNIT, ("signal", DIRECT): UNIT},
        viewer_access=_access, holders={("signal", DIRECT): VIEWER},
    )
    engine.versions.extend(FakeGraphVersion(row, recorded_at=SAID) for row in rows)
    return engine


def _reads(engine: FakeGraphQueryEngine) -> ThreadReads:
    return ThreadReads(graph=engine, bindings=_Bindings(), viewer_access=_access,  # type: ignore[arg-type]
                       screen=lambda text: None, clock=lambda: NOW)


def _intention(key: str, *, room: str = GROUP, ended: bool = False) -> GraphRow:
    image: dict[str, Any] = {"content": key, "identities": []}
    if ended:
        image.update(ending="achieved", ended_at=ENDED.isoformat())
    return GraphRow(UNIT, key, "intention", "intention", "ended" if ended else "open", None,
                    image=image, asserted_at=SAID, origin_room=room, exposure="external")


def _edge(source: str, target: str, kind: EdgeType) -> GraphRow:
    return GraphRow(UNIT, f"edge:{source}:{target}", "edge", "edge", "live", None,
                    edge=GraphEdge(source, target, kind), image={}, asserted_at=SAID,
                    origin_room=GROUP, exposure="external")


async def test_a_closer_the_thread_may_not_show_never_sets_its_change_time():
    # The viewer may read their own direct room's words, but a thread never shows them.
    closer = GraphRow(UNIT, "closer", "item", "messages", "live", LATER,
                      image={"body": "done"}, asserted_at=LATER, origin_room=DIRECT,
                      exposure="external")
    engine = _engine(_intention("plan"), _intention("step", room=DIRECT, ended=True), closer,
                     _edge("step", "plan", "serves"), _edge("step", "closer", "closed_by"))
    listed = (await _reads(engine).list_threads(VIEWER, unit=UNIT)).payload
    assert [t.changed_at for t in listed.items] == [ENDED]


async def test_an_ended_intention_a_thread_rests_on_shows_its_end_never_when_it_was_said():
    engine = _engine(_intention("plan"), _intention("before", ended=True),
                     _edge("plan", "before", "rests_on"))
    thread = (await _reads(engine).get_thread(
        VIEWER, thread_id=thread_address(UNIT, "plan"))).payload
    assert [row.at for row in thread.rests_on] == [ENDED]
    assert thread.changed_at == ENDED
