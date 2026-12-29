"""The wiring of the files people sent at the public door, where media, memory and a person's own
lines meet."""

from __future__ import annotations

import functools
import importlib
from collections.abc import Callable
from typing import Any

from nora.agent.lineage import records_closed_to
from nora.app.documents_service import primary_room
from nora.conversation import LineFileReads
from nora.memory import ReleaseGuard


def room_rules(
    shared: Any, policy: Any, screen: Callable[[str], str | None], viewer: Any,
    line_files: LineFileReads, *, source: str, room_names: Callable[[str, str], str],
) -> dict[str, Any]:
    """Who may see what was sent in a room, as `room_authority` of the media area takes it:
    `line_files` alone says what of a direct room is shown."""
    return {
        "rooms": viewer, "ids": shared.managed.access.identity_ids, "line_keys": line_files.keys,
        "closed": functools.partial(records_closed_to, shared.managed.access),
        "people": ReleaseGuard(
            source=source, bindings=shared.managed.bindings, screen=screen).active_people,
        "primary_room": functools.partial(primary_room, policy),
        "room_label": room_names,
    }


def door_attachments(
    engine: Any, shared: Any, policy: Any, screen: Callable[[str], str | None],
    room_names: Callable[[str, str], str],
) -> Callable[[Any, LineFileReads], Any]:
    """The files people sent, once given the portal's member access and the reads of a direct
    line's files, which alone say what of a direct room is shown and open it."""
    # Kept dynamic while `nora.media` stays outside strict mypy's package target.
    media = importlib.import_module("nora.media").wire

    def attachments(viewer: Any, line_files: LineFileReads) -> Any:
        return media.attachments(engine, blobs=shared.blobs, screen=screen, **room_rules(
            shared, policy, screen, viewer, line_files, source="files.attachments",
            room_names=room_names))

    return attachments
