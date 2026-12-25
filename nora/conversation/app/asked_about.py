"""Ask the owner of each kind of thing a portal message may be about. A kind nobody owns here is a
wiring gap and raises."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import TypeVar

from nora.domain.asked_about import (
    AboutKind,
    AboutNames,
    AboutNamesPartlyReadError,
    AboutReader,
    AboutReference,
    AskedAbout,
)

T = TypeVar("T")


#: How long one owner's names may take: less than the page gives all of them.
NAMES_SECONDS = 2.0


def about_names(
    owners: Mapping[AboutKind, AboutNames], *, seconds: float = NAMES_SECONDS,
) -> AboutNames:
    """The names of whatever a page's lines were asked about, each owner asked once. One that fails
    or takes too long costs only its own."""

    async def _names(
        viewer: str, about: frozenset[AboutReference], room: str | None = None,
    ) -> Mapping[AboutReference, str]:
        asked: dict[AboutNames, set[AboutReference]] = {}
        for ref in about:
            asked.setdefault(_owner(owners, ref.kind), set()).add(ref)
        answers = await asyncio.gather(
            *(asyncio.wait_for(owner(viewer, frozenset(refs), room), seconds)
              for owner, refs in asked.items()),
            return_exceptions=True)
        found: dict[AboutReference, str] = {}
        failed: list[BaseException] = []
        for answer in answers:
            if isinstance(answer, BaseException):
                failed.append(answer)
            else:
                found |= answer
        if failed:
            raise AboutNamesPartlyReadError(found) from failed[0]
        return found

    return _names


def about_reader(owners: Mapping[AboutKind, AboutReader]) -> AboutReader:
    """What the message a turn answers was asked about, from the owner of its kind."""

    async def _read(viewer: str, room: str, about: AboutReference) -> AskedAbout | None:
        return await _owner(owners, about.kind)(viewer, room, about)

    return _read


def _owner(owners: Mapping[AboutKind, T], kind: AboutKind) -> T:
    if (owner := owners.get(kind)) is None:
        raise LookupError(f"no owner reads what a message asks about a {kind}")
    return owner
