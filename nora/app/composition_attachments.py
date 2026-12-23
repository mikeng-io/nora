"""The wiring of the files people sent at the public door, where media, memory and a person's own
lines meet."""

from __future__ import annotations

import functools
import importlib
from collections.abc import Callable
from typing import Any

from nora.app.documents_service import primary_room, room_label
from nora.conversation import LineFileReads
from nora.memory import ReleaseGuard


def door_attachments(
    engine: Any, shared: Any, policy: Any, screen: Callable[[str], str | None],
) -> Callable[[Any, LineFileReads], Any]:
    """The files people sent, once given the portal's member access and the reads of a direct
    line's files, which alone say what of a direct room is shown and open it."""
    media = importlib.import_module("nora.media").wire

    def attachments(viewer: Any, line_files: LineFileReads) -> Any:
        return media.attachments(
            engine, blobs=shared.blobs, screen=screen, rooms=viewer,
            ids=shared.managed.access.identity_ids, line_keys=line_files.keys,
            people=ReleaseGuard(source="files.attachments", bindings=shared.managed.bindings,
                                screen=screen).active_people,
            primary_room=functools.partial(primary_room, policy),
            room_label=functools.partial(room_label, policy))

    return attachments
