"""Recognition's wiring, where media, memory and people meet: who may be named, what an off
erases, and the naming and learning that run beside social perception."""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any

from nora.domain.live import LiveSet


def _sighting_erasure() -> Any:
    """Memory's erasure, telling the gallery's viewers when it takes a name from them."""
    return importlib.import_module("nora.memory").wire.SightingErasure(
        importlib.import_module("nora.media").tell_names_lost)


def recognition_erasers() -> tuple[Any, ...]:
    """Everything learned of a person that an off or a leave erases with it. The areas are
    reached by name: media's root imports this module's importers."""
    return (
        importlib.import_module("nora.media").FaceReferenceErasure(),
        _sighting_erasure(),
    )


def face_references(cfg: Any, engine: Any, access: Any) -> Any:
    """The one store of references, which also says who a sighting may name. None while off."""
    if not cfg.media.recognition.enabled:
        return None
    people = importlib.import_module("nora.people")
    return importlib.import_module("nora.media").SqlFaceReferences(
        engine, choices=people.SqlRecognitionChoice(engine),
        identity_ids=access.identity_ids, member_units=access.member_units,
        sightings=_sighting_erasure(),
    )


def recognition_off(cfg: Any, engine: Any, access: Any) -> Any:
    """Turn one person's recognition off from chat. None while nobody is recognised."""
    if not cfg.media.recognition.enabled:
        return None
    people = importlib.import_module("nora.people")
    return people.RecognitionOff(
        choices=people.SqlRecognitionChoice(engine), erasers=recognition_erasers(),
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
    if references is None or blobs is None:
        return RecognitionWiring()
    media = importlib.import_module("nora.media.wire")
    memory = importlib.import_module("nora.memory")
    return RecognitionWiring(*media.recognition(
        cfg.media.recognition, engine, references=references, blobs=blobs, metrics=metrics,
        opted_out=LiveSet(persons.social_off_ids),
        sightings=memory.wire.sightings(engine, admission),
    ))
