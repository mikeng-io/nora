"""Content and presentation rules for selected graph rows."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from nora.agent.social_read import location_shown
from nora.domain.lineage import Lineage, RenderRoom
from nora.memory.domain.authored_output import HEARD_BY, read_draft, shown_tool_call
from nora.memory.domain.registration import ROLLUP_CONTENT_FIELDS, SEARCHABLE_SOURCES
from nora.memory.domain.retrieval import RetrievalScope
from nora.memory.domain.told_of import acquaintances_in

_ROLE = {
    "person_id": "author",
    "messages.person_id": "author",
    "actor_id": "author",
    "target_author_id": "target",
    "person": "subject",
    "social_item.person": "subject",
    "subject_id": "subject",
    "authority_identity": "author",
    "nora_act.authority_identity": "author",
    "requester_person_id": "author",
    "author": "author",
}
_CONDITION_FIELDS = (
    "done_when", "holds_while", "drop_when", "deadline", "review_time", "trigger",
    "ending", "ended_at",
)
_VALIDITY_FIELDS = ("valid_to", "window_end")
_ROLLUP_KINDS = {
    "presence_stays": "stay", "presence_trips": "trip", "presence_derived_places": "place",
}
_SHOWN_AS = {"source_kind": "place_kind"}


def _instant(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


def _content(
    source: str, image: Mapping[str, Any], target: RenderRoom | None, call_bytes: int,
) -> object:
    if source in ROLLUP_CONTENT_FIELDS:
        kind = _ROLLUP_KINDS.get(source, source.removeprefix("rollup_"))
        return {
            "kind": kind,
            **{_SHOWN_AS.get(name, name): image[name]
               for name in ROLLUP_CONTENT_FIELDS[source] if name in image},
        }
    if source == "messages":
        return {
            "body": image.get("current_body", image.get("body")),
            "sender_name": image.get("sender_name"),
            "is_nora": bool(image.get("is_nora")),
        }
    if source == "entity" and acquaintances_in(Lineage.from_json(image.get("lineage"))):
        return {"name": image.get("name"), "aliases": image.get("aliases"), "no_member": True}
    if source == "graph_exchange":
        return image.get("text")
    if source == "graph_deed":
        content: dict[str, object] = {
            "text": image.get("text"),
            "revision": image.get("revision", 1),
            "outcome": image.get("outcome"),
            "incomplete": bool(image.get("incomplete")),
            "needs_answer": bool(image.get("needs_answer")),
            "answered_revision": int(image.get("answered_revision") or 0),
        }
        if image.get("handoff_note") is not None:
            content["handoff_note"] = image["handoff_note"]
        return content
    if source == "media_item":
        sha256 = str(image.get("sha256") or "")
        return {
            "title": image.get("title") or "",
            "description": image.get("description") or "",
            "media_type": image.get("media_type") or "",
            "handle": sha256[:6],
            "media_fetch": sha256[:6],
            "message_id": image.get("message_id"),
            **{key: image[key] for key in ("sighted", "faces") if image.get(key)},
        }
    if source == "social_item":
        return _social_content(image, target)
    if source == "nora_pass_output":
        output = {key: image[key] for key in (
            "output_kind", "content", "silence_reason", "recheck_reason", "authority_intention",
        ) if image.get(key) is not None}
        if "content" in output:
            output["content"], heard_by = read_draft(output["output_kind"], output["content"])
            if heard_by is not None:
                output[HEARD_BY] = heard_by
        if output.get("output_kind") == "tool_call":
            output["content"] = shown_tool_call(output.get("content"), call_bytes)
        return output
    if source == "nora_act":
        return {key: image.get(key) for key in ("act_kind", "executor", "fulfils")}
    if source == "nora_act_outcome":
        return {key: image.get(key) for key in ("verdict", "result")}
    if source in ("claim", "intention"):
        return image.get("content")
    if source == "edge":
        return {field: image[field] for field in ("type", "src_id", "dst_id")}
    if source == "intention_verdict":
        return {field: image[field] for field in (
            "ending", "ended_at", "form", "condition_form",
        )}
    if source in ("activity_event", "activity_session", "rollup_coplay"):
        is_open_session = source == "activity_session" and image.get("valid_to") is None
        fields: tuple[str, ...] = ("source", "event", "activity", "title", "valid_from", "valid_to")
        if not is_open_session:
            fields = (*fields, "last_confirmed_at")
        content = {name: image[name] for name in fields if name in image}
        if source == "activity_session" and not is_open_session:
            cov = image.get("coverage")
            cov_state = cov.get("state") if isinstance(cov, Mapping) else None
            if cov_state is not None:
                content["coverage"] = cov_state
            if cov_state not in (None, "covered"):
                content.pop("valid_to", None)
                content["end_confirmed"] = False
        return content
    if image.get("source_kind") == "offer":
        if source == "platform_observation":
            return {**image["payload"], "by": image.get("actor_id")}
        return image["source_state"]
    if source == "presence_event":
        # Who and when ride on the row's planes; a place is never on the event.
        return {"event": image.get("event")}
    if source == "lesson_tally":
        return {field: image[field] for field in ("claim_id", "support", "contradiction")}
    return {name: image[name] for name in SEARCHABLE_SOURCES.get(source, ()) if name in image}


def _social_content(image: Mapping[str, Any], target: RenderRoom | None) -> dict[str, object]:
    """`target` None is a unit read: no room sees it, and a citing row keeps the place limit."""
    kind = image.get("source_kind")
    content: dict[str, object] = {"kind": kind}
    content.update({key: image[key] for key in ("caption", "alt_text") if image.get(key)})
    if ((place := image.get("location")) and (person := image.get("person"))
            and (target is None or location_shown(person, target))):
        content["location"] = place
    if media := image.get("media"):
        unread = ("not read yet" if image.get("media_outcome") in (None, "capped")
                  else "could not be read")
        content["media"] = [
            {"kind": (item.get("media_type") or "media").partition("/")[0],
             **({key: item[key] for key in ("title", "description") if item.get(key)}
                or {"status": unread})}
            for item in media
        ]
    elif kind in ("story_frame", "post", "reel") and not image.get("media_ref"):
        content["media"] = "media were not kept"
    content.update({key: image[key] for key in ("sighted", "faces") if image.get(key)})
    return content


def _staleness_cause(
    origin: str | None, scope: RetrievalScope, dm_rooms: frozenset[str],
) -> str | None:
    if origin is None:
        return "items_since_unavailable"
    if origin in dm_rooms and origin not in (scope.search_rooms or ()):
        return "items_since_out_of_scope"
    return None


def _has_time_trigger(image: Mapping[str, Any]) -> bool:
    trigger = image.get("trigger")
    return isinstance(trigger, dict) and trigger.get("kind") == "time"
