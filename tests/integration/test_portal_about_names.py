"""A portal message about a person or a place, and the names of earlier lines whose reads fail, on
the real Postgres, door and portal turn of `test_portal_about`."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nora.domain.asked_about import AboutNamesPartlyReadError
from tests.integration.portal_world import GROUP, PERSON, UNIT
from tests.integration.test_portal_about import (
    AFFILIATE,
    AWAY,
    GONE,
    HIDDEN,
    OPEN,
    SAID,
    UNAVAILABLE,
    _belief,
    _block,
    _head,
    about,
    stays_private,
    world,
)
from tests.integration.test_portal_reply import pass_inputs

pytestmark = pytest.mark.integration

__all__ = ["about", "stays_private", "world"]


@pytest.mark.parametrize("room,unit,shown", [(GROUP, UNIT, True), (AWAY, AFFILIATE, False)])
@pytest.mark.parametrize("kind", ["person", "place"])
async def test_a_person_and_a_place_are_told_to_nora_in_the_primary_unit_alone(
    about, kind, room, unit, shown,
):
    await about.member(PERSON, room, "Ada")
    await about.member("person-cleo", room, "Cleo Quayside")
    key = "person-cleo" if kind == "person" else await about.place("Cleo Quayside", unit)

    await about.send({"kind": kind, "id": key})
    name, prompt = await about.name(), await about.prompt()

    assert name == "Cleo Quayside"
    if shown:
        assert f'<asked_about kind="{kind}" record="{key}"' in _block(prompt)
        assert "Cleo Quayside" in _block(prompt)
    else:
        assert _head(prompt).startswith(UNAVAILABLE.format(kind)) and "Quayside" not in prompt


@pytest.mark.parametrize("room", [HIDDEN, OPEN, "held"])
async def test_a_person_the_reader_may_not_see_now_is_named_to_nobody(about, room):
    """Listed only where the reader is not, or while a change of their identity is open."""
    await about.member("person-cleo", GROUP if room == "held" else room, "Cleo Quayside")
    if room == "held":
        await about.listed[1].hold_identity(person_id="person-cleo", operation_id="op-hold")

    await about.send({"kind": "person", "id": "person-cleo"})
    assert await about.name() is None and "Quayside" not in (prompt := await about.prompt())
    assert _head(prompt).startswith(UNAVAILABLE.format("person")) and GONE in _head(prompt)


@pytest.mark.parametrize("name,shown", [
    ("Quayside hall", "Quayside hall"), ("Screened hall", None),
    ("Hall 22.41234, 114.12345", "Hall [location withheld]")])
async def test_a_places_name_is_released_as_any_other_text(about, name, shown):
    await about.member(PERSON, GROUP, "Ada")

    await about.send({"kind": "place", "id": await about.place(name, UNIT)})

    assert await about.name() == shown


async def test_earlier_names_that_cannot_be_read_leave_the_kind(about):
    await about.send({"kind": "row", "id": await _belief(about)})
    await about.send(text="Fixture move it")

    about.topology.down = True
    ctx, _ = await pass_inputs(about.world, asked_about=about.reader)

    assert [row.about for row in ctx.transcript] == ["row", None]


async def test_one_kind_of_earlier_name_that_cannot_be_read_leaves_the_others(about, caplog):
    await about.send({"kind": "row", "id": await _belief(about)})
    await about.send({"kind": "place", "id": "place:0123456789ab"})
    await about.send(text="Fixture move it")

    async def names(viewer, refs, room):
        rows = frozenset(ref for ref in refs if ref.kind == "row")
        found = await about.reader.names(PERSON, rows, room)
        raise AboutNamesPartlyReadError(found) from ConnectionError("away")

    ctx, _ = await pass_inputs(about.world, asked_about=replace(about.reader, names=names))

    assert [row.about for row in ctx.transcript] == [f"row: {SAID}", "place", None]
    assert "asked-about names failed (ConnectionError)" in caplog.text
