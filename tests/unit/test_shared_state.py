"""What Nora did lately in a unit: an unread source is never taken for an empty one."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from nora.agent.shared_state import read_shared
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME

T0_MS = 1_780_000_000_000
T0 = datetime.fromtimestamp(T0_MS / 1000, UTC)
ROOM_A = ("signal", "room-a")
ROOM_B = ("signal", "room-b")
ROOMS = (ROOM_A, ROOM_B)


def _send(message_id: int, at_ms: int, text: str = "already said it"):
    """Use the transcript history shape for delivery evidence."""
    from nora.domain.models import TranscriptRow
    from nora.domain.transcript_history import RecordHit
    return RecordHit(
        platform="signal", conversation_id="room-a",
        row=TranscriptRow(
            id=message_id, sender_id="nora", sender_name="Nora", ts=at_ms,
            body=text, is_nora=True, delivery_status="sent", raw_json=None,
        ),
    )


class _Sends:
    def __init__(self, hits=()):
        self._hits = list(hits)

    async def own_sends(self, rooms, *, start_ms, end_ms, limit, **kw):
        room_set = set(rooms)
        return tuple(
            h for h in self._hits
            if (h.platform, h.conversation_id) in room_set
            and start_ms <= h.row.ts < end_ms
        )[:limit]


class _Broken:
    def __getattr__(self, name):
        async def _boom(*a, **k):
            raise RuntimeError("store is down")
        return _boom


async def test_a_source_that_raises_is_unavailable_never_nothing_found():
    """An unread premise must not degrade to «the unit is empty»: the
    source's own status names which read failed."""
    view = await read_shared(
        unit="u1", rooms=ROOMS, ai_peer="nora", now_ms=T0_MS,
        transcript_history=_Broken(),
    )
    assert view.status == "unavailable"
    assert ("sends", "unavailable") in view.sources


async def test_a_unit_read_sees_every_room():
    """The session reads the unit itself: nothing is withheld."""
    room_b_send = _send(11, T0_MS - 60_000)
    room_b_send = SimpleNamespace(
        platform="signal", conversation_id="room-b", row=room_b_send.row,
    )
    view = await read_shared(
        unit="u1", rooms=ROOMS, ai_peer="nora", now_ms=T0_MS,
        transcript_history=_Sends([_send(10, T0_MS - 30_000), room_b_send]),
    )
    assert {e.scope for e in view.entries} == {"signal:room-a", "signal:room-b"}


async def test_an_unresolved_remind_persists_until_a_newer_ok_discharges_it():
    """The Record is the carrier: an `unresolved` remind result persists
    until a NEWER `ok` for the same (subject, action) discharges it —
    across processes, because the trace store is the authority."""
    from nora.domain.tag_trace import TagTrace
    from nora.testing.tag_traces import FakeTagTraceStore

    store = FakeTagTraceStore()
    messages = (
        {"role": "assistant", "content": [
            {"toolUse": {"toolUseId": "r1", "name": "remind", "input": {
                "intent": "ask", "text": "ask when it is",
                "subject": "note:not-there", "action": "ask-time",
                "subject_rows": ["101"], "at": "2026-01-01T20:00:00Z"}}}]},
        {"role": "user", "content": [
            {"toolResult": {"toolUseId": "r1", "status": "success",
                            "content": [{"json": {
                                "status": "unresolved",
                                "reason": "subject_unresolved"}}]}}]},
    )
    await store.save(TagTrace(
        tag_id="t1", conversation_id="room-a", messages=messages,
        transcript=(), outcome=TOOL_DELIVERY_OUTCOME, created_at=T0_MS - 1000,
        unit="u1", occasion="cognition",
    ))
    view = await read_shared(
        unit="u1", rooms=ROOMS, ai_peer="nora", now_ms=T0_MS, traces=store,
    )
    assert len(view.unresolved) == 1 and "note:not-there" in view.unresolved[0]

    resolved_messages = (
        {"role": "assistant", "content": [
            {"toolUse": {"toolUseId": "r2", "name": "remind", "input": {
                "intent": "ask", "text": "ask when it is",
                "subject": "note:not-there", "action": "ask-time",
                "subject_rows": ["101"], "at": "2026-01-01T20:00:00Z"}}}]},
        {"role": "user", "content": [
            {"toolResult": {"toolUseId": "r2", "status": "success",
                            "content": [{"json": {"status": "ok",
                                                  "reminder_id": "x"}}]}}]},
    )
    await store.save(TagTrace(
        tag_id="t2", conversation_id="room-a", messages=resolved_messages,
        transcript=(), outcome=TOOL_DELIVERY_OUTCOME, created_at=T0_MS - 500,
        unit="u1", occasion="cognition",
    ))
    view2 = await read_shared(
        unit="u1", rooms=ROOMS, ai_peer="nora", now_ms=T0_MS, traces=store,
    )
    assert view2.unresolved == ()


