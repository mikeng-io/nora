"""`nora.testing.records.transcript_rows` — the shared window builder.

Pins that the builder can seed Nora's own speech via `is_nora=True` (not merely
a `sender_name`), because `nora.agent.prefill._speaker` attributes her lines on
that flag."""

from __future__ import annotations

from nora.domain.models import DeliveryStatus
from nora.testing.records import transcript_rows


def test_the_builder_can_seed_nora_s_own_speech() -> None:
    """Falsification: hardcode `is_nora=False` in `transcript_rows`."""
    rows = transcript_rows(
        ["聽日拎抽包，同 Chi Ming 傾咗邊度幾點未？"],
        sender_id="", sender_name="", person_id=None, ts_base=1_000_000,
        is_nora=True,
    )

    assert [r.is_nora for r in rows] == [True]


def test_a_seeded_row_is_somebody_else_s_unless_asked() -> None:
    """The default is `False`, asserted rather than assumed: a caller that
    passes no `is_nora` must keep its rows unattributed, and a flipped default
    would silently re-attribute every window in the tree."""
    rows = transcript_rows(
        ["買咗未"], sender_id="+852111", sender_name="Miles", person_id="miles_novak",
        ts_base=1_000_000,
    )

    assert [r.is_nora for r in rows] == [False]
    assert [r.delivery_status for r in rows] == [DeliveryStatus.SENT]
