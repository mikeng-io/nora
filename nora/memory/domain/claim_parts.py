"""The parts of a claim beside its content: its title, its summary, a fact's attribute and a
situation's sort.

Its writer writes them once, beside the content. Each is optional: one that does not fit is left
out, and the claim is stored all the same."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, time
from typing import Literal, cast, get_args

from nora.domain.acquaintances import SAME_PERSON
from nora.domain.names import name_key
from nora.domain.prompt import HKT
from nora.memory.domain.admission_proposals import NamedEntity
from nora.memory.domain.attributes import ATTRIBUTES, known_attribute
from nora.memory.domain.events import MAX_PLACES, PLACE_NAME_MAX, EventPlace, PartOfDay
from nora.memory.domain.matters import stated_sort
from nora.memory.domain.row_header import without_row_header
from nora.memory.domain.time_trigger import aware_instant

TITLE_MAX = 60
SUMMARY_MAX = 280
VALUE_MAX = 80
Thing = Literal["place", "game", "subject"]
MOST_NAMED, MOST_ALIASES = 4, 5
#: What people are shown; a lesson, a skill, a grade and a sighting have no such parts.
WITH_PARTS = ("fact", "trait", "guess", "situation")

_HAN = re.compile(r"[\u3400-\u9fff]")


@dataclass(frozen=True, slots=True)
class ClaimParts:
    title: str | None = None
    summary: str | None = None
    attribute: str | None = None
    value: str | None = None
    sort: str | None = None
    part_of_day: PartOfDay | None = None
    places: tuple[EventPlace, ...] = ()
    owed_by: str | None = None
    owed_to: str | None = None

    @property
    def empty(self) -> bool:
        return self == ClaimParts()


def claim_parts(raw: Mapping[str, object], part: str) -> ClaimParts:
    """The parts among a writer's fields: each only where it fits, else None."""
    said = stated_parts(raw, part)
    if said.value is None or said.attribute is None:
        said = replace(said, attribute=None, value=None)
    if not is_a_day(aware_instant(raw.get("valid_from"))):
        said = replace(said, part_of_day=None)
    return said


def stated_parts(raw: Mapping[str, object], part: str) -> ClaimParts:
    """Each part by itself, for a revision that may name one of two that belong together."""
    if part not in WITH_PARTS:
        return ClaimParts()
    title, summary = _line(raw.get("title"), TITLE_MAX), _line(raw.get("summary"), SUMMARY_MAX)
    if part == "situation":
        return ClaimParts(title, summary, sort=stated_sort(raw.get("sort")),
                          part_of_day=_part_of_day(raw.get("part_of_day")),
                          places=_places(raw.get("places")),
                          owed_by=_one_of_them(raw.get("owed_by")),
                          owed_to=_one_of_them(raw.get("owed_to")))
    if part != "fact":
        return ClaimParts(title, summary)
    return ClaimParts(title, summary, known_attribute(raw.get("attribute")),
                      _line(raw.get("value"), VALUE_MAX))


def named_entities(raw: Mapping[str, object], part: str) -> tuple[NamedEntity, ...]:
    """What a claim says it is about besides people. An entry that does not fit is left out."""
    said, found = raw.get("entities"), []
    for one in said if isinstance(said, list) and part in WITH_PARTS else ():
        if (isinstance(one, Mapping) and one.get("what") in get_args(Thing)
                and (name := _line(one.get("name"), VALUE_MAX))):
            others, same_as = one.get("aliases"), one.get("same_as")
            aliases = dict.fromkeys(filter(None, (
                _line(it, VALUE_MAX) for it in (others if isinstance(others, list) else ()))))
            found.append(NamedEntity(name, tuple(aliases)[:MOST_ALIASES],
                                     _given(same_as)))
    return tuple(found[:MOST_NAMED])


def with_places(
    named: tuple[NamedEntity, ...], raw: Mapping[str, object], part: str,
) -> tuple[NamedEntity, ...]:
    """These, and each place that is given with an ID. One that is among them is not a second."""
    said, ids = raw.get("places") if part == "situation" else None, dict[str, str]()
    for one in said if isinstance(said, list) else ():
        if (isinstance(one, Mapping) and isinstance(name := one.get("name"), str)
                and (same_as := _given(one.get("same_as")))):
            ids.setdefault(name_key(name), same_as)
    for place in _places(said):
        if same_as := ids.get(name_key(place.name)):
            there = [one for one in named if name_key(place.name) in one.keys]
            named = tuple(
                replace(one, same_as=one.same_as or same_as) if one in there else one
                for one in named) + (() if there else (NamedEntity(place.name, same_as=same_as),))
    return named


def _given(same_as: object) -> str | None:
    """An ID that was given. One left empty says nothing."""
    return same_as.strip() or None if isinstance(same_as, str) else None


def left_the_language(summary: str | None, language: str) -> bool:
    """Whether a summary asked for in Chinese has no Chinese in it. Other languages are not told
    apart, and a title is not looked at, for a name keeps its own script."""
    return (summary is not None and language.split("-")[0] in ("zh", "yue")
            and _HAN.search(summary) is None)


def is_a_day(begins: datetime | None) -> bool:
    """Whether a beginning is a day alone, whose part can be told, and not an hour of it."""
    return begins is not None and begins.astimezone(HKT).time() == time.min


def _part_of_day(said: object) -> PartOfDay | None:
    word = said.strip().lower() if isinstance(said, str) else ""
    return cast("PartOfDay", word) if word in get_args(PartOfDay) else None


def _one_of_them(said: object) -> str | None:
    """Who owes or is owed, as the writer named them: admission says who that is."""
    name = said.strip() if isinstance(said, str) else ""
    return "nora" if name == "nora:nora" or name.endswith(":nora:nora") else name or None


def _places(said: object) -> tuple[EventPlace, ...]:
    """Each place once, by the name it was given, with the town it is in."""
    named: dict[str, EventPlace] = {}
    for one in said if isinstance(said, list) else ():
        name = _line(one.get("name"), PLACE_NAME_MAX) if isinstance(one, Mapping) else None
        if name is not None:
            named.setdefault(name_key(name) or name, EventPlace(
                name, town=_line(one.get("town"), PLACE_NAME_MAX)))
    return tuple(named.values())[:MAX_PLACES]


def unknown_attribute(raw: Mapping[str, object]) -> bool:
    """Whether a writer used a word the vocabulary lacks, which is worth counting."""
    word = raw.get("attribute")
    return known_attribute(word) is not None and str(word).strip().lower() not in (
        *ATTRIBUTES, SAME_PERSON)


def _line(value: object, longest: int) -> str | None:
    text = " ".join(without_row_header(value).split()) if isinstance(value, str) else ""
    return text if 0 < len(text) <= longest else None
