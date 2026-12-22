"""Her line in a portal room, which is the delivery itself (docs/design/web/chat.md «One
conversation»): written once, as sent, under `turn:<work id>:<n>` of the durable turn that answers,
and handed to no transport. The reply's act names it by that handle, so a turn reclaimed after
writing it can settle the act; its record says whether it answers, so a heads-up leaves the turn
owed."""

from __future__ import annotations

import dataclasses
from typing import Any

from ..domain.models import DeliveryStatus, NormalizedMessage
from ..domain.ports import SendResult


class PortalLine:
    def __init__(self, store: Any, adapter: Any, row: NormalizedMessage, attempt: int,
                 fulfils: bool, media: bool) -> None:
        owner = getattr(adapter, "action_owner", None)
        # A line no durable turn owns has no handle, and is never written; nor has one with media,
        # which the portal does not carry: its failed act would hold the handle of a later line.
        # A turn run again numbers its lines after those it wrote before.
        self.handle = (f"turn:{owner.id.removeprefix('w-')}:{adapter.first_line + attempt}"
                       if owner is not None and owner.kind == "work" and not media else None)
        self.row_id = -1
        self._store, self._row, self._fulfils = store, row, fulfils

    async def record(self) -> SendResult:
        """Write the line; one without a handle writes nothing."""
        if self.handle is None:
            return SendResult(ok=False)
        # Its record names its handle as a platform's raw event does, for quotes and for the turn.
        raw = {**self._row.raw, "message_id": self.handle, "fulfils": self._fulfils}
        self.row_id = await self._store.append(
            message=dataclasses.replace(self._row, message_id=self.handle, raw=raw),
            is_nora=True, delivery_status=DeliveryStatus.SENT, owner_required=True)
        return SendResult(ok=True, platform_message_id=self.handle)
