from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from nora.agent.room import who_is_meant
from nora.agent.toolkit.results import _record, _record_room
from nora.agent.toolkit.rooms import _asked_about, _miss, note_this_room
from nora.agent.toolkit.spec import _spec
from nora.domain.lineage import PLAY, ROW, Lineage, LineageEntry
from nora.domain.time_text import read_time
from nora.memory import note_beside, note_sources

from .membership import _make_member_update as _make_member_update
from .recognition import _make_recognition_cancel as _make_recognition_cancel

log = logging.getLogger(__name__)


def _make_member_list(deps):
    metrics = deps.metrics
    room = deps.room

    async def member_list() -> dict:
        """Who is in this conversation. Call this when somebody asks who is
        here.

        SHOULD: call it rather than guess from the transcript. People who have not
        spoken lately are still here, and people named in a message may not be.

        Returns `status`: ok (`members`) or unavailable (`note`)."""
        note_this_room(deps)
        view = await room.members()
        if not view.available:
            _record_room(metrics, "member_list", "unavailable")
            return {
                "status": "unavailable",
                "note": "I can't check who is in this group right now. Say so, "
                "and do not guess from the conversation.",
            }
        _record_room(
            metrics,
            "member_list",
            "ok",
            members=len(view.people),
            unnamed=view.unnamed,
        )
        return {
            "status": "ok",
            "members": [p.name for p in view.people],
            # A count, never the ids: the only thing Nora holds for these
            # accounts is a phone number or an ACI, kept off the wire.
            "members_i_have_no_name_for": view.unnamed,
        }

    return member_list


def _make_member_search(deps):
    content_checks = deps.content_checks
    metrics = deps.metrics
    room = deps.room

    async def member_search(name: str) -> dict:
        """Work out who a name or nickname in this conversation refers to. Call
        this when a message uses a name you do not recognise.

        Call it when knowing who it is changes your answer. It knows only people
        in THIS conversation, so do not call it for a name you were already given
        (the person who tagged you) or for someone plainly outside the chat, such
        as a singer or a company.

        Returns `status`: ok, not_found, ambiguous or unavailable, with a `note`
        on how to report it.

        Args:
            name: The name, nickname or @username exactly as it appeared in
                the message.
        """
        note_this_room(deps)
        view = await room.scope()
        if not view.available:
            _record_room(metrics, "member_search", "unavailable")
            return {
                "status": "unavailable",
                "note": "I can't check who is in this group right now, so I can't "
                "tell you who that is. Say so rather than guessing.",
            }
        matches = await room.find(view, name)
        # `name` is never in the line. It is the one MODEL-SUPPLIED string
        # these tools take, and `_asked_about` exists because a model does put
        # phone numbers in it.
        if not matches:
            miss = _miss(name, view, content_checks=content_checks)
            _record_room(metrics, "member_search", miss["status"], candidates=0)
            return miss
        if len(matches) > 1:
            _record_room(metrics, "member_search", "ambiguous", candidates=len(matches))
            return {
                "status": "ambiguous",
                **_asked_about(name, content_checks=content_checks),
                "could_be": [p.name for p in matches],
                "note": "More than one person here goes by that. Ask which one.",
            }
        person = matches[0]
        _record_room(metrics, "member_search", "ok", candidates=1)
        return {
            "status": "ok",
            **_asked_about(name, content_checks=content_checks),
            "name": person.name,
            "also_called": list(person.aliases),
            "note": "This person is in this conversation.",
        }

    return member_search


_TIMES = frozenset({"observed_at", "last_confirmed_at", "start", "end"})


def _in_zone(row: Mapping[str, Any], zone: ZoneInfo) -> dict[str, Any]:
    """A row of the answer with its times in `zone`: they are stored in UTC."""
    return {
        name: datetime.fromisoformat(value).astimezone(zone).isoformat(timespec="seconds")
        if name in _TIMES and value is not None
        else [_in_zone(one, zone) for one in value] if name == "activities" else value
        for name, value in row.items()}


