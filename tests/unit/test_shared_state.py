"""The shared cognitive state: dedupe, projection, coverage, render.

`docs/design/cognition/graph.md`'s generated
scenarios, at unit grain: the same act in two rooms is ONE act (never a
citation-set match), an unread source is `unavailable` never
`nothing_found`, and a send the row could not record is `unknown`, never
`sent` and never retried silently.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from nora.agent.shared_state import read_shared
from nora.domain.cognition_remind import PendingRemind, RemindContext, check_remind

T0_MS = 1_780_000_000_000
T0 = datetime.fromtimestamp(T0_MS / 1000, UTC)
ROOM_A = ("signal", "room-a")
ROOM_B = ("signal", "room-b")
ROOMS = (ROOM_A, ROOM_B)


def _pending(
    *, platform: str = "signal", conversation_id: str = "room-a",
    subject: tuple[str, str] | None = ("note", "n-1"), action: str = "tell",
    rows: tuple[str, ...] = ("m1",),
) -> PendingRemind:
    return PendingRemind(
        reminder_ref=str(uuid.uuid4()), platform=platform,
        conversation_id=conversation_id, subject_rows=rows,
        subject=subject, action=action,
    )


def _check(**kw):
    args = {
        "subject_rows": ["m1"], "intent": "tell", "platform": "signal",
        "conversation_id": "room-a", "pending": (),
        "context": RemindContext(),
    }
    args.update(kw)
    return check_remind(**args)


def test_same_subject_and_action_in_another_room_is_a_conflict():
    """The incident case: the unit already waits to `tell` note:n-1 in
    room-b; a second room-a act for it is refused and names room-b."""
    refusal = _check(
        subject=("note", "n-1"),
        pending=[_pending(conversation_id="room-b")],
    )
    assert refusal is not None and refusal.reason == "conflict_other_room"
    assert "room-b" in refusal.detail


def test_an_act_pending_everywhere_asked_is_a_duplicate():
    refusal = _check(
        subject=("note", "n-1"),
        pending=[_pending(conversation_id="room-a")],
    )
    assert refusal is not None and refusal.reason == "duplicate_pending"


def test_explicit_multi_destination_is_the_producers_intent():
    """room-b already waits on this act; a bare room-a call is refused, and
    naming room-b in `also_rooms` IS the explicit intent that lets room-a
    join — while asking only for the already-pending destination is a plain
    duplicate."""
    refusal = _check(
        subject=("note", "n-1"),
        pending=[_pending(conversation_id="room-b")],
        extra_destinations=[("signal", "room-b")],
    )
    assert refusal is None
    refusal = _check(
        subject=("note", "n-1"), conversation_id="room-b",
        pending=[_pending(conversation_id="room-b")],
    )
    assert refusal is not None and refusal.reason == "duplicate_pending"


def test_a_different_action_on_the_same_subject_is_another_act():
    refusal = _check(
        subject=("note", "n-1"), intent="ask",
        pending=[_pending(conversation_id="room-b", action="tell")],
    )
    assert refusal is None


def test_citation_inequality_is_never_uniqueness_and_never_identity():
    """Different citation rows, same subject+action: still a conflict. Same
    citation rows, different subject: still another act."""
    refusal = _check(
        subject=("note", "n-1"), subject_rows=["m9", "m8"],
        pending=[_pending(conversation_id="room-b", rows=("m1", "m2"))],
    )
    assert refusal is not None and refusal.reason == "conflict_other_room"
    refusal = _check(
        subject=("decision", "d-7"), subject_rows=["m1"],
        pending=[_pending(subject=("note", "n-1"), rows=("m1",))],
    )
    assert refusal is None


def test_an_unresolved_new_row_falls_back_to_the_legacy_room_rule():
    refusal = _check(
        pending=[_pending(subject=None, rows=("m1",))],
    )
    assert refusal is not None and refusal.reason == "duplicate_pending"




def _send(message_id: int, at_ms: int, text: str = "already said it"):
    """The real `RecordHit` shape `own_sends` returns — the delivered fact
    lives under `row`, exactly as `SqlRecordQuery` rows it."""
    from nora.domain.models import TranscriptRow
    from nora.domain.record_query import RecordHit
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
        ledger=_Broken(),
    )
    assert view.status == "unavailable"
    assert ("ledger", "unavailable") in view.sources
