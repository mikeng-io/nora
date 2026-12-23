"""Ask the owner of each kind of thing a portal message may be about. A kind nobody owns here is a
wiring gap and raises; a person and a place have no owner that can be asked yet."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import TypeVar

from nora.domain.asked_about import (
    AboutKind,
    AboutNames,
    AboutReader,
    AboutReference,
    AskedAbout,
)

T = TypeVar("T")

#: Taken and kept, but not resolved: who may see whom, and saved places, have no read to ask.
NOT_READ_YET: frozenset[AboutKind] = frozenset({"person", "place"})


def about_names(owners: Mapping[AboutKind, AboutNames]) -> AboutNames:
    """The names of whatever a page's lines were asked about, each owner asked once."""

    async def _names(
        viewer: str, about: frozenset[AboutReference], room: str | None = None,
    ) -> Mapping[AboutReference, str]:
        asked: dict[AboutNames, set[AboutReference]] = {}
        for ref in about:
            if ref.kind not in NOT_READ_YET:
                asked.setdefault(_owner(owners, ref.kind), set()).add(ref)
        found = await asyncio.gather(
            *(owner(viewer, frozenset(refs), room) for owner, refs in asked.items()))
        return {ref: name for names in found for ref, name in names.items()}

    return _names


def about_reader(owners: Mapping[AboutKind, AboutReader]) -> AboutReader:
    """What the message a turn answers was asked about, from the owner of its kind."""

    async def _read(viewer: str, room: str, about: AboutReference) -> AskedAbout | None:
        if about.kind in NOT_READ_YET:
            return AskedAbout(missing="nothing_to_read")
        return await _owner(owners, about.kind)(viewer, room, about)

    return _read


def _owner(owners: Mapping[AboutKind, T], kind: AboutKind) -> T:
    if (owner := owners.get(kind)) is None:
        raise LookupError(f"no owner reads what a message asks about a {kind}")
    return owner
