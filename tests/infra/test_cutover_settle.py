"""The catch-up settles one generated result with the release's own code, once, and checks it."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves the imported scenario fixture.
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from nora.domain.reminders import PROACTIVE_KIND, Reminder, ReminderState
from nora.domain.ticks import due_tick_of_at
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    CLAIM_SUPPORT,
    FORGET_REQUEST,
    GRAPH_EXCHANGE,
    GRAPH_STIMULUS,
    INTENTION,
    REGISTRY,
)
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.reminders import SqlReminderStore
from nora.infra.sql.schema import MESSAGES, PROFILE_DISPUTE
from nora.memory.adapters import cutover_settle
from nora.memory.adapters.claim_support import SqlClaimSupport
from nora.memory.adapters.cutover_check import check_settled
from nora.memory.adapters.cutover_settle import SettleInputs, plan_settle, settle
from nora.memory.adapters.graph_clock import SqlDueSchedules
from nora.memory.adapters.legacy_agenda import insert_agenda_intention
from nora.memory.domain.cutover_rules import GraphImportError
from nora.memory.domain.cutover_settle import SettleQuestion, SettleRulings
from nora.memory.wire import claim_support, delivery_arbitration
from nora.policy import Conversation, Policy
from tests.infra.test_item_registration import _FixedRevisions
from tests.infra.test_retrieval_scope import (
    AT,
    OTHER,
    PERSON,
    ROOM,
    UNIT,
    scenario,  # noqa: F401
    write_edge,
)

pytestmark = pytest.mark.fresh_database

STOP = AT + timedelta(days=2)
HOUR = timedelta(hours=1)
LATER, LATE, IDEA = UUID(int=1), UUID(int=2), UUID(int=3)
FORGET, NOT_THEIRS, DISPUTE, BEFORE, AT_SNAPSHOT = (
    str(UUID(int=n)) for n in (11, 12, 13, 14, 15)
)
SNAPSHOT = datetime.now(UTC) - timedelta(minutes=5)
RULINGS = SettleRulings(
    due={str(LATE): "send"},
    disputes={FORGET: ("mine",), NOT_THEIRS: ("mine",), DISPUTE: ("fact",)},
)


ALIAS = "generated-room-alias"
#: The candidate policy: the room takes reminders, and production's row may name it by an alias.
ROOMS = Policy(
    (room := Conversation(
        "signal", frozenset({ROOM, ALIAS}), frozenset({PERSON}), primary_id=ROOM, unit=UNIT,
        proactive=True,
    ),),
    _by_id={("signal", key): room for key in (ROOM, ALIAS)},
)


def _inputs(scenario) -> SettleInputs:
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons), _FixedRevisions(),
    )
    return SettleInputs(
        stop=STOP, snapshot_at=SNAPSHOT, backfill_began={UNIT: AT - HOUR},
        rooms=ROOMS,
        person=lambda person: person, registration=registration,
        self_ids=lambda _platform: frozenset({"generated-nora"}), opted_out=frozenset(),
    )


def _reminder(number: UUID, due, *, room=ROOM, **extra) -> Reminder:
    return Reminder(
        id=number, requester_person_id=PERSON, platform="signal", conversation_id=room,
        conversation_type="group", text="Generated reminder", created_at=AT, due_at=due,
        state=ReminderState.PENDING, fired_at=None, outcome=None, **extra,
    )


async def _dispute(
    engine, dispute_id: str, kind: str, by: str, *, written=AT + HOUR, recorded=None,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PROFILE_DISPUTE).values(
            id=dispute_id, profile_key=f"profile:{by}", disputed_by=by, kind=kind,
            claim="Generated words", message_id=1, unit=UNIT,
            written_at=int(written.timestamp() * 1000),
            **({} if recorded is None else {"recorded_at": recorded}),
        ))


@pytest.fixture
async def result(scenario):
    """An import's result: a stale tally, open reminders, pre-graph disputes and a timed head."""
    engine = scenario.engine
    await scenario.item("said", body="Generated words later hidden")
    await scenario.item("kept", body="Generated words that stay", at=AT + timedelta(days=1))
    await scenario.claim("trait", part="trait")
    for evidence in ("said", "kept"):
        await write_edge(scenario, "trait", evidence, "cites")
    assert await claim_support(engine).rebuild(unit=UNIT, claim_id="trait", at=AT) == 2
    # Derived evidence the hide revokes: the forget's own recount would reach this claim.
    await scenario.exchange("talk", body="Generated exchange later hidden")
    await scenario.claim("talked", part="trait")
    for evidence in ("talk", "kept"):
        await write_edge(scenario, "talked", evidence, "cites")
    assert await claim_support(engine).rebuild(unit=UNIT, claim_id="talked", at=AT) == 2
    async with engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(
            MESSAGES.c.graph_id.in_(("said", "talk-message")),
        ).values(
            hidden_at=int((AT + HOUR).timestamp() * 1000),
        ))
        # The hide's refold retired the exchange that held the message, as `SqlExchanges` does.
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id == "talk",
        ).values(state="tombstoned", text="", members=[]))
        await conn.execute(sa.update(REGISTRY).where(REGISTRY.c.id == "talk").values(
            state="tombstoned", content_hash="talk", tombstoned_at=AT + HOUR,
        ))
    await scenario.claim("mine", identities=[PERSON])
    await scenario.claim("fact", identities=[PERSON])
    store = SqlReminderStore(engine)
    await store.create(_reminder(LATER, STOP + HOUR, room=ALIAS))
    await store.create(_reminder(LATE, STOP - HOUR))
    await store.create(_reminder(IDEA, STOP + HOUR, kind=PROACTIVE_KIND, payload={}))
    # Begun before the snapshot and recorded after it: the dump's boundary lists it.
    await _dispute(engine, FORGET, "forget", PERSON, written=SNAPSHOT - HOUR)
    await _dispute(engine, BEFORE, "forget", PERSON, written=SNAPSHOT - HOUR,
                   recorded=SNAPSHOT - HOUR)
    await _dispute(engine, AT_SNAPSHOT, "forget", PERSON, written=SNAPSHOT, recorded=SNAPSHOT)
    await _dispute(engine, NOT_THEIRS, "forget", OTHER)
    await _dispute(engine, DISPUTE, "dispute", OTHER)
    async with engine.begin() as conn:
        await insert_agenda_intention(conn, "intention:imported", {
            "unit": UNIT, "origin_room": ROOM, "lineage": {}, "identities": [PERSON],
            "owner": "nora", "owed_to": PERSON, "asserted_at": AT,
            "done_when_form": "act_event", "done_when": {"own_delivery": True},
            "delivery_mode": "choose_moment",
            "trigger": {"kind": "time", "at": (STOP - 2 * HOUR).isoformat(), "zone": "UTC"},
        }, text="Generated model words", writer="Admission")
    await SqlDueSchedules(engine).publish_due(due_tick_of_at(STOP))
    return scenario


