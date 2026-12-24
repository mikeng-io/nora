from __future__ import annotations

import logging
from datetime import UTC, datetime

from nora.agent.lineage import entry_permits
from nora.agent.room import find_by_name
from nora.agent.social_read import SOCIAL_READ_MAX, location_shown, render_items
from nora.agent.toolkit.clock import _HKT
from nora.agent.toolkit.interval import parse_interval
from nora.agent.toolkit.results import _memory_result, _record
from nora.agent.toolkit.rooms import _ambiguous_person
from nora.domain.lineage import (
    SOCIAL,
    LineageEntry,
)
from nora.domain.models import PersonRef
from nora.social.adapters.tools.shared import (
    _SOCIAL_COLLAB,
    _SOCIAL_ITEM_CUT,
    _SOCIAL_MORE,
    _SOCIAL_NO_PERSON,
    _SOCIAL_NONE,
    _SOCIAL_OFF,
    _SOCIAL_OK,
    _SOCIAL_TIME,
    _SOCIAL_WITHHELD,
)

log = logging.getLogger("nora.tools")


async def _listed(deps, target) -> list[PersonRef]:
    """The people whose items this room may read, named as they are named here."""
    access = getattr(deps.room, "access", None)
    managed = access is not None and not access.is_file_backend
    people = await access.person_refs() if managed else deps.persons.by_person.values()
    listed = [
        ref for ref in people
        if entry_permits(LineageEntry(SOCIAL, subject=ref.person_id), target, origin=None)
    ]
    if not managed:
        return listed
    return [await access.person_ref(ref.person_id, scope=deps.room.room_scope) or ref
            for ref in listed]


async def _recorded_ids(deps, person_id: str) -> tuple[str, ...]:
    """Every id their items may be recorded under: one from before a rename has the retired id."""
    access = getattr(deps.room, "access", None)
    if access is not None and not access.is_file_backend:
        return await access.identity_ids(person_id) or (person_id,)
    current = deps.persons.subject_id_for(person_id)
    return tuple(dict.fromkeys((person_id, current, *deps.persons.former_ids_for(current))))


def _make_social_read(deps):
    content_checks = deps.content_checks
    metrics = deps.metrics
    social_items = deps.social_items
    _lineage_target = deps._lineage_target
    by_id = deps.by_id
    now_fn = deps.now_fn

    async def social_read(person: str, interval: str) -> dict:
        """Read a person's recorded stories and posts by time interval. Call this when
        somebody asks about what a room member posted or showed in the past.

        This reads the opted-in stream. For current external content, use social_fetch.
        SHOULD: name the person as they are named here. Items come newest first,
        each saying what it is and when it was posted. Statuses: ok,
        nothing_found, ambiguous, unavailable.

        Args:
            person: The person's name as used in this conversation.
            interval: ISO 8601, a date or start/end; an end date includes that
                whole day.
        """
        if social_items is None:
            _record(metrics, "social_read", "unavailable", reason="unwired")
            return {"status": "unavailable", "note": _SOCIAL_OFF}
        try:
            start_ms, end_ms = parse_interval(interval)
        except (ValueError, OverflowError):
            _record(metrics, "social_read", "unavailable", reason="time")
            return {"status": "unavailable", "note": _SOCIAL_TIME}
        bound = await _lineage_target("social_read")
        if bound is None:
            return {"status": "unavailable", "note": _SOCIAL_OFF}
        target = bound[0]
        # Resolve names and aliases only among listed members because the room may read only their
        # social items.
        try:
            listed = await _listed(deps, target)
        except Exception as exc:  # noqa: BLE001 - the message may name the person
            log.error("social_read could not read who is here: %s", type(exc).__name__)
            _record(metrics, "social_read", "unavailable", reason="people")
            return {"status": "unavailable", "note": _SOCIAL_OFF}
        matches = find_by_name(listed, str(person))
        if not matches:
            _record(metrics, "social_read", "nothing_found", reason="person")
            return {"status": "nothing_found", "note": _SOCIAL_NO_PERSON}
        if len(matches) > 1:
            _record(metrics, "social_read", "ambiguous")
            return _ambiguous_person(matches, listed, by_id=by_id)
        who = matches[0]
        try:
            # One more than is shown, so a full page says there are more.
            got = await social_items.items_of(
                persons=await _recorded_ids(deps, who.person_id),
                start=datetime.fromtimestamp(start_ms / 1000, tz=UTC),
                end=datetime.fromtimestamp(end_ms / 1000, tz=UTC),
                limit=SOCIAL_READ_MAX + 1,
            )
        except Exception:
            log.exception("social_read failed")
            _record(metrics, "social_read", "unavailable", reason="store")
            return {"status": "unavailable", "note": _SOCIAL_OFF}
        more = len(got) > SOCIAL_READ_MAX
        shown, withheld, cut = render_items(
            got[:SOCIAL_READ_MAX],
            by=who.name,
            place=location_shown(who.person_id, target),
            now=now_fn().astimezone(_HKT),
            content_checks=content_checks,
        )
        if not shown:
            _record(metrics, "social_read", "nothing_found", withheld=withheld)
            return {
                "status": "nothing_found",
                "note": _SOCIAL_WITHHELD if withheld else _SOCIAL_NONE,
            }
        notes = [_SOCIAL_OK]
        if any(", co-authored" in i["kind"] for i in shown):
            notes.append(_SOCIAL_COLLAB)
        if more or cut:
            notes.append(_SOCIAL_MORE)
        if any("more_seen" in i for i in shown):
            notes.append(_SOCIAL_ITEM_CUT)
        if withheld:
            notes.append(_SOCIAL_WITHHELD)
        _record(
            metrics,
            "social_read",
            "ok",
            items=len(shown),
            withheld=withheld,
            more=more or bool(cut),
        )
        result: dict = {"status": "ok", "items": shown, "note": " ".join(notes)}
        if more or cut:
            result["truncated"] = True
        return _memory_result(result)

    return social_read
