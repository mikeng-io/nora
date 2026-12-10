"""Content and presentation rules for selected graph rows."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from nora.memory.domain.registration import ROLLUP_CONTENT_FIELDS, SEARCHABLE_SOURCES
from nora.memory.domain.retrieval import RetrievalScope

_ROLE = {
    "person_id": "author",
    "messages.person_id": "author",
    "actor_id": "author",
    "target_author_id": "target",
    "person": "subject",
    "subject_id": "subject",
    "authority_identity": "author",
    "nora_act.authority_identity": "author",
    "requester_person_id": "author",
    "author": "author",
}
_CONDITION_FIELDS = (
    "done_when", "drop_when", "deadline", "review_time", "trigger", "ending", "ended_at",
)
_VALIDITY_FIELDS = ("valid_to", "window_end")


def _instant(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


def _content(source: str, image: Mapping[str, Any]) -> object:
    if source in ROLLUP_CONTENT_FIELDS:
        kind = {"presence_stays": "stay", "presence_trips": "trip"}.get(
            source, source.removeprefix("rollup_"),
        )
        return {
            "kind": kind,
            **{name: image[name] for name in ROLLUP_CONTENT_FIELDS[source] if name in image},
        }
    if source == "messages":
        return {
            "body": image.get("current_body", image.get("body")),
            "sender_name": image.get("sender_name"),
            "is_nora": bool(image.get("is_nora")),
        }
    if source == "graph_exchange":
        return image.get("text")
    if source == "media_item":
        sha256 = str(image.get("sha256") or "")
        return {
            "title": image.get("title") or "",
            "description": image.get("description") or "",
            "media_type": image.get("media_type") or "",
            "handle": sha256[:6],
            "media_fetch": sha256[:6],
            "message_id": image.get("message_id"),
        }
    if source in ("claim", "nora_pass_output"):
        return image.get("content")
    if source == "edge":
        return {field: image[field] for field in ("type", "src_id", "dst_id")}
    if source == "intention_verdict":
        return {field: image[field] for field in (
            "intention_id", "ending", "ended_at", "witness_id", "form", "condition_form",
        )}
    if source == "presence_event":
        # Who and when ride on the row's planes; a place is never on the event.
        return {"event": image.get("event")}
    if source == "source_health":
        return {field: image[field] for field in ("source", "scope", "event", "outcome")}
    if source == "lesson_tally":
        return {field: image[field] for field in ("claim_id", "support", "contradiction")}
    return {name: image[name] for name in SEARCHABLE_SOURCES.get(source, ()) if name in image}


def _staleness_cause(
    origin: str | None, scope: RetrievalScope, dm_rooms: frozenset[str],
) -> str | None:
    if origin is None:
        return "items_since_unavailable"
    if origin in dm_rooms and scope.room_keys.get(origin, origin) != scope.room:
        return "items_since_out_of_scope"
    return None


def _has_time_trigger(image: Mapping[str, Any]) -> bool:
    trigger = image.get("trigger")
    return isinstance(trigger, dict) and trigger.get("kind") == "time"
