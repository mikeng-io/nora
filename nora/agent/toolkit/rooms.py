from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from nora.agent.room import Room, RoomView, _key, _names_of, tell_apart
from nora.agent.security import scan_identifiers
from nora.domain.identity import room_handle, sender_handle
from nora.domain.lineage import ROW, Lineage, message, room_key, split_room
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import (
    PersonRef,
    TranscriptRow,
)
from nora.domain.self_presence import KnownRoom, platform_name
from nora.memory import note_sources

ROOM_ACTIVITY_WINDOW_HOURS = 24


async def _name_rows(
    persons: Any, room: Room, rows: Sequence[TranscriptRow], *,
    platform: str, conversation_id: str,
) -> Sequence[TranscriptRow]:
    """Name handed-out rows through their actual room's selected authority."""
    access = room.access
    if access is None:
        return persons.name_transcript(rows, platform=platform)
    return await access.name_transcript(
        rows, platform=platform,
        scope=Scope(ScopeKind.ROOM, room_scope_id(platform, conversation_id)))


def note_this_room(deps: Any) -> None:
    """Note that an answer is from what this room itself holds: its people, its polls, its talk."""
    note_sources(Lineage.of({
        ROW: (message(room_key(deps.room.platform, deps.bound_conversation_id)),)}))


_ROOM_CONNECTION: Mapping[str, str] = {
    "up": "up",
    "reconnecting": "reconnecting",
    "needs_a_person": "needs a person",
    "not_running": "not running",
    "unknown": "could not check",
}

_UNCHECKED = "could not check"


def _room_name(room: KnownRoom) -> str:
    """Use the operator's label or fall back to the network name."""
    return room.label or platform_name(room.platform)


def _fold(text: str) -> str:
    return " ".join(str(text).split()).casefold()


def _rooms_called(rooms: Sequence[KnownRoom], asked: str) -> list[KnownRoom]:
    """Every room of THIS unit `asked` may mean: one is the room, several are for the asker."""
    if asked.startswith("room:"):
        found = [r for r in rooms if room_handle(room_key(r.platform, r.conversation_id)) == asked]
        return found if len(found) == 1 else []
    if split_room(asked)[0] is not None:
        return []
    key = _fold(asked)
    if not key:
        return []
    named = [r for r in rooms if key in {_fold(_room_name(r)), _fold(r.channel_name)}]
    if any(_fold(_room_name(r)) == key for r in named):
        return named
    # A channel called like a network does not take the network's word from its rooms.
    return named + [r for r in rooms if r not in named
                    and key in {_fold(r.platform), _fold(platform_name(r.platform))}]


_ACTIVITY_KEY = f"messages_last_{ROOM_ACTIVITY_WINDOW_HOURS}h"

_SPEAKERS_KEY = f"speakers_last_{ROOM_ACTIVITY_WINDOW_HOURS}h"


def _by_activity(entry: Mapping[str, object]) -> tuple[int, int]:
    """Sort key for `room_list`: most messages first, unchecked rooms last."""
    count = entry.get(_ACTIVITY_KEY)
    return (0, -count) if isinstance(count, int) else (1, 0)


def _leaders(listed: Sequence[Mapping[str, object]], key: str) -> tuple[list[str], int]:
    """The rooms with the highest count under `key`, quoted, and that count."""
    counted: list[tuple[str, int]] = []
    for e in listed:
        value = e[key]
        if isinstance(value, int):
            counted.append((str(e["room"]), value))
    top = max((c for _, c in counted), default=0)
    return [f'"{name}"' for name, c in counted if c == top], top


