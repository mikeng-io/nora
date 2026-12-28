"""The first group of an instance, which the door's tests cannot make: they start with several."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from nora.domain.access_contract import Action, Identity
from nora.domain.registry_rows import RegistryRows, UnitRow
from nora.people.app.registry_edits import decide
from nora.people.app.registry_stage import RegistryAsked, Stage

ASKED = RegistryAsked("op", "add_unit", name="Family")


def _stage(rows: RegistryRows, *, may_grant: bool = True) -> Stage:
    return Stage(rows, frozenset(), "ada", datetime.now(UTC), lambda _: True, {}, {},
                 frozenset(), may_grant=may_grant)


def test_whoever_makes_the_first_group_may_talk_with_her_there_and_in_private():
    made = decide(_stage(RegistryRows(instance="home")), ASKED)
    unit, = made.rows.units
    assert unit.is_primary and unit.name == "Family"
    assert {(one.subject, one.action, one.resource) for one in made.add} == {
        (Identity("ada"), action, made.place)
        for action in (Action.SPEAK, Action.VIEW, Action.DIRECT)}


@pytest.mark.parametrize(("units", "may_grant"), [
    (frozenset({UnitRow("first", "First", is_primary=True)}), True), (frozenset(), False)])
def test_no_other_group_and_nobody_who_may_not_grant_gives_that(units, may_grant):
    rows = replace(RegistryRows(instance="home"), units=units)
    made = decide(_stage(rows, may_grant=may_grant), ASKED)
    assert made.add == ()
    assert [unit.is_primary for unit in made.rows.units - units] == [not units]