async def test_a_filtered_fact_walk_finds_unresolved_past_irrelevant_turns():
    """R2-5: forty irrelevant newer traces cannot crowd an unresolved act out
    of the fact read — the server-side tool-name filter means the scan counts
    relevant turns, not chatter."""
    from nora.domain.tag_trace import TagTrace
    from nora.testing.tag_traces import FakeTagTraceStore

    store = FakeTagTraceStore()
    await store.save(TagTrace(
        tag_id="t-old", conversation_id="room-a", messages=(
            {"role": "assistant", "content": [
                {"toolUse": {"toolUseId": "r1", "name": "remind", "input": {
                    "intent": "ask", "text": "ask when",
                    "subject": "note:gone", "action": "ask-time",
                    "subject_rows": ["1"], "at": "2026-01-01T20:00:00Z"}}}]},
            {"role": "user", "content": [
                {"toolResult": {"toolUseId": "r1", "status": "success",
                                "content": [{"json": {
                                    "status": "unresolved",
                                    "reason": "subject_unresolved"}}]}}]},
        ), transcript=(), outcome=TOOL_DELIVERY_OUTCOME, created_at=T0_MS - 5000,
        unit="u1", occasion="cognition"))
    for i in range(40):
        await store.save(TagTrace(
            tag_id=f"t-chatter-{i}", conversation_id="room-a", messages=(
                {"role": "user", "content": [{"text": f"noise {i}"}]},),
            transcript=(), outcome=TOOL_DELIVERY_OUTCOME,
            created_at=T0_MS - 4000 + i, unit="u1", occasion="tag"))

    view = await read_shared(
        unit="u1", rooms=ROOMS, ai_peer="nora", now_ms=T0_MS, traces=store)
    assert view.unresolved and "note:gone" in view.unresolved[0]
    assert ("turns", "ok") in view.sources


async def test_closed_history_does_not_poison_the_fact_read():
    """R2-5: a long tail of `ok` results is CLOSED history — it cannot force
    `partial` or hide an older still-open fact."""
    from nora.domain.tag_trace import TagTrace
    from nora.testing.tag_traces import FakeTagTraceStore

    store = FakeTagTraceStore()
    await store.save(TagTrace(
        tag_id="t-open", conversation_id="room-a", messages=(
            {"role": "assistant", "content": [
                {"toolUse": {"toolUseId": "r1", "name": "remind", "input": {
                    "intent": "ask", "text": "ask when",
                    "subject": "note:gone", "action": "ask-time",
                    "subject_rows": ["1"], "at": "2026-01-01T20:00:00Z"}}}]},
            {"role": "user", "content": [
                {"toolResult": {"toolUseId": "r1", "status": "success",
                                "content": [{"json": {
                                    "status": "unresolved",
                                    "reason": "subject_unresolved"}}]}}]},
        ), transcript=(), outcome=TOOL_DELIVERY_OUTCOME, created_at=T0_MS - 9_000_000,
        unit="u1", occasion="cognition"))
    for i in range(205):
        await store.save(TagTrace(
            tag_id=f"t-c-{i}", conversation_id="room-a", messages=(
                {"role": "assistant", "content": [
                    {"toolUse": {"toolUseId": f"c{i}", "name": "decision_conclude",
                                 "input": {"subject": "d", "decision": f"c{i}"}}}]},
                {"role": "user", "content": [
                    {"toolResult": {"toolUseId": f"c{i}", "status": "success",
                                    "content": [{"json": {"status": "ok"}}]}}]},
            ), transcript=(), outcome=TOOL_DELIVERY_OUTCOME,
            created_at=T0_MS - 10_000 + i, unit="u1", occasion="cognition"))

    view = await read_shared(
        unit="u1", rooms=ROOMS, ai_peer="nora", now_ms=T0_MS, traces=store)
    assert view.status == "ok"
    assert view.unresolved and "note:gone" in view.unresolved[0]
    assert ("turns", "ok") in view.sources


async def test_the_reader_keeps_an_unresolved_only_view():
    from nora.domain.tag_trace import TagTrace
    from nora.testing.tag_traces import FakeTagTraceStore

    traces = FakeTagTraceStore()
    await traces.save(TagTrace(
        tag_id="generated-open", conversation_id="room-a", unit="u1",
        transcript=(), outcome="silent", created_at=T0_MS - 3_600_000,
        messages=(
            {"role": "assistant", "content": [{"toolUse": {
                "toolUseId": "generated-call", "name": "remind", "input": {
                    "subject": "note:missing", "action": "ask", "text": "generated",
                },
            }}]},
            {"role": "user", "content": [{"toolResult": {
                "toolUseId": "generated-call", "content": [{"json": {"status": "unresolved"}}],
            }}]},
        ),
    ))
    view = await read_shared(unit="u1", rooms=ROOMS, ai_peer="nora", now_ms=T0_MS,
                             traces=traces)
    assert view.status == "ok"
    (unresolved,) = view.unresolved
    assert "note:missing" in unresolved
    assert "turn(t1)" in unresolved and "action=ask" in unresolved
    assert datetime.fromtimestamp((T0_MS - 3_600_000) / 1000, UTC).isoformat() in unresolved


async def test_a_delivered_message_without_text_is_still_a_delivery_fact():
    view = await read_shared(unit="u1", rooms=ROOMS, ai_peer="nora", now_ms=T0_MS,
                             transcript_history=_Sends([_send(9, T0_MS - 1000, "")]))
    assert view.status == "ok"
    (entry,) = view.entries
    assert (entry.kind, entry.id, entry.subject) == ("send", "9", "message without text")
