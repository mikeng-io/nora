"""The gallery's wiring at the public door, where media, memory and people meet."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

from nora.app.composition_recognition import face_references
from nora.memory import MemberPosts


def door_gallery(
    cfg: Any, engine: Any, shared: Any, policy: Any, registration: Any,
    screen: Callable[[str], str | None], thread_graph: Callable[[Any], Any],
    beside: Callable[[str, int], Any],
) -> Callable[[Any], Any]:
    """The gallery, once it is given the portal's member access. `beside` opens connections next to
    the requests' pool: a write there asks that pool who the person is while it is open."""
    media, memory = (importlib.import_module(f"nora.{area}").wire for area in ("media", "memory"))
    access = shared.managed.access
    references = face_references(cfg, engine, access)
    writes = None if references is None else beside("nora_public_door_faces", 1)

    def gallery(viewer: Any) -> Any:
        return media.gallery(
            engine, blobs=shared.blobs, social_off=access.social_off_ids, screen=screen,
            names_person=memory.names_person, references=references,
            told=None if references is None else memory.told_sightings(
                engine, registration, policy, access, timezone=cfg.cognition.timezone),
            writes=writes, finder=media.face_finder(cfg.media.recognition),
            posts=MemberPosts(
                graph=thread_graph(viewer), viewer_access=viewer, screen=screen,
                bindings=shared.managed.bindings,
                standings=references.standings if references is not None else None))

    return gallery
