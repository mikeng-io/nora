"""The gallery's wiring at the public door, where media, memory and people meet."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any
from zoneinfo import ZoneInfo

import nora.memory as memory_area
from nora.agent.own_pages import OwnClearances
from nora.app.composition_attachments import room_rules
from nora.app.composition_recognition import face_references, room_picture_names
from nora.conversation import LineFileReads
from nora.memory import MemberPosts


def door_gallery(
    cfg: Any, engine: Any, shared: Any, policy: Any, registration: Any,
    screen: Callable[[str], str | None], thread_graph: Callable[[Any], Any],
    beside: Callable[[str, int], Any], room_names: Callable[[str, str], str],
    clearances: OwnClearances,
) -> Callable[[Any, LineFileReads], Any]:
    """The gallery, once given the portal's member access and the reads of a direct line's files,
    which alone say what of a direct room is shown and open it whole. `beside` opens connections
    next to the requests' pool: a write there asks that pool who the person is while it is open."""
    # Kept dynamic while `nora.media` stays outside strict mypy's package target.
    media, memory = importlib.import_module("nora.media").wire, memory_area.wire
    access = shared.managed.access
    references = face_references(cfg, engine, access)
    writes = None if references is None else beside("nora_public_door_faces", 1)

    def gallery(viewer: Any, line_files: LineFileReads) -> Any:
        return media.gallery(
            engine, blobs=shared.blobs, social_off=access.social_off_ids, screen=screen,
            names_person=memory.names_person, references=references,
            told=None if references is None else memory.told_sightings(
                engine, registration, policy, access, zone=ZoneInfo(cfg.cognition.timezone)),
            rooms=media.room_authority(**room_rules(
                shared, policy, screen, clearances, line_files, source="files.media",
                room_names=room_names)),
            faces=room_picture_names(cfg, engine, access), writes=writes,
            finder=media.face_finder(cfg.media.recognition),
            posts=MemberPosts(
                graph=thread_graph(viewer), viewer_access=viewer, screen=screen,
                bindings=shared.managed.bindings,
                standings=references.standings if references is not None else None))

    return gallery
