"""`policy.toml`'s `[units]` — instance > unit > room.

The structure half of the hierarchy: the units under the one instance, and unique
room names within a unit. Every id below is a placeholder.
"""

from __future__ import annotations

import pytest

from nora.domain.resource_registry import INSTANCE, unit_address
from nora.policy import PolicyError, load_policy

_ROOMS = """
default = "deny"

[[conversations]]
platform = "signal"
id = "sig-alpha"
label = "Alpha on Signal"
persons = "*"
unit = "alpha"

[[conversations]]
platform = "discord"
id = "100000000000000001/100000000000000002"
label = "Alpha on Discord"
persons = "*"
unit = "alpha"

[[conversations]]
platform = "signal"
id = "sig-beta"
label = "Beta on Signal"
persons = "*"
unit = "beta"

[[conversations]]
platform = "signal"
id = "sig-gamma"
also_ids = ["sig-gamma-old"]
label = "Gamma on Signal"
persons = "*"
unit = "gamma"
"""

_UNITS = """
[units.alpha]

[units.beta]

[units.gamma]
"""


def _load(tmp_path, body: str):
    path = tmp_path / "policy.toml"
    path.write_text(body)
    return load_policy(path)


def test_every_unit_is_in_the_one_instance(tmp_path):
    policy = _load(tmp_path, _ROOMS + _UNITS)
    assert policy.declared_units == {"alpha", "beta", "gamma"}
    assert policy.units() == ("alpha", "beta", "gamma")
    assert {policy.registry.lookup(unit_address(unit)).parent for unit in policy.units()} == {
        INSTANCE}
    assert policy.registry.lookup(unit_address("nobody")) is None


def test_without_a_units_table_a_unit_is_where_a_room_names_it(tmp_path):
    policy = _load(tmp_path, _ROOMS)
    assert policy.declared_units is None
    assert policy.units() == ("alpha", "beta", "gamma")
    assert policy.registry.lookup(unit_address("alpha")).parent == INSTANCE


def test_a_room_in_an_undeclared_unit_refuses_to_start_once_units_exist(tmp_path):
    partial = '\n[units.alpha]\n[units.beta]\n'
    with pytest.raises(PolicyError, match=r"declares \[units\] but not \['gamma'\]"):
        _load(tmp_path, _ROOMS + partial)


def test_a_declared_unit_may_have_no_rooms(tmp_path):
    policy = _load(tmp_path, _ROOMS + _UNITS + "\n[units.delta]\n")
    assert policy.registry.lookup(unit_address("delta")).parent == INSTANCE
    assert "delta" not in policy.units()


def test_a_key_that_is_gone_is_read_over_with_one_warning(tmp_path, caplog):
    """A file written while units were sorted into workspaces loads as it is."""
    older = _UNITS.replace("[units.alpha]\n", '[units.alpha]\nworkspace = "one"\n').replace(
        "[units.gamma]\n", '[units.gamma]\nworkspace = "two words"\n')
    assert _load(tmp_path, _ROOMS + older) == _load(tmp_path, _ROOMS + _UNITS)
    warning, = (record.getMessage() for record in caplog.records)
    assert warning == ("policy.toml holds keys that do nothing and can be taken out: "
                       "units.alpha.workspace, units.gamma.workspace")


@pytest.mark.parametrize("units", ["", _UNITS], ids=["no-units", "with-units"])
def test_two_labelled_signal_rooms_in_one_unit_load(tmp_path, units):
    """Distinct room names address two Signal rooms in either policy form."""
    second = """
[[conversations]]
platform = "signal"
id = "sig-alpha-2"
label = "Alpha's second Signal room"
persons = "*"
unit = "alpha"
"""
    policy = _load(tmp_path, _ROOMS + second + units)
    rooms = [c for c in policy.conversations if c.unit == "alpha" and c.platform == "signal"]
    assert [(c.primary_id, c.label) for c in rooms] == [
        ("sig-alpha", "Alpha on Signal"),
        ("sig-alpha-2", "Alpha's second Signal room"),
    ]
    assert all(policy.conversation("signal", c.primary_id) is c for c in rooms)


def test_rooms_on_one_platform_across_units_are_allowed(tmp_path):
    """Rooms on one network may also belong to different units."""
    policy = _load(tmp_path, _ROOMS + _UNITS)
    signal_units = sorted(c.unit for c in policy.conversations if c.platform == "signal")
    assert signal_units == ["alpha", "beta", "gamma"]


@pytest.mark.parametrize("units", ["", _UNITS], ids=["no-units", "with-units"])
def test_duplicate_room_names_are_refused_after_case_and_spacing_fold(tmp_path, units):
    body = _ROOMS.replace('label = "Alpha on Discord"', 'label = " alpha  ON Signal "')
    with pytest.raises(PolicyError, match="duplicate room names") as exc:
        _load(tmp_path, body + units)
    assert "Alpha on Signal" in str(exc.value)
    assert " alpha  ON Signal " in str(exc.value)
    assert "signal:" in str(exc.value) and "discord:" in str(exc.value)


@pytest.mark.parametrize("units", ["", _UNITS], ids=["no-units", "with-units"])
def test_a_network_name_cannot_label_another_networks_room(tmp_path, units):
    body = _ROOMS.replace('label = "Alpha on Discord"', 'label = " sIgNaL "')
    with pytest.raises(PolicyError, match="reserved network name") as exc:
        _load(tmp_path, body + units)
    assert " sIgNaL " in str(exc.value)
    assert "Alpha on Signal" in str(exc.value)


@pytest.mark.parametrize("units", ["", _UNITS], ids=["no-units", "with-units"])
def test_a_network_name_cannot_hide_a_second_room_on_that_network(tmp_path, units):
    body = _ROOMS.replace('label = "Alpha on Signal"', 'label = "Signal"')
    body = body.replace('platform = "discord"', 'platform = "signal"')
    with pytest.raises(PolicyError, match="reserved network name") as exc:
        _load(tmp_path, body + units)
    assert "Signal" in str(exc.value)
    assert "Alpha on Discord" in str(exc.value)


@pytest.mark.parametrize("units", ["", _UNITS], ids=["no-units", "with-units"])
def test_a_network_name_can_label_its_own_networks_only_room(tmp_path, units):
    body = _ROOMS.replace('label = "Alpha on Signal"', 'label = "Signal"')
    assert len(_load(tmp_path, body + units).conversations) == 4


@pytest.mark.parametrize("units", ["", _UNITS], ids=["no-units", "with-units"])
def test_room_names_may_repeat_in_different_units(tmp_path, units):
    body = _ROOMS.replace('label = "Beta on Signal"', 'label = "Alpha on Signal"')
    assert len(_load(tmp_path, body + units).conversations) == 4


@pytest.mark.parametrize("units", ["", _UNITS], ids=["no-units", "with-units"])
def test_a_missing_room_label_still_refuses_to_start(tmp_path, units):
    body = _ROOMS.replace('label = "Alpha on Signal"\n', "")
    with pytest.raises(PolicyError, match="has no label"):
        _load(tmp_path, body + units)
