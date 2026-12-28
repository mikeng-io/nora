"""A transcript as it stood, as the `Knowledge` to seed.

The subject's clock is frozen at the instant, so every row keeps its real `ts`.
"""

from __future__ import annotations

from nora.domain.models import DeliveryStatus, TranscriptRow
from nora.subject.sandbox import as_knowledge

BEFORE_MS = 1_752_000_000_000
MINUTE = 60_000


def _row(
    row_id: int,
    body: str | None,
    *,
    ts: int,
    sender_name: str | None = "Miles",
    person_id: str | None = "miles_novak",
    is_nora: bool = False,
) -> TranscriptRow:
    return TranscriptRow(
        id=row_id,
        # A REAL sender id, so the tests below can assert it does not travel.
        sender_id="+88387175396",
        sender_name=sender_name,
        ts=ts,
        body=body,
        is_nora=is_nora,
        delivery_status=DeliveryStatus.SENT,
        raw_json=None,
        person_id=person_id,
    )


# --- the clock ---------------------------------------------------------------


def test_the_window_keeps_its_real_timestamps() -> None:
    """Ten minutes before the instant IS ten minutes before the subject's
    clock, because the clock is frozen at the instant. Nothing is shifted:
    a shift would only be right against a clock the subject is not reading.
    """
    rows = (
        _row(1, "are we still on", ts=BEFORE_MS - 10 * MINUTE),
        _row(2, "think so", ts=BEFORE_MS - 4 * MINUTE),
    )

    knowledge = as_knowledge(rows)

    assert [m.at_ms for m in knowledge.transcript] == [
        BEFORE_MS - 10 * MINUTE, BEFORE_MS - 4 * MINUTE,
    ]


def test_a_row_said_at_the_instant_stays_at_the_instant() -> None:
    """The newest line had JUST been said — which is what the room looked
    like at the moment being reconstructed. An arriving line stamped the same
    millisecond still sorts above it, because `recent` breaks a `ts` tie on
    `id`."""
    rows = (_row(1, "right now", ts=BEFORE_MS),)

    assert as_knowledge(rows).transcript[0].at_ms == BEFORE_MS


# --- what travels, and what does not -----------------------------------------


def test_a_sender_the_identity_does_not_know_stays_unknown() -> None:
    """`person=None` and `person=""` are different facts and must not collapse.

    `""` is `Message`'s "use the default for this name", which resolves to
    `miles_novak`; a real row with a null `person_id` means the identity knows
    nobody by that sender, and seeding it as the default would put a stranger's
    words in a member's mouth.
    """
    rows = (
        _row(1, "who is this", ts=BEFORE_MS, sender_name="Jordan", person_id=None),
    )

    assert as_knowledge(rows).transcript[0].person is None


def test_a_nameless_sender_keeps_having_no_name() -> None:
    """`messages.sender_name` is nullable — a sealed-sender Signal row carries
    no display name — and inventing "Unknown" would be a name the room never
    saw."""
    rows = (
        _row(1, "...", ts=BEFORE_MS, sender_name=None, person_id=None),
    )

    assert as_knowledge(rows).transcript[0].name is None


def test_her_own_speech_stays_hers() -> None:
    """`is_nora` is a FLAG, not a name (`nora.agent.prefill._speaker`). A
    reconstruction that lost it would show a room talking to nobody."""
    rows = (
        _row(1, "want me to book it?", ts=BEFORE_MS, is_nora=True),
    )

    assert as_knowledge(rows).transcript[0].is_nora is True


def test_each_message_is_labelled_with_the_row_it_came_from() -> None:
    """`Written.rows` then maps the historical row id onto the sandbox's own,
    which is what lets a case cite "the message that started it" by the id it
    really has."""
    rows = (_row(4321, "hi", ts=BEFORE_MS),)

    assert as_knowledge(rows).transcript[0].label == 4321


def test_a_bodiless_row_survives_as_an_empty_body() -> None:
    """`messages.body` is nullable and `NormalizedMessage.body` is not."""
    rows = (_row(1, None, ts=BEFORE_MS),)

    assert as_knowledge(rows).transcript[0].body == ""


def test_an_empty_room_translates_to_an_empty_knowledge() -> None:
    assert as_knowledge(()).transcript == ()
