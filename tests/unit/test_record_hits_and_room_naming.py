"""A record read names rows through the room they came from."""

import asyncio
from types import SimpleNamespace

from nora.agent.toolkit.rooms import _name_rows
from nora.domain.managed import room_scope_id
from nora.domain.models import DeliveryStatus, TranscriptRow


def _row(body="what was said"):
    return TranscriptRow(
        id=7, sender_id="+852", sender_name="A", ts=1_000, body=body, is_nora=False,
        delivery_status=DeliveryStatus.SENT, raw_json=None,
    )


class _Access:
    def __init__(self):
        self.scopes = []

    async def name_transcript(self, rows, *, platform, scope):
        self.scopes.append(scope)
        return rows


def test_rows_are_named_through_the_room_they_were_read_in_not_the_callers_room():
    access = _Access()
    callers_room = SimpleNamespace(access=access, platform="signal", conversation_id="agenda-room")
    asyncio.run(_name_rows(
        None, callers_room, [_row()], platform="signal", conversation_id="read-room",
    ))
    assert access.scopes[0].id == room_scope_id("signal", "read-room")
