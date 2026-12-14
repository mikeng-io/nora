"""Dispatch adapter messages through ingestion and engagement."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from nora.domain.models import NormalizedMessage
from nora.domain.ports import EngagementRequest
from nora.engagement.pipeline import EngagementPipeline
from nora.ingest.pipeline import IngestPipeline

from .runtime import BackgroundTasks


class Dispatcher:
    """Await deterministic ingest inline. Spawn eligible turns because a model call can stall the
    listener."""

    def __init__(
        self,
        *,
        ingest: IngestPipeline,
        engagement: EngagementPipeline,
        background: BackgroundTasks,
        room_command: Callable[[NormalizedMessage], bool] | None = None,
    ) -> None:
        self._ingest = ingest
        self._engagement = engagement
        self._background = background
        # After ingest, explicit commands bypass engagement selection; no predicate means unwired.
        self._room_command = room_command
    async def on_message(self, message: NormalizedMessage) -> None:
        result = await self._ingest.run(message=message)
        if result.message is None or result.decision is None:
            return
        if self._room_command is not None and self._room_command(result.message):
            # The explicit room command never waits on the engage gate —
            # its authority comes from the verified message, not a mention.
            self._background.spawn(self._engagement.run(EngagementRequest(
                message=result.message, decision=result.decision,
                tag_id=uuid.uuid4().hex, occasion="room_command",
            )))
            return
        if not result.decision.engage:
            return
        request = EngagementRequest(
            message=result.message, decision=result.decision, tag_id=uuid.uuid4().hex,
            message_row_id=result.row_id,
        )
        self._background.spawn(self._engagement.run(request))
