"""The people somebody may see, who is on a room's member list, and how each is drawn."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from nora.domain.managed import OperationRecord
from nora.domain.management import Scope

LookShape = Literal[
    "circle", "squircle", "soft_square", "blob", "pebble", "bean", "hexagon", "wide", "tall",
]
LookEyes = Literal[
    "pupils", "small", "big_pupils", "sparkle", "happy", "calm", "sleepy", "wink", "look_up",
    "tall_pupils",
]
LookMouth = Literal[
    "smile", "smile_open", "grin", "line", "smirk", "cat", "open", "tongue", "teeth", "big_smile",
]


@dataclass(frozen=True)
class Look:
    """How a person chose to be drawn; what they left open is None. `hue` is in degrees."""

    hue: float | None = None
    shape: str | None = None
    eyes: str | None = None
    mouth: str | None = None


@dataclass(frozen=True)
class KnownPerson:
    """One active person; `held` while a change of their identity is not finished."""

    id: str
    name: str
    look: Look | None = None
    held: bool = False


@dataclass(frozen=True)
class ListedPeople:
    """The active people on the member lists of the asked rooms, from one read, and the viewer
    even when on none of them."""

    people: Mapping[str, KnownPerson]
    #: Each room that lists somebody, by the scope the list is kept under.
    lists: Mapping[Scope, frozenset[str]]


class PeopleReads(Protocol):
    """What people's own record holds of member lists."""

    async def listed(self, viewer: str, rooms: Sequence[Scope]) -> ListedPeople:
        """Who is on the member lists of `rooms`, and `viewer`, active people only."""
        ...

    async def list_observed(self, rooms: Sequence[Scope]) -> datetime | None:
        """When every source that keeps the list of `rooms` had last seen it whole, by the oldest
        of them; None when no source ever kept it, or one has not finished a whole one."""
        ...


class LookWrites(Protocol):
    """People's store of looks, each written together with the operation that asked for it."""

    async def choose(self, person_id: str, look: Look, record: OperationRecord) -> OperationRecord:
        """Store `look` as the whole look of `person_id` with `record`, or change nothing when
        an operation of that id is recorded already. Answers what is recorded now."""
        ...
