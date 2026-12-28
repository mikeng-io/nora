from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import nora.memory as memory
from nora.agent.catalog.groups import TRANSCRIPT_READ_MAX
from nora.app.composition_helpers import _room_ids_of
from nora.app.documents_service import DocumentService, rooms_named
from nora.domain.documents import RoomKey
from nora.domain.managed import CheckResult, PersonLifecycle
from nora.engagement.documents_context import DocumentsContextReader
from nora.people import named_viewable_rooms

"""Document service wiring steps."""


@dataclass(frozen=True)
class ServiceWiring:
    document_service: Any
    documents_context: Any


def service(
    allowlist: Any, record_store: Any, cfg: Any, clock: Any,
    cognition_context_screen: Any, cognition_shared_document_room: Any, content_checks: Any,
    documents_store: Any, media_objects: Any, metrics: Any, persons: Any,
    route_client: Any, engine: Any, access: Any = None, managed: Any = None,
) -> ServiceWiring:

    rooms_of = _rooms_of(allowlist, access, managed)

    registration = engine.get_execution_options()["item_registration"]
    document_service = DocumentService(
        store=documents_store,
        records=record_store,
        media=media_objects,
        media_window=cfg.store.context_window + TRANSCRIPT_READ_MAX,
        room_ids=_room_ids_of(allowlist),
        is_person=_is_person(persons, access),
        public_url=cfg.documents.public_url,
        # A Map names its places and the service looks them up. The same
        # client `route_search` and `place_read` use, so `[route]` off means a Map is `unavailable`.
        place_locator=route_client,
        # The read grant, from the selected identity authority (8765_44827).
        rooms_of=rooms_of,
        content_checks=content_checks,
        shared_room=cognition_shared_document_room,
        autonomous_screen=cognition_context_screen,
        writes=memory.EffectRecorder(memory.wire.act_envelope(engine)),
        room_unit=registration.scope.room_unit,
    )
    # `<documents>`: the one reader the tag path and the fire path
    # share. `None` while `[documents]` is off, so no room renders the block (the same
    # flag that withholds the document tools).
    documents_context: DocumentsContextReader | None = None
    if cfg.documents.enabled:
        documents_context = DocumentsContextReader(
            store=documents_store,
            room_ids=_room_ids_of(allowlist),
            clock=clock,
            metrics=metrics,
            rooms_of=rooms_of,
            shared_room=cognition_shared_document_room,
            autonomous_screen=cognition_context_screen,
        )
    return ServiceWiring(document_service=document_service, documents_context=documents_context)


def _is_person(persons: Any, access: Any) -> Callable[[str], Awaitable[bool]]:
    """Whether an id is a known person's, from the selected identity authority."""
    async def known(person_id: str) -> bool:
        if access is None or access.is_file_backend:
            return person_id in persons.by_person
        return await access.person_lifecycle(person_id) is PersonLifecycle.ACTIVE

    return known


def _rooms_of(
    allowlist: Any, access: Any, managed: Any,
) -> Callable[[str], Awaitable[frozenset[RoomKey]]]:
    """Rooms naming a person, from the selected identity authority; unavailable raises."""
    if access is None or access.is_file_backend:
        async def from_policy(person_id: str) -> frozenset[RoomKey]:
            return rooms_named(allowlist, person_id)

        return from_policy

    async def from_grants(person_id: str) -> frozenset[RoomKey]:
        rooms = await named_viewable_rooms(
            person_id, topology=managed.topology, authority=managed.authority)
        if isinstance(rooms, CheckResult):
            raise RuntimeError("the rooms naming this person are unavailable")
        return rooms

    return from_grants
