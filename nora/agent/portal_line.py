"""Her line in a portal room, which is the delivery itself (docs/design/web/chat.md «One
conversation»): written once, as sent, handed to no transport. The reply's act names its handle, by
which a turn reclaimed after writing settles it: `turn:<work id>:<n>`, or `due:<pass id>:<n>` of the
pass that brings what was asked for at a later time. Its record says whether it answers. A picture
or a clip she sends is held first and named by the line, as a person's file is."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Sequence
from typing import Any

from ..domain.models import DeliveryStatus, NormalizedMessage
from ..domain.ports import OutboundAttachment, SendResult

log = logging.getLogger("nora.agent.portal_line")

#: What a line's handle begins with, by who owns it.
_HANDLES = {"work": "turn", "due": "due"}


class PortalLine:
    def __init__(self, store: Any, adapter: Any, row: NormalizedMessage, attempt: int,
                 fulfils: bool) -> None:
        owner = getattr(adapter, "action_owner", None)
        # A line owned by neither a durable turn nor a due pass has no handle: it is not written.
        # A turn run again numbers its lines after those it wrote before.
        name = _HANDLES.get(owner.kind) if owner is not None else None
        self.handle = (f"{name}:{owner.id.removeprefix('w-')}:{adapter.first_line + attempt}"
                       if owner is not None and name is not None else None)
        self.row_id = -1
        self._store, self._row, self._fulfils = store, row, fulfils

    @classmethod
    async def of(cls, store: Any, adapter: Any, row: NormalizedMessage, attempt: int,
                 fulfils: bool, files: Sequence[OutboundAttachment], said: str) -> PortalLine:
        """The line with its files held. One whose files could not be held has no handle, and so
        is not written: its failed act would hold the handle of a later line."""
        line = cls(store, adapter, row, attempt, fulfils)
        if files and line.handle is not None:
            try:
                held = await adapter.hold(row.conversation_id, files)
            except Exception as error:  # noqa: BLE001 — the turn says so; never log what was sent
                log.warning("her line's files could not be held (%s)", type(error).__name__)
                line.handle = None
            else:
                # The record also names what was sent; the person is shown her words and the file.
                line._row = dataclasses.replace(
                    row, media_blobs=held, raw={**row.raw, "said": said})
        return line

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
