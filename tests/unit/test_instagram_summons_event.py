"""The bridge's `summons` event, read into a `SummonsCard`.

Parsing fails closed field by field: a card that names no message or no believable time is
refused, and one that names no addressable post is unresolved.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from nora.domain.summons import SummonsCard
from nora.platform.instagram.summons import parse_summons

ROOM = "340282366841710300949128114321096419"
RECEIVED_MS = 1790150400000  # 2026-09-23T08:00:00Z


def _event(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "kind": "summons",
        "message_id": "mid.$gAASG4nvQLWim9MCLrWgw3tChgAAq",
        "room_id": ROOM,
        "sender": {"fbid": "100000000000001", "igid": "10000001", "username": "miles_example"},
        "text": "@noraexample is this true",
        "shortcode": "CmiJBr2LAAB",
        "media_id": "3100000000000000001",
        "received_at_ms": RECEIVED_MS,
        "resolved": True,
    }
    base.update(over)
    return base


# ---- parsing -------------------------------------------------------------------


def test_a_resolved_card_is_read_field_by_field():
    card = parse_summons(_event())
    assert card == SummonsCard(
        message_id="mid.$gAASG4nvQLWim9MCLrWgw3tChgAAq", room_id=ROOM,
        sender_igid="10000001", sender_username="miles_example",
        text="@noraexample is this true", shortcode="CmiJBr2LAAB",
        media_id="3100000000000000001",
        received_at=datetime(2026, 9, 23, 8, 0, tzinfo=UTC), resolved=True,
    )


def test_an_unresolved_card_is_kept_and_says_so():
    card = parse_summons(_event(resolved=False, shortcode="", media_id=""))
    assert card is not None
    assert (card.resolved, card.shortcode, card.media_id) == (False, "", "")


def test_an_unresolved_card_never_carries_a_post_even_if_the_wire_named_one():
    card = parse_summons(_event(resolved=False))
    assert card is not None and not card.resolved
    assert (card.shortcode, card.media_id) == ("", "")


@pytest.mark.parametrize("over", [
    {"shortcode": ""},
    {"shortcode": "../accounts"},
    {"media_id": ""},
    {"media_id": "12ab"},
    {"shortcode": None},
])
def test_a_resolved_card_naming_no_addressable_post_is_unresolved(over):
    card = parse_summons(_event(**over))
    assert card is not None and card.resolved is False
    assert (card.shortcode, card.media_id) == ("", "")


@pytest.mark.parametrize("over", [
    {"message_id": None},
    {"message_id": ""},
    {"message_id": "mid $has space"},
    {"message_id": 12345},
    {"message_id": "x" * 300},
    {"resolved": None},
    {"resolved": "true"},
    {"resolved": 1},
    {"received_at_ms": None},
    {"received_at_ms": "1790150400000"},
    {"received_at_ms": True},
    {"received_at_ms": 1790150400},  # seconds, not ms: not a time we stamped
    {"received_at_ms": 0},
    {"received_at_ms": 10**30},
    {"kind": "message"},
])
def test_a_card_with_a_garbage_field_is_refused(over):
    assert parse_summons(_event(**over)) is None


@pytest.mark.parametrize("event", [None, "summons", [], 7])
def test_a_card_that_is_not_an_object_is_refused(event):
    assert parse_summons(event) is None


def test_a_sender_that_is_not_an_id_matches_nobody():
    card = parse_summons(_event(sender={"igid": "12_34", "username": "../x"}))
    assert card is not None and card.sender_igid == "" and card.sender_username == ""
    card = parse_summons(_event(sender="not an object"))
    assert card is not None and card.sender_igid == ""