def _activity_tools(deps):
    async def run(tool, names, *, what=None, at=None, interval=None):
        def finish(result):
            _record(deps.metrics, tool, result["status"])
            return result

        unavailable = {"status": "unavailable", "note": "Activity could not be checked."}
        missing = {"status": "nothing_found", "note": "No matching person is known here."}
        note_beside()  # Until somebody is found, it tells nothing of anybody.
        try:
            open_ = await deps.whose_is_open(PLAY)
            if open_ is None:
                return finish(unavailable)
            asked = [open_.people] if names is None else [
                who_is_meant(open_.people, name) for name in names]
            people = {ref.person_id: ref.name for found in asked for ref in found}
            unread = open_.clearance.unread and (names is None or not all(asked))
            if not people:
                return finish(unavailable if unread else missing)
            activity = getattr(deps.rooms, "activity", None)
            if not activity:
                return finish(unavailable)
            note_sources(Lineage.of({ROW: (LineageEntry(PLAY, person) for person in people)}))
            more = " Not everybody could be checked." if unread else ""
            now = deps.now_fn()
            if tool == "activity_read":
                if what not in ("online", "playing", "voice", "all") or deps.historical:
                    return finish(unavailable)
                rows = await activity.live(open_.unit, people, now)
                if not rows:
                    return finish(unavailable)
                if what in ("playing", "voice"):
                    for row in rows:
                        if "activities" in row:
                            row["activities"] = [
                                a for a in row["activities"] if a["kind"] == what
                            ]
                return finish({
                    "status": "unavailable" if all(
                        r["visibility"] in ("unavailable", "not_linked") for r in rows
                    ) else "ok",
                    "people": [_in_zone(row, deps.zone) for row in rows],
                    "note": "Live only. Hidden, unavailable and unlinked states are unknown. "
                            "Voice membership does not establish availability." + more,
                })
            if at is not None and interval is None:
                start = end = read_time(at, deps.zone)
            elif at is None and interval is not None and len(interval) == 2:
                start = read_time(interval[0], deps.zone)
                end = read_time(interval[1], deps.zone, end_of_day=True, now=now)
            else:
                return finish(unavailable)
            if start is None or end is None or not start <= end <= now:
                return finish(unavailable)
            told = await activity.timeline(
                open_.unit, people, now, deps.room.platform, deps.bound_conversation_id, start, end,
                live=(await deps.room.scope()).live(), historical=deps.historical,
            )
            if "timeline" in told:
                told["timeline"] = [_in_zone(entry, deps.zone) for entry in told["timeline"]]
            return finish({**told, "note": f"{told.get('note', '')}{more}".strip()})
        except Exception:
            log.exception("Activity lookup failed")
            return finish(unavailable)

    async def activity_read(
        what: Literal["online", "playing", "voice", "all"] = "all",
        names: list[str] | None = None,
    ) -> dict:
        """Read live availability, play and voice by source when someone asks who is active.

        Check the people you name, or everyone known here when you name nobody."""
        return await run("activity_read", names, what=what)

    async def activity_query(
        names: list[str] | None = None, at: str | None = None, interval: list[str] | None = None,
    ) -> dict:
        """Read sessions, milestones and coverage when someone asks about past activity.

        Use one timestamp or an interval of two timestamps in chronological order.
        Check the people you name, or everyone known here when you name nobody."""
        return await run("activity_query", names, at=at, interval=interval)

    return activity_read, activity_query


def build(deps):
    activity_read, activity_query = _activity_tools(deps)
    member_list = _make_member_list(deps)
    member_search = _make_member_search(deps)
    member_update = _make_member_update(deps)
    return (
        _spec("activity_read", activity_read),
        _spec("activity_query", activity_query),
        _spec("member_list", member_list),
        _spec("member_search", member_search),
        _spec("member_update", member_update),
        _spec("recognition_cancel", _make_recognition_cancel(deps)),
    )
