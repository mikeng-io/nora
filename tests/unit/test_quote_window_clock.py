"""A turn's transcript read stops at its own clock, and a replayed trigger is shown once."""

from dataclasses import replace
from datetime import UTC, datetime

from nora.domain.models import NormalizedMessage, Quote
from nora.domain.ports import EngageDecision, EngagementRequest
from nora.domain.quote_window import QuoteWindow
from nora.engagement.context import TranscriptInjection
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.testing.records import FakeRecordStore
from tests.builders import HONG_KONG

# The called turn's instant; the replayed trigger is stamped at it.
_T = 1_790_000_000_000
_SENDER = "+85200000001"


class _Metrics:
    def inc(self, *_args, **_kwargs) -> None:
        pass


def _message(ts: int, body: str, quote: Quote | None = None) -> NormalizedMessage:
    return NormalizedMessage(
        platform="signal", conversation_id="conv-1", conversation_type="group",
        sender_id=_SENDER, sender_name="Member", timestamp=ts, body=body, raw={}, quote=quote,
    )


async def test_a_fire_window_read_stops_at_the_pass_clock() -> None:
    """A replayed fire turn must not see messages after its own clock."""
    record_store = FakeRecordStore()
    for ts, body in ((10, "before"), (20, "at the clock"), (30, "after")):
        await record_store.append(message=_message(ts, body))
    window = QuoteWindow(record_store=record_store, metrics=_Metrics())

    rows = await window.recent_for_window(
        conversation_id="conv-1", context_window=10, platform="signal",
        stage="fire_context", as_of_ms=20,
    )

    assert [row.body for row in rows] == ["before", "at the clock"]


async def test_a_fire_window_quote_depth_still_counts_every_stored_row() -> None:
    """Production's fire cutoff is the wall clock, so its quote depth is unchanged."""
    store = FakeRecordStore()
    for ts in range(6):
        await store.append(message=_message(
            ts, f"row-{ts}", Quote(_SENDER, "", 0) if ts == 5 else None))
    for ts in range(6, 16):
        await store.append(message=_message(ts, f"later-{ts}"))
    window = QuoteWindow(record_store=store, metrics=_Metrics(), quote_margin=1)

    rows = await window.recent_for_window(
        conversation_id="conv-1", context_window=3, platform="signal",
        stage="fire_context", as_of_ms=5,
    )

    assert [row.body for row in rows] == ["row-3", "row-4", "row-5"]


async def _replayed_turn(
    store: FakeRecordStore, *, as_of_ms: int | None,
) -> tuple[NormalizedMessage, int, TranscriptInjection]:
    """Five rows, the trigger's original at T, ten later rows, then the replay's copy."""
    # The trigger quotes the first row: a bounded depth reaches it within the cap, an unbounded
    # one counts the later rows and falls back to the plain window.
    trigger = _message(_T, "trigger", Quote(_SENDER, "", _T - 5_000))
    for i in range(5):
        await store.append(message=_message(_T - 5_000 + i * 1_000, f"before-{i}"))
    await store.append(message=trigger)
    for i in range(10):
        await store.append(message=_message(_T + (i + 1) * 1_000, f"after-{i}"))
    replayed = await store.append(message=trigger)
    as_of = (None if as_of_ms is None
             else (lambda: datetime.fromtimestamp(as_of_ms / 1000, UTC)))
    assembler = TranscriptInjection(
        record_store=store, persons=Persons(by_person={}, index={}), context_window=3,
        metrics=Metrics(), as_of=as_of,
        quote_window=QuoteWindow(record_store=store, metrics=Metrics(), quote_margin=1),
        zone=HONG_KONG,
    )
    return trigger, replayed, assembler


def _request(msg: NormalizedMessage) -> EngagementRequest:
    return EngagementRequest(
        message=msg, decision=EngageDecision(engage=True, reason="trigger_text"), tag_id="tag-1")


async def test_a_called_turn_sees_no_row_after_its_clock_and_still_reaches_its_quote() -> None:
    trigger, _, assembler = await _replayed_turn(FakeRecordStore(), as_of_ms=_T)

    ctx = await assembler.assemble(request=_request(trigger))

    assert max(row.ts for row in ctx.transcript) == _T
    assert ctx.transcript[0].body == "before-0"


async def test_a_replayed_trigger_appears_once_as_the_replayed_row() -> None:
    trigger, replayed, assembler = await _replayed_turn(FakeRecordStore(), as_of_ms=_T)

    ctx = await assembler.assemble(request=_request(trigger))

    assert [row.id for row in ctx.transcript if row.ts == _T] == [replayed]


async def test_without_a_replay_clock_a_row_stamped_past_the_wall_clock_stays_visible() -> None:
    """Production passes no `as_of`: a sender's clock running ahead never hides its message."""
    store = FakeRecordStore()
    ahead = _message(int(datetime.now(UTC).timestamp() * 1000) + 3_600_000, "ahead")
    await store.append(message=ahead)
    assembler = TranscriptInjection(
        record_store=store, persons=Persons(by_person={}, index={}), context_window=3,
        metrics=Metrics(), quote_window=QuoteWindow(record_store=store, metrics=Metrics()),
        zone=HONG_KONG,
    )

    ctx = await assembler.assemble(request=_request(ahead))

    assert [row.body for row in ctx.transcript] == ["ahead"]


async def test_without_a_replay_clock_two_messages_in_one_millisecond_both_stay() -> None:
    """Production keeps two distinct messages a sender posts in the same millisecond."""
    store = FakeRecordStore()
    first = replace(_message(_T, "first"), message_id="m-1")
    second = replace(_message(_T, "second"), message_id="m-2")
    for message in (first, second):
        await store.append(message=message)
    assembler = TranscriptInjection(
        record_store=store, persons=Persons(by_person={}, index={}), context_window=3,
        metrics=Metrics(), quote_window=QuoteWindow(record_store=store, metrics=Metrics()),
        zone=HONG_KONG,
    )

    ctx = await assembler.assemble(request=_request(second))

    assert [row.body for row in ctx.transcript] == ["first", "second"]
