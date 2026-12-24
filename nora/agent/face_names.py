"""Whether a chat may be told a name that Nora has from a face. This is the one place that says it,
for posts and for rooms' pictures alike."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from ..domain.lineage import LiveRoom
from .room import Room

log = logging.getLogger("nora.agent.face_names")

#: How long the asking may take: a name is left out sooner than a reply is held up.
SECONDS = 2.0


def tells_faces(
    access: Any, room_for: Callable[[str, str], Room], *, seconds: float = SECONDS,
) -> Callable[[str, str], Awaitable[bool]]:
    """Yes for a direct chat with somebody registered, and for a room that not just anyone may see
    or speak in while everybody on its member list is registered; no where any of it is unread."""

    async def told(platform: str, conversation_id: str) -> bool:
        try:
            async with asyncio.timeout(seconds):
                if await access.direct_holder(platform, conversation_id) is not None:
                    return True
                chat = (platform, conversation_id)
                if chat not in await access.closed_rooms([chat]):
                    return False
                view = await room_for(platform, conversation_id).scope()
        except Exception as exc:  # noqa: BLE001 - its text may name a person
            log.warning("who is in a chat was not read: %s", type(exc).__name__)
            return False
        return LiveRoom(frozenset(p.person_id for p in view.people), view.unnamed,
                        view.available, view.degraded).everybody_known

    return told