async def _rows(engine, table, *columns):
    async with engine.connect() as conn:
        return {row[0]: tuple(row[1:]) for row in await conn.execute(sa.select(*columns))}


async def test_the_release_settles_what_production_changed_and_the_check_passes(
    result, monkeypatch,
) -> None:
    engine, inputs = result.engine, _inputs(result)
    counted: list[str] = []
    rebuild = SqlClaimSupport.rebuild

    async def spy(self, *, unit, claim_id, at, conn=None):
        counted.append(claim_id)
        return await rebuild(self, unit=unit, claim_id=claim_id, at=at, conn=conn)

    monkeypatch.setattr(SqlClaimSupport, "rebuild", spy)
    plan = await plan_settle(engine, inputs)
    assert plan.questions == tuple(sorted((
        SettleQuestion("due", str(LATE)), *(SettleQuestion("dispute", d) for d in (
            FORGET, NOT_THEIRS, DISPUTE,
        )),
    )))

    report = await settle(engine, inputs, RULINGS)

    assert sorted(counted) == sorted(set(counted)), "each claim is counted once"
    assert {"trait", "talked"} <= set(counted)
    assert (report.support_changed, report.proactive, report.owed) == (2, 1, 2)
    assert (report.disputes, report.forgets, report.forgets_refused) == (1, 1, 1)
    assert report.silenced == 1
    assert report.gap[UNIT]["messages"] == 1, "the hidden message wakes nobody"
    support = await _rows(engine, CLAIM_SUPPORT, CLAIM_SUPPORT.c.claim_id,
                          CLAIM_SUPPORT.c.support_count)
    assert support["trait"] == support["talked"] == (1,)
    claims = await _rows(engine, CLAIM, CLAIM.c.id, CLAIM.c.state)
    assert (claims["mine"], claims["fact"]) == (("hidden",), ("awaiting_weighing",))
    forgets = await _rows(engine, FORGET_REQUEST, FORGET_REQUEST.c.author)
    assert list(forgets.values()) == [()]
    i = INTENTION.c
    heads = await _rows(engine, INTENTION, i.id, i.state, i.delivery_mode, i.writer, i.replaces)
    assert heads["intention:imported"][0] == "superseded"
    [silent] = [row for row in heads.values() if row[3] == "intention:imported"]
    assert silent[:2] == ("open", "when_it_comes_up")
    assert sorted(row[2] for row in heads.values() if row[2] == "cutover_settle") == [
        "cutover_settle", "cutover_settle", "cutover_settle",
    ]

    check = await check_settled(engine, inputs, owed=report.owed)
    assert check.failures == (), check.counts

    async with engine.connect() as conn:
        owed = (await conn.execute(sa.select(i.id, i.origin_room).where(
            i.writer == "cutover_settle", i.replaces.is_(None),
        ))).tuples().all()
    recheck = delivery_arbitration(engine, ROOMS)
    for intention_id, room in owed:
        assert room == f"signal:{ROOM}"
        decision = await recheck.recheck(intention_id, room, STOP)
        assert decision.status == "deliver", decision

    with pytest.raises(GraphImportError) as again:
        await settle(engine, inputs, RULINGS)
    assert again.value.code == "already_settled"


