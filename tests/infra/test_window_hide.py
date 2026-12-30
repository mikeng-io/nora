"""Infra tests proving recorded deliveries are hidden from eval windows."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves imported fixture names.
from collections.abc import Collection
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from evals.case import Anchor, Case, Stimulus, Window, World
from evals.window_stimulus import hide_window_deliveries
from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.analytics.units import PersonScope
from nora.config import AnalyticsConfig
from nora.domain.lineage import LiveRoom
from nora.domain.models import DeliveryStatus, PersonRef
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    GRAPH_STIMULUS,
    REGISTRY,
)
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.graph_revocation_schema import GRAPH_AGGREGATE_REVOCATION
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.rollups import UnitRooms
from nora.infra.sql.schema import (
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGES,
    ROW_HISTORY,
)
from nora.memory import ReadingRoom
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.subject import window_hide
from nora.subject.eval_evidence import EvidenceError
from nora.subject.trial_foreign_keys import require_no_orphans
from nora.subject.window_mark import mark_unit_window
from tests.infra.test_item_registration import (
    _AT,
    _AUTHOR,
    _CIRCLE,
    _PERSON,
    _ROOM,
    _UNIT,
    _registration,
    _Writer,
    engine,  # noqa: F401
)

_SELF = frozenset({"generated-nora"})


def _scope() -> tuple[UnitRooms, dict[str, PersonScope]]:
    rooms = UnitRooms(_UNIT, (("signal", _ROOM),), (_PERSON,), {("signal", _AUTHOR): _PERSON})
    people = {_PERSON: PersonScope(subject=_PERSON, circles=(_CIRCLE,))}
    return rooms, people


async def _append_message(
    records: SqlRecordStore, writer: _Writer, *, at: datetime, body: str,
    is_nora: bool, conversation_id: str = _ROOM,
) -> tuple[int, str]:
    msg = replace(
        writer._message(),
        conversation_id=conversation_id,
        sender_id="generated-nora" if is_nora else _AUTHOR,
        sender_name="Nora" if is_nora else "Member",
        timestamp=int(at.timestamp() * 1000),
        body=body,
    )
    row_id = await records.append(
        message=msg,
        is_nora=is_nora,
        delivery_status=DeliveryStatus.SENT,
        person_id=None if is_nora else _PERSON,
    )
    async with records._engine.connect() as conn:
        graph_id = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == row_id))
    assert graph_id is not None
    return row_id, str(graph_id)


async def _seed_hide_scenario(
    engine: AsyncEngine, records: SqlRecordStore, writer: _Writer, since: datetime,
) -> dict[str, tuple[int, str]]:
    """Two deliveries among what else the room said, one sharing an exchange with the answer."""
    said = {
        "before": (-timedelta(seconds=25), "Historical reminder before window.", True),
        "ask": (timedelta(minutes=2), "Remind me tomorrow at 8am and 10am.", False),
        "reply": (timedelta(minutes=2, seconds=4), "Sure, I will remind you at 8 and 10.", True),
        "deliv_1": (timedelta(hours=1), "Recorded 8am reminder delivery.", True),
        "followup_reply": (timedelta(hours=1, seconds=20), "Ordinary reply after it.", True),
        "shared": (timedelta(hours=2), "Recorded combined 10am reminder delivery.", True),
        "after_shared": (timedelta(hours=2, minutes=2), "Got it, brought the tool.", False),
    }
    rows = {
        name: await _append_message(records, writer, at=since + offset, body=body, is_nora=is_nora)
        for name, (offset, body, is_nora) in said.items()
    }
    async with engine.begin() as conn:
        await SqlExchanges().rebuild_exchanges(conn, historical=True)
        await conn.execute(sa.delete(GRAPH_STIMULUS))
    return rows


async def _assert_graph_and_artifacts_clean(
    engine: AsyncEngine, hidden_ids: list[int], hidden_gids: list[str],
    hist_gid: str, until: datetime,
) -> None:
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(REGISTRY).where(
            REGISTRY.c.id.in_(hidden_gids),
        )) == 0
        assert await conn.scalar(sa.select(sa.func.count()).select_from(EDGE).where(
            sa.or_(EDGE.c.src_id.in_(hidden_gids), EDGE.c.dst_id.in_(hidden_gids)),
        )) == 0
        exchanges = (await conn.execute(sa.select(
            GRAPH_EXCHANGE.c.state, GRAPH_EXCHANGE.c.text, GRAPH_EXCHANGE.c.members,
        ))).all()
        assert all(row.state == "live" for row in exchanges)
        assert all("Recorded 8am reminder" not in (row.text or "") for row in exchanges)
        assert all("Recorded combined 10am reminder" not in (row.text or "") for row in exchanges)
        assert any("Got it, brought the tool." in (row.text or "") for row in exchanges)
        assert all(
            all(gid not in (row.members or ()) for gid in hidden_gids) for row in exchanges
        )
        search_texts = list(await conn.scalars(sa.select(GRAPH_SEARCH.c.text)))
        assert all("Recorded 8am reminder" not in (t or "") for t in search_texts)
        assert all("Recorded combined 10am reminder" not in (t or "") for t in search_texts)

        # Graph query engine returns nothing for the hidden message ids, and still reads hist_gid.
        member = PersonRef(_PERSON, "Member", {_AUTHOR})
        persons = Persons(by_person={_PERSON: member}, index={("signal", _AUTHOR): _PERSON})
        room = Conversation(
            platform="signal", ids=frozenset({_ROOM}), persons=frozenset({_PERSON}),
            primary_id=_ROOM, unit=_UNIT,
        )
        policy = Policy(conversations=(room,))
        access = IdentityAccess(file_persons=persons, file_policy=policy)
        lineage = LineagePolicy.from_policy(policy, access=access)
        qe = SqlGraphQueryEngine(engine, access, lineage)
        read_room = ReadingRoom("signal", _ROOM, LiveRoom(frozenset({_PERSON})))
        budget = GraphReadBudget(16, 16, 8, 32, 16, 12)
        async with qe.open_audience(
            read_room, frozenset(), GraphReadTime(until + timedelta(minutes=1)), budget,
        ) as read:
            resolved = await read.resolve_rows((*hidden_gids, hist_gid))
        assert resolved.status == "ok"
        returned_ids = {r.graph_id for r in resolved.values}
        assert all(gid not in returned_ids for gid in hidden_gids)
        assert hist_gid in returned_ids

        # Zero revocation, deletion, edit or history artifacts that Nora could notice.
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MESSAGES).where(
            MESSAGES.c.hidden_at.is_not(None),
        )) == 0
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MESSAGE_DELETE)) == 0
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MESSAGE_EDIT)) == 0
        assert await conn.scalar(
            sa.select(sa.func.count()).select_from(GRAPH_AGGREGATE_REVOCATION),
        ) == 0
        assert await conn.scalar(sa.select(sa.func.count()).select_from(ROW_HISTORY).where(
            ROW_HISTORY.c.table_name == "messages",
            sa.cast(ROW_HISTORY.c.row_key["id"].astext, sa.Integer).in_(hidden_ids),
        )) == 0
        await require_no_orphans(conn)


async def _hide(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, ids: Collection[int], *,
    kept: Collection[int] = (), hours: float = 5,
) -> None:
    """Hide in this test's own database, which carries no clone's name."""
    monkeypatch.setattr(window_hide, "is_disposable_clone", lambda _: True)
    await window_hide.hide_clone_recorded_deliveries(
        engine.url.render_as_string(hide_password=False),
        [window_hide.NamedDeliveries(
            _AT, _AT + timedelta(hours=hours), frozenset(ids), frozenset(kept))],
        platform="signal", room=_ROOM)


async def test_the_named_deliveries_leave_no_trace_and_the_rest_stays(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    since = _AT
    until = _AT + timedelta(hours=5)
    reg = _registration(clock=lambda: since)
    records = SqlRecordStore(engine, registration=reg, self_ids=lambda _p: _SELF)
    rows = await _seed_hide_scenario(engine, records, _Writer(engine, reg), since)
    named = {name: rows.pop(name) for name in ("deliv_1", "shared")}

    await _hide(engine, monkeypatch, [row_id for row_id, _ in named.values()])

    unit_rooms, people = _scope()
    await mark_unit_window(
        engine, unit=_UNIT, since=since, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=unit_rooms, people=people,
    )
    async with engine.connect() as conn:
        raised = set(await conn.scalars(sa.select(GRAPH_STIMULUS.c.graph_id)))
    assert raised.isdisjoint(graph_id for _, graph_id in named.values())
    assert rows["after_shared"][1] in raised
    recent = {row.id for row in await records.recent(conversation_id=_ROOM, limit=50)}
    assert recent == {row_id for row_id, _ in rows.values()}
    await _assert_graph_and_artifacts_clean(
        engine, [row_id for row_id, _ in named.values()],
        [graph_id for _, graph_id in named.values()], rows["before"][1], until,
    )


async def test_an_id_that_is_no_delivery_of_the_window_hides_nothing(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member's, none, one before the window, one after it, one not sent, another unit's; and
    the same of the one that is to stay."""
    reg = _registration(clock=lambda: _AT)
    records = SqlRecordStore(engine, registration=reg, self_ids=lambda _p: _SELF)
    rows = await _seed_hide_scenario(engine, records, _Writer(engine, reg), _AT)
    ids = {name: row_id for name, (row_id, _) in rows.items()}
    async with engine.begin() as conn:
        # Neither history nor the keys to a unit that is not there.
        await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
        for name, values in (("reply", {"delivery_status": "failed"}),
                             ("followup_reply", {"unit": "another"})):
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == ids[name]).values(values))
    before = await _count_messages(engine)
    for wrong in (ids["ask"], 2**31 - 1, ids["before"], ids["shared"], ids["reply"],
                  ids["followup_reply"]):
        for hidden, kept in (([ids["deliv_1"], wrong], ()), ([ids["deliv_1"]], [wrong])):
            with pytest.raises(EvidenceError, match=rf"in the window, in its unit: \[{wrong}\]"):
                await _hide(engine, monkeypatch, hidden, kept=kept, hours=1.5)
    assert await _count_messages(engine) == before
    await _hide(engine, monkeypatch, [], kept=[ids["deliv_1"]], hours=1.5)
    assert await _count_messages(engine) == before


