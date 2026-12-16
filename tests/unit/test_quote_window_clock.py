"""A fire turn's transcript read stops at its own pass clock."""

from nora.domain.models import NormalizedMessage
from nora.domain.quote_window import QuoteWindow
from nora.testing.fakes import FakeRecordStore


class _Metrics:
    def inc(self, *_args, **_kwargs) -> None:
        pass


async def test_a_fire_window_read_stops_at_the_pass_clock() -> None:
    """A replayed fire turn must not see messages after its own clock."""
    record_store = FakeRecordStore()
    for ts, body in ((10, "before"), (20, "at the clock"), (30, "after")):
        await record_store.append(message=NormalizedMessage(
            platform="signal", conversation_id="conv-1", conversation_type="group",
            sender_id="+85212345678", sender_name="Miles", timestamp=ts, body=body, raw={},
        ))
    window = QuoteWindow(audit=record_store, metrics=_Metrics())

    rows = await window.recent_for_window(
        conversation_id="conv-1", context_window=10, platform="signal",
        stage="fire_context", as_of_ms=20,
    )

    assert [row.body for row in rows] == ["before", "at the clock"]