def _joined(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _busiest_sentence(listed: Sequence[Mapping[str, object]]) -> str:
    """Compare room activity while distinguishing unchecked rooms."""
    window = f"the last {ROOM_ACTIVITY_WINDOW_HOURS} hours"
    unchecked = [str(e["room"]) for e in listed if not isinstance(e[_ACTIVITY_KEY], int)]
    if len(unchecked) == len(listed):
        return "Activity could not be checked for any room."
    by_messages, messages = _leaders(listed, _ACTIVITY_KEY)
    by_people, people = _leaders(listed, _SPEAKERS_KEY)
    if messages == 0:
        # Limit absence claims to rooms read successfully.
        sentence = (
            f"The rooms that could be checked had no messages in {window}."
            if unchecked
            else f"No listed room had messages in {window}."
        )
    else:
        each_m = " each" if len(by_messages) > 1 else ""
        each_p = " each" if len(by_people) > 1 else ""
        m_noun = "message" if messages == 1 else "messages"
        p_noun = "person" if people == 1 else "people"
        if by_messages == by_people:
            verb = "was" if len(by_messages) == 1 else "were"
            sentence = (
                f"{_joined(by_messages)} {verb} the busiest in {window}: "
                f"{messages} {m_noun} from {people} {p_noun}{each_m}."
            )
        else:
            sentence = (
                f"{_joined(by_messages)} had the most messages in {window} "
                f"({messages}{each_m}), and {_joined(by_people)} had the most "
                f"people talking ({people}{each_p})."
            )
    if unchecked:
        sentence += (
            " Activity could not be checked for "
            + ", ".join(f'"{name}"' for name in unchecked)
            + "."
        )
    return sentence


_AMBIGUOUS_PERSON = (
    "More than one person known here goes by that. Ask which one, or call again with one of "
    "could_be."
)

_AMBIGUOUS_ASK = "More than one person known here goes by that. Ask which one."


def _ambiguous_person(
    matches: Sequence[PersonRef],
    among: Sequence[PersonRef],
    *,
    by_id: bool,
) -> dict:
    """Offer alternatives only when every candidate has a distinguishing label."""
    labels = tell_apart(matches, among, by_id=by_id)
    if any(label is None for label in labels):
        return {"status": "ambiguous", "note": _AMBIGUOUS_ASK}
    return {"status": "ambiguous", "could_be": labels, "note": _AMBIGUOUS_PERSON}


def _asked_about(name: str, *, content_checks: bool = True) -> dict:
    """Echo the model's own word back, unless the word is an identifier."""
    return {} if scan_identifiers(name, content_checks=content_checks) else {"asked_about": name}


def _miss(name: str, view: RoomView, *, content_checks: bool = True) -> dict:
    """The answer when a name resolves to nobody in this room."""
    if view.degraded:
        return {
            "status": "unavailable",
            **_asked_about(name, content_checks=content_checks),
            "note": "I can't check who is in this room right now, so I can't tell "
            "you who that is. Say so rather than guessing.",
        }
    return {
        "status": "not_found",
        **_asked_about(name, content_checks=content_checks),
        "note": "Nobody in this conversation goes by that. Say you're not sure who "
        "they mean. Do not guess, and do not answer as if you knew them.",
    }


def _speaker(row: TranscriptRow, display_name: str = "") -> str:
    """Never use a transport account as a fallback for an unknown person."""
    return "nora" if row.is_nora else row.person_id or sender_handle(row.sender_id)


def _said(body: str | None) -> str:
    """A row's body, whitespace-collapsed, for matching against the model's words."""
    return " ".join((body or "").split()).casefold()


def _known_names(persons, access: Any = None) -> frozenset[str]:
    """Every name and alias Nora can put to a person, normalised, ≥2 chars."""
    names: set[str] = set()
    managed = access is not None and not access.is_file_backend
    for ref in access.known_refs() if managed else getattr(persons, "by_person", {}).values():
        names |= {key for key in _names_of(ref) if len(key) >= 2}
    return frozenset(names)


def _count_known_names(text: str, names: frozenset[str]) -> int:
    """How many distinct known person-names/aliases appear in `text`."""
    key = _key(text)
    return sum(1 for name in names if name in key)
