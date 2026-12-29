"""An entity that `covers` a note is open to everybody the note is open to, as a `Clearance` decides
it: asked of each of them for every pair of limits made of a few kinds of source."""

from __future__ import annotations

from itertools import combinations, product

import pytest

from nora.domain.acquaintances import Before
from nora.domain.clearance import Clearance
from nora.domain.graph_registration import InputScope, covers
from nora.domain.lineage import (
    ACQUAINTANCE,
    FACE,
    PLAY,
    PRESENCE,
    ROW,
    SOCIAL,
    Lineage,
    LineageEntry,
    message,
    unresolved,
)

HALL, YARD, BEN, PAUL = "signal:hall", "signal:yard", "ben", "paul"
SOURCES = (
    message(HALL), message(YARD), unresolved(HALL), unresolved(None), LineageEntry(PRESENCE, BEN),
    LineageEntry(SOCIAL, BEN), LineageEntry(PLAY, BEN), LineageEntry(FACE, BEN),
    LineageEntry(FACE, BEN, None, (message(HALL),)), LineageEntry(ACQUAINTANCE, PAUL),
    LineageEntry(ACQUAINTANCE, PAUL, YARD),
)
LINEAGES = (Lineage(), *(
    Lineage.of({ROW: some}) for n in (1, 2) for some in combinations(SOURCES, n)))
ROOMS = (None, HALL, YARD)
READERS = [
    Clearance(here, rooms, unit=unit, located=located, before=before)
    for here, rooms in (({HALL}, {HALL}), ({YARD}, {YARD}), ({HALL}, {HALL, YARD}),
                        ({HALL, YARD}, {HALL, YARD}), (set(), set()))
    for here, rooms in ((frozenset(here), frozenset(rooms)),)
    for unit, located, before in product(
        (True, False), (None, (), (frozenset({BEN}),)),
        (Before(), Before(acquaintances=frozenset({PAUL}))))
]


def _open_to(lineage: Lineage, room: str | None) -> frozenset[int]:
    return frozenset(n for n, reader in enumerate(READERS) if reader.permits(
        lineage.to_json(), origin=room, source="entity"))


def _covers(held: Lineage, room: str | None, row: Lineage, its_room: str | None) -> bool:
    return covers(InputScope("external", held), room, InputScope("external", row), its_room)


def test_what_covers_a_note_is_open_to_all_who_may_know_the_note() -> None:
    limits = [*product(LINEAGES, ROOMS)]
    open_to = {one: _open_to(*one) for one in limits}
    used = [(held, row) for held, row in product(limits, limits) if _covers(*held, *row)]
    assert not [(held, row) for held, row in used if not open_to[row] <= open_to[held]]
    assert sum(held != row for held, row in used) > 100, "it is not only the equal one"


@pytest.mark.parametrize("held, row, whether", [
    ("external", "internal", True), ("location", "internal", True), ("internal", "external", False),
    ("location", "external", False),
])
def test_what_may_be_told_to_fewer_covers_nothing_that_is_told_to_more(held, row, whether) -> None:
    said = Lineage.of({ROW: [message(HALL)]})
    assert covers(InputScope(held, said), HALL, InputScope(row, said), HALL) is whether
