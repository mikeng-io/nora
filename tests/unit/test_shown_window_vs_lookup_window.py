"""`#n` numbers the rows the prompt showed, not the deeper quote read.

Verbatim attribution is outside this pairing because it reads recorded history.
"""

from __future__ import annotations

from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.domain.models import DeliveryStatus, TranscriptRow
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.testing import FakeRecordStore
from tests.builders import HONG_KONG
from tests.fakes import SinkSender

GROUP = "fixture-room"
NOW = 1_788_000_000_000


def _row(i: int) -> TranscriptRow:
    return TranscriptRow(
        id=1000 + i, sender_id="+85200000001", sender_name="miles", ts=NOW - (10 - i) * 1000,
        body=f"line {i}" if i != 3 else "收隊 now", is_nora=False,
        delivery_status=DeliveryStatus.SENT, raw_json=None,
        person_name="Miles Novak", person_id="miles",
    )


READ = tuple(_row(i) for i in range(10))     # what was read: ids 1000..1009
SHOWN = READ[-3:]                            # what the prompt numbered #1..#3: 1007..1009


class _Deliverer(SinkSender):
    held_count, last_outcome = 0, "sent"

    def __init__(self) -> None:
        super().__init__()
        self.quotes: list = []

    async def deliver(self, text, *, source, quote=None, fulfils=True, record_metadata=None):
        self.quotes.append(quote)
        return True


def _tools(deliverer=None) -> dict:
    registry = ToolRegistry(zone=HONG_KONG)
    persons = Persons({}, {})
    specs = registry.specs(
        store=FakeRecordStore(), conversation_id=GROUP, conversation_type="group",
        persons=persons,
        deliverer=deliverer or _Deliverer(), metrics=Metrics(),
        room=Room(platform="signal", conversation_id=GROUP, roster_source=None, persons=persons),
        transcript=SHOWN, lookup_window=READ,
    )
    return {spec.name: spec.call for spec in specs}


async def test_reply_to_n_quotes_the_nth_shown_row_not_the_nth_read_row():
    deliverer = _Deliverer()
    await _tools(deliverer)["message_send"](text="ok", reply_to=2)
    assert deliverer.quotes[0].ts == SHOWN[1].ts          # #2 of the 3 shown
    assert deliverer.quotes[0].ts != READ[1].ts           # not the 2nd read row


async def test_reply_to_beyond_the_shown_rows_is_sent_unthreaded():
    deliverer = _Deliverer()
    await _tools(deliverer)["message_send"](text="ok", reply_to=len(SHOWN) + 1)
    assert deliverer.quotes == [None]
