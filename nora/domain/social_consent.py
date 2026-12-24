"""Whose social items may not be read now, asked of the live choice of each person."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Collection

log = logging.getLogger("nora.domain.social_consent")

#: Who of some posters turned social reading off; raises when that cannot be read.
SocialOff = Callable[[Collection[str]], Awaitable[Collection[str]]]


async def who_is_off(social_off: SocialOff, posters: Collection[str]) -> tuple[set[str], set[str]]:
    """Which of `posters` turned social reading off, and which nobody can answer for now: one
    whose choice cannot be read never settles it for the others."""
    off: set[str] = set()
    unknown: set[str] = set()
    for poster in sorted(posters):
        try:
            off.update(await social_off((poster,)))
        except Exception as exc:  # noqa: BLE001 - the message may name the person
            log.warning("a poster's choice was not read: %s", type(exc).__name__)
            unknown.add(poster)
    return off, unknown


async def withheld(social_off: SocialOff, posters: Collection[str]) -> frozenset[str]:
    """The posters a read leaves out: off, or not known. Raises when nobody is known, so an
    outage never reads as nothing posted. Only for showing less: what deletes, learns or settles
    something asks `known_off`."""
    off, unknown = await who_is_off(social_off, posters)
    if posters and unknown == set(posters):
        raise RuntimeError("no poster's choice could be read")
    return frozenset(off | unknown)


async def known_off(social_off: SocialOff, posters: Collection[str]) -> frozenset[str]:
    """The posters who turned it off. Raises when anybody's choice is unknown: a part taken for
    the whole would undo what the missing posts still support."""
    off, unknown = await who_is_off(social_off, posters)
    if unknown:
        raise RuntimeError("a poster's choice could not be read")
    return frozenset(off)