async def _count_messages(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        return await conn.scalar(sa.select(sa.func.count()).select_from(MESSAGES)) or 0


@pytest.mark.parametrize("end", ["other", "third"], ids=["chain", "ring"])
async def test_a_removed_node_takes_every_link_that_hangs_on_its_links(engine, end) -> None:
    """The third link hangs on the second and that on the first; in a ring the first ends at it."""
    links = {"first": ("note", end), "second": ("first", "other"), "third": ("second", "other"),
             "stays": ("kept", "other")}
    async with engine.begin() as conn:
        for name in ("note", "kept", "other", *links):
            await conn.execute(sa.insert(REGISTRY).values(
                id=name, unit=_UNIT, kind="edge" if name in links else "claim"))
        for name, (source, target) in links.items():
            await conn.execute(sa.insert(EDGE).values(
                id=name, unit=_UNIT, kind="edge", basis="observed", state="live", writer="test",
                exposure="internal", src_id=source, dst_id=target, type="about"))
        await window_hide._delete_graph_keys(conn, {(_UNIT, "note")}, set())
        assert list(await conn.scalars(sa.select(EDGE.c.id))) == ["stays"]
        assert set(await conn.scalars(sa.select(REGISTRY.c.id))) == {"kept", "other", "stays"}
        await require_no_orphans(conn)


async def test_hiding_refuses_a_database_that_is_no_disposable_clone() -> None:
    with pytest.raises(EvidenceError, match="disposable eval clone"):
        await window_hide.hide_clone_recorded_deliveries(
            "postgresql+asyncpg://user:pass@localhost:5432/nora_e6_ready_oct2", [],
            platform="signal", room=_ROOM)


def _case(recorded: tuple[int, ...] | None, until: datetime) -> Case:
    return Case(
        id="generated.window.hide",
        version=2,
        anchor=Anchor("signal", _ROOM, int(_AT.timestamp() * 1000)),
        requires=(),
        stimuli=(Stimulus(id="morning", window=Window(
            until_ms=int(until.timestamp() * 1000), recorded_deliveries=recorded,
            keep_delivery=14)),),
        expect=(),
        counterfactual=None,
        world=World({}, {}, {}, {}),
        seed=None,
        facts={},
        tags=(),
    )


async def test_a_window_hides_what_it_names_and_records_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    from opentelemetry.sdk.trace import TracerProvider

    from evals import window_stimulus
    from nora.subject.eval_evidence import RunEvidence
    from nora.subject.sandbox import eval_live_slot

    until = _AT + timedelta(hours=17)
    seen: list[tuple] = []

    async def fake_hide(url: str, windows: Any, *, platform: str, room: str) -> None:
        seen.append((url, windows, platform, room))

    monkeypatch.setattr(window_stimulus, "hide_clone_recorded_deliveries", fake_hide)
    with eval_live_slot() as lock_fd:
        evidence = RunEvidence(
            run_id="generated-hide-test", metadata={},
            lock_fd=lock_fd, private_root=tmp_path / "capture",
        )
        with evidence.capture(TracerProvider()):
            assert await hide_window_deliveries("trial", _case((10, 11), until), _AT) == 2
            events = [
                e for e in evidence.since((0, 0))
                if e["kind"] == "window.hidden_recorded_deliveries"
            ]
    assert seen == [("trial", [window_hide.NamedDeliveries(
        _AT, until, frozenset({10, 11}), frozenset({14}))], "signal", _ROOM)]
    [event] = events
    assert (event["count"], event["kept_message_ids"], event["windows"]) == (2, [14], [{
        "since_ms": int(_AT.timestamp() * 1000), "until_ms": int(until.timestamp() * 1000),
    }])
    with pytest.raises(EvidenceError, match="must name the recorded deliveries"):
        await hide_window_deliveries("trial", _case(None, until), _AT)
