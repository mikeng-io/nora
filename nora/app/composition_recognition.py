"""Recognition's wiring, where media, memory and people meet: who may be named, what an off
erases, and the naming and learning that run beside social perception."""

from __future__ import annotations

import functools
import importlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from nora.agent.before_sending import BeforeSending
from nora.agent.clearance import closed_lines
from nora.agent.face_names import tells_faces
from nora.agent.room import Room
from nora.domain.lineage import LiveRoom
from nora.domain.live import LiveSet
from nora.persons import DIRECT_PLATFORMS

log = logging.getLogger("nora.app.composition")


def recognition_erasers() -> tuple[Any, ...]:
    """Everything learned of a person that an off or a leave erases with it. `nora.media` is
    reached by name so media's adapters do not transitively import `nora.media.wire`."""
    import nora.memory as memory_area

    return (
        importlib.import_module("nora.media").FaceReferenceErasure(),
        memory_area.wire.SightingErasure(),
    )


def included_members(cfg: Any, access: Any) -> Any:
    """Who counts as yes until they say no; None where everybody is asked first. Nobody is
    included where they could not sign in to the web app to turn it off."""
    ways = ways_in(cfg)
    if cfg.media.recognition.members != "included" or not ways:
        return None
    return functools.partial(access.let_in, ways_in=ways)


def ways_in(cfg: Any) -> frozenset[tuple[str, str]]:
    """What first opens the web app here: each platform with the kind of id it asks for. None
    while the public door is off or identities come from files."""
    if cfg.identity.backend != "managed" or not cfg.api.public.enabled:
        return frozenset()
    codes = cfg.otp.enabled and cfg.credentials.get(cfg.otp.secret_env, "").strip()
    by_code = {(name, "phone") for name, platform in cfg.platforms
               if codes and platform.enabled and name in DIRECT_PLATFORMS}
    # Whoever is known on Telegram alone is asked first, though they can sign in there.
    return frozenset(by_code | {
        (name, "user_id") for name in cfg.identity.managed.sign_in_providers
        if name != "telegram"})


def face_references(cfg: Any, engine: Any, access: Any) -> Any:
    """The one store of references, which also says who a sighting may name. None while off."""
    if not cfg.media.recognition.enabled:
        return None
    import nora.memory as memory_area
    import nora.people as people_area

    return importlib.import_module("nora.media").SqlFaceReferences(
        engine, choices=people_area.SqlRecognitionChoice(engine),
        identity_ids=access.identity_ids, member_units=access.member_units,
        sightings=memory_area.wire.SightingErasure(),
        included=included_members(cfg, access), rooms=access.rooms_naming,
    )


def names_in_rooms(cfg: Any, services: Any) -> Any:
    """`services`, whose access now knows whether pictures of group rooms may name people."""
    settings = cfg.media.recognition
    services.access.names_in_rooms = settings.enabled and settings.group_pictures
    return services


def with_member_lists(access: Any, rosters: Any, registry: Any) -> Any:
    """`rosters`, by which `access` now knows whether a chat may be told a name from a face."""
    access.tells_faces = tells_faces(access, _who_is_there(access, rosters, registry))
    return rosters


def close_lines(
    readers: Any, access: Any, rosters: Any, registry: Any, lineage: Any,
) -> Any:
    """`lineage`, by which `readers` of a room's recent lines now leave out what is closed to
    somebody there."""
    closed = closed_lines(access, lineage, _who_is_there(access, rosters, registry))
    for reader in readers:
        reader.closed = closed
    return lineage


def people_there(
    access: Any, rosters: Any, registry: Any,
) -> Callable[[str, str], Awaitable[LiveRoom]]:
    """Who is in a room now, for what is shown to all of them."""
    room_for = _who_is_there(access, rosters, registry)

    async def there(platform: str, chat: str) -> LiveRoom:
        return (await room_for(platform, chat).scope()).live()

    return there


def before_sending(access: Any, rosters: Any, registry: Any, lineage: Any) -> BeforeSending:
    """What asks once more who may know something, just before it leaves."""
    return BeforeSending(access, lineage, _who_is_there(access, rosters, registry))


def _who_is_there(access: Any, rosters: Any, registry: Any) -> Callable[[str, str], Room]:
    return lambda platform, chat: Room(
        platform=platform, conversation_id=chat, roster_source=rosters.get(platform),
        access=access, self_ids=registry.self_aliases())


def room_picture_names(cfg: Any, engine: Any, access: Any) -> Any:
    """Who is in the pictures of group rooms, for the transcripts. None while they are not named."""
    if not (cfg.media.recognition.enabled and cfg.media.recognition.group_pictures):
        return None

    async def name_of(person_id: str) -> str | None:
        ids = await access.identity_ids(person_id)
        person = await access.person(ids[0]) if ids else None
        return person.display_name if person else None

    import nora.memory as memory_area

    return memory_area.wire.SqlRoomPictureNames(
        engine, name_of, rooms=access.rooms_naming, social_off=access.social_off_ids,
        tells=lambda platform, chat: access.tells_faces(platform, chat))


def recognition_off(cfg: Any, engine: Any, access: Any) -> Any:
    """Turn one person's recognition off from chat. None while nobody is recognised."""
    if not cfg.media.recognition.enabled:
        return None
    import nora.people as people_area

    return people_area.RecognitionOff(
        choices=people_area.SqlRecognitionChoice(engine), erasers=recognition_erasers(),
        identity_ids=access.identity_ids)


@dataclass(frozen=True)
class RecognitionWiring:
    naming: Any = None
    loop: Any = None


def recognition(
    cfg: Any, engine: Any, access: Any, persons: Any, blobs: Any, metrics: Any, admission: Any,
) -> RecognitionWiring:
    """Naming and learning, or neither while recognition is off or no bytes are kept."""
    references = face_references(cfg, engine, access)
    if references is None:
        return RecognitionWiring()
    if (cfg.media.recognition.members == "included"
            and included_members(cfg, access) is None):
        log.warning(
            '[media.recognition] members = "included" waits for a way to sign in: [api.public] '
            'enabled, [identity] backend = "managed", and [otp] or "discord" in '
            'sign_in_providers. Nobody could turn it off yet, so everybody is asked')
    if blobs is None:
        return RecognitionWiring()
    import nora.memory as memory_area

    media = importlib.import_module("nora.media").wire
    return RecognitionWiring(*media.recognition(
        cfg.media.recognition, engine, references=references, blobs=blobs, metrics=metrics,
        opted_out=LiveSet(persons.social_off_ids), social_off=access.live_social_off,
        sightings=memory_area.wire.sightings(engine, admission), rooms=access.rooms_naming,
    ))
