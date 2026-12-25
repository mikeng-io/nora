"""What earlier portal lines were about, for a turn whose reads of their names fail, on the real
Postgres and portal turn of `test_portal_about`."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nora.domain.asked_about import AboutNamesPartlyReadError
from tests.integration.portal_world import PERSON
from tests.integration.test_portal_about import SAID, _belief, about, stays_private, world
from tests.integration.test_portal_reply import pass_inputs

pytestmark = pytest.mark.integration

__all__ = ["about", "stays_private", "world"]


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