async def test_an_unruled_case_refuses_before_anything_is_written(result) -> None:
    engine, inputs = result.engine, _inputs(result)
    with pytest.raises(GraphImportError) as refused:
        await settle(engine, inputs, SettleRulings(due={str(LATE): "send"}))
    assert refused.value.code == "unruled"
    claims = await _rows(result.engine, CLAIM, CLAIM.c.id, CLAIM.c.state)
    assert claims["mine"] == ("live",)
    assert (await settle(engine, inputs, RULINGS)).owed == 2


async def test_the_check_catches_a_second_speaker_and_an_unmarked_arrival(result) -> None:
    engine, inputs = result.engine, _inputs(result)
    report = await settle(engine, inputs, RULINGS)
    async with engine.begin() as conn:
        await insert_agenda_intention(conn, f"intention:{uuid4().hex}", {
            "unit": UNIT, "origin_room": ROOM, "lineage": {}, "identities": [PERSON],
            "owner": "nora", "owed_to": PERSON, "asserted_at": AT,
            "done_when_form": "act_event", "done_when": {"own_delivery": True},
            "delivery_mode": "choose_moment",
            "trigger": {"kind": "time", "at": (STOP - 3 * HOUR).isoformat(), "zone": "UTC"},
        }, text="Generated planted words", writer="Admission")
        await conn.execute(sa.delete(GRAPH_STIMULUS).where(GRAPH_STIMULUS.c.graph_id == "kept"))
    await SqlDueSchedules(engine).publish_due(due_tick_of_at(STOP))
    check = await check_settled(engine, inputs, owed=report.owed + 1)
    assert check.failures == (
        "claimable_before_stop", "gap_unmarked", "other_speakers", "owed_mismatch",
    ), check.counts


async def test_a_failure_after_the_mark_leaves_the_database_refused(result, monkeypatch) -> None:
    engine, inputs = result.engine, _inputs(result)

    async def broken(conn) -> None:
        raise RuntimeError("generated failure")

    monkeypatch.setattr(cutover_settle, "rebuild_claim_revocations", broken)
    with pytest.raises(RuntimeError):
        await settle(engine, inputs, RULINGS)
    monkeypatch.undo()
    with pytest.raises(GraphImportError) as again:
        await settle(engine, inputs, RULINGS)
    assert again.value.code == "already_settled"


async def test_a_ruling_on_a_claim_the_unit_lacks_refuses_before_the_mark(result) -> None:
    engine, inputs = result.engine, _inputs(result)
    wrong = SettleRulings(due=RULINGS.due, disputes={**RULINGS.disputes, DISPUTE: ("missing",)})
    with pytest.raises(GraphImportError) as refused:
        await settle(engine, inputs, wrong)
    assert refused.value.code == "invalid_ruling"
    assert (await settle(engine, inputs, RULINGS)).owed == 2


async def test_the_search_rebuild_holds_one_lock_however_many_rows_there_are(
    result, monkeypatch,
) -> None:
    engine, inputs = result.engine, _inputs(result)
    for n in range(40):
        await result.claim(f"many-{n}")
    rebuild = cutover_settle.rebuild_graph_search
    locks: list[int] = []

    async def spy(conn, unit) -> None:
        await rebuild(conn, unit)
        locks.append(await conn.scalar(sa.text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()",
        )))

    monkeypatch.setattr(cutover_settle, "rebuild_graph_search", spy)
    await settle(engine, inputs, RULINGS)
    assert locks and max(locks) < 10
