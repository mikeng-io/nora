"""Infra tests proving recorded reminder deliveries are hidden from eval windows."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves imported fixture names.
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from evals.case import Anchor, Case, Stimulus, Window, World
from evals.window_stimulus import case_window_spans, hide_window_deliveries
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
    REMINDERS,
    ROW_HISTORY,
)
from nora.memory import ReadingRoom
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.subject.eval_evidence import EvidenceError
from nora.subject.trial_foreign_keys import require_no_orphans
from nora.subject.window_hide import (
    hide_clone_recorded_reminder_deliveries,
    hide_recorded_reminder_deliveries,
)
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


def _due_tick(at: datetime) -> int:
    ms = (at - datetime(1970, 1, 1, tzinfo=UTC)).total_seconds() * 1000
    return int(-(-ms // 60000))


async def _insert_reminder(
    engine: AsyncEngine, *, fired_at: datetime | None, outcome: str | None,
    state: str = "done", conversation_id: str = _ROOM,
) -> None:
    due = fired_at or _AT
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REMINDERS).values(
            id=uuid4(),
            requester_person_id=_PERSON,
            platform="signal",
            conversation_id=conversation_id,
            conversation_type="group",
            text="generated reminder",
            created_at=due - timedelta(hours=1),
            due_at=due,
            due_tick=_due_tick(due),
            state=state,
            fired_at=fired_at,
            outcome=outcome,
        ))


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
    """Seed historical, kept-reply, single-fire, shared-fire, failed and >60s messages."""
    rows: dict[str, tuple[int, str]] = {}

    # Historical reminder delivery BEFORE `since`: must stay visible.
    hist_fire = since - timedelta(seconds=30)
    await _insert_reminder(engine, fired_at=hist_fire, outcome="sent")
    rows["hist"] = await _append_message(
        records, writer, at=hist_fire + timedelta(seconds=5),
        body="Historical reminder before window.", is_nora=True,
    )

    # Member ask + recorded Nora reply inside window (no sent reminder): both stay visible.
    ask_at = since + timedelta(minutes=2)
    rows["ask"] = await _append_message(
        records, writer, at=ask_at, body="Remind me tomorrow at 8am and 10am.", is_nora=False,
    )
    rows["reply"] = await _append_message(
        records, writer, at=ask_at + timedelta(seconds=4),
        body="Sure, I will remind you at 8 and 10.", is_nora=True,
    )

    # Single sent reminder fire (delay 1.4s) followed by an ordinary Nora reply 20s later:
    # only the FIRST Nora message after fired_at is hidden; the later reply stays.
    fire_1 = since + timedelta(hours=1)
    await _insert_reminder(engine, fired_at=fire_1, outcome="sent")
    rows["deliv_1"] = await _append_message(
        records, writer, at=fire_1 + timedelta(milliseconds=1400),
        body="Recorded 8am reminder delivery.", is_nora=True,
    )
    rows["followup_reply"] = await _append_message(
        records, writer, at=fire_1 + timedelta(seconds=20),
        body="Ordinary reply shortly after reminder.", is_nora=True,
    )

    # Two sent reminder fires sharing ONE Nora message (delay 48.7s), sharing an exchange
    # with a member message right after it.
    fire_2 = since + timedelta(hours=2)
    await _insert_reminder(engine, fired_at=fire_2, outcome="sent")
    await _insert_reminder(engine, fired_at=fire_2, outcome="sent")
    rows["shared"] = await _append_message(
        records, writer, at=fire_2 + timedelta(milliseconds=48700),
        body="Recorded combined 10am reminder delivery.", is_nora=True,
    )
    rows["after_shared"] = await _append_message(
        records, writer, at=fire_2 + timedelta(minutes=2),
        body="Got it, brought the tool.", is_nora=False,
    )

    # Cancelled/failed reminder and >60s Nora message: must stay visible.
    fire_3 = since + timedelta(hours=3)
    await _insert_reminder(engine, fired_at=fire_3, outcome="failed", state="failed")
    rows["failed_after"] = await _append_message(
        records, writer, at=fire_3 + timedelta(seconds=5),
        body="Message after failed reminder.", is_nora=True,
    )
    fire_4 = since + timedelta(hours=4)
    await _insert_reminder(engine, fired_at=fire_4, outcome="sent")
    rows["late_nora"] = await _append_message(
        records, writer, at=fire_4 + timedelta(seconds=61),
        body="Nora message more than 60s after fire.", is_nora=True,
    )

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


async def test_hide_recorded_reminder_deliveries_hides_deliveries_keeps_replies_and_dedupes_shared(
    engine: AsyncEngine,
) -> None:
    """Hides sent reminder deliveries in the window, keeps replies, and handles shared fires."""
    since = _AT
    until = _AT + timedelta(hours=5)
    reg = _registration(clock=lambda: since)
    writer = _Writer(engine, reg)
    records = SqlRecordStore(engine, registration=reg, self_ids=lambda _p: _SELF)
    rows = await _seed_hide_scenario(engine, records, writer, since)

    deliv_1_id, deliv_1_gid = rows["deliv_1"]
    shared_id, shared_gid = rows["shared"]
    _hist_id, hist_gid = rows["hist"]

    hidden = await hide_recorded_reminder_deliveries(engine, windows=((since, until),))
    assert hidden.count == 2
    assert hidden.reminder_count == 3
    assert set(hidden.message_ids) == {deliv_1_id, shared_id}

    # 1. Window marking sees kept member messages and never raises stimuli for hidden rows.
    unit_rooms, people = _scope()
    await mark_unit_window(
        engine, unit=_UNIT, since=since, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=unit_rooms, people=people,
    )
    async with engine.connect() as conn:
        stim_gids = set(await conn.scalars(sa.select(GRAPH_STIMULUS.c.graph_id)))
    assert deliv_1_gid not in stim_gids
    assert shared_gid not in stim_gids
    assert rows["after_shared"][1] in stim_gids

    # 2. Transcript reads return kept messages and never the hidden deliveries.
    recent = await records.recent(conversation_id=_ROOM, limit=50)
    recent_ids = {row.id for row in recent}
    kept = ("hist", "ask", "reply", "followup_reply", "after_shared", "failed_after", "late_nora")
    assert {rows[name][0] for name in kept}.issubset(recent_ids)
    assert deliv_1_id not in recent_ids
    assert shared_id not in recent_ids

    # 3. Graph reads, exchanges, registry, search and artifacts hold zero trace.
    await _assert_graph_and_artifacts_clean(
        engine, [deliv_1_id, shared_id], [deliv_1_gid, shared_gid], hist_gid, until,
    )


async def test_hide_clone_refuses_non_disposable_database() -> None:
    """Fail closed if called on a database name that is not a disposable eval clone."""
    with pytest.raises(EvidenceError, match="disposable eval clone"):
        await hide_clone_recorded_reminder_deliveries(
            "postgresql+asyncpg://user:pass@localhost:5432/nora_e6_ready_oct2",
            windows=((_AT, _AT + timedelta(hours=1)),),
        )


async def test_hide_window_deliveries_records_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """`hide_window_deliveries` records `window.hidden_recorded_deliveries` with spans and count."""
    from opentelemetry.sdk.trace import TracerProvider

    from evals import window_stimulus
    from nora.subject.eval_evidence import RunEvidence
    from nora.subject.sandbox import eval_live_slot
    from nora.subject.window_hide import HiddenDeliveries

    cut = _AT
    until = _AT + timedelta(hours=17)
    case = Case(
        id="generated.window.hide",
        version=2,
        anchor=Anchor("signal", _ROOM, int(cut.timestamp() * 1000)),
        requires=(),
        stimuli=(Stimulus(id="morning", window=Window(
            until_ms=int(until.timestamp() * 1000), keep_delivery=14)),),
        expect=(),
        counterfactual=None,
        world=World({}, {}, {}, {}),
        seed=None,
        facts={},
        tags=(),
    )
    assert case_window_spans(case, cut) == ((cut, until),)

    seen: list[tuple[str, tuple[tuple[datetime, datetime | None], ...] | None]] = []

    async def fake_hide(url: str, *, windows=None, keep) -> HiddenDeliveries:
        assert keep == {14}
        seen.append((url, tuple(windows) if windows is not None else None))
        return HiddenDeliveries(count=4, message_ids=(10, 11, 12, 13), reminder_count=5)

    monkeypatch.setattr(window_stimulus, "hide_clone_recorded_reminder_deliveries", fake_hide)
    with eval_live_slot() as lock_fd:
        evidence = RunEvidence(
            run_id="generated-hide-test", metadata={},
            lock_fd=lock_fd, private_root=tmp_path / "capture",
        )
        with evidence.capture(TracerProvider()):
            count = await hide_window_deliveries("postgresql+asyncpg://x/trial", case, cut)
            events = [
                e for e in evidence.since((0, 0))
                if e["kind"] == "window.hidden_recorded_deliveries"
            ]
    assert count == 4
    assert seen == [("postgresql+asyncpg://x/trial", ((cut, until),))]
    assert len(events) == 1
    assert events[0]["count"] == 4
    assert events[0]["reminders"] == 5
    assert events[0]["windows"] == [{
        "since_ms": int(cut.timestamp() * 1000),
        "until_ms": int(until.timestamp() * 1000),
    }]

async def test_only_the_named_recorded_delivery_survives_hiding(engine: AsyncEngine) -> None:
    reg = _registration(clock=lambda: _AT)
    records = SqlRecordStore(engine, registration=reg, self_ids=lambda _p: _SELF)
    rows = await _seed_hide_scenario(engine, records, _Writer(engine, reg), _AT)
    kept = rows["shared"][0]
    with pytest.raises(EvidenceError, match="requested delivery"):
        await hide_recorded_reminder_deliveries(
            engine, windows=((_AT, _AT + timedelta(hours=5)),), keep=frozenset({rows["ask"][0]}))
    hidden = await hide_recorded_reminder_deliveries(
        engine, windows=((_AT, _AT + timedelta(hours=5)),), keep=frozenset({kept}))
    assert hidden.message_ids == (rows["deliv_1"][0],)
    assert kept in {r.id for r in await records.recent(conversation_id=_ROOM, limit=50)}
