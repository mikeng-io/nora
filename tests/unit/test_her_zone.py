"""A Nora who lives in Berlin reads and counts days there, also where a clock changes."""

from __future__ import annotations

import argparse
import copy
import pickle
from datetime import UTC, datetime
from pathlib import Path

import pytest

from nora.agent.clock import state_time
from nora.agent.toolkit.interval import parse_interval
from nora.app import cli
from nora.config import load
from nora.domain.mobility import Stay, _windowed_dwell
from nora.domain.time_text import read_time
from nora.domain.zone import HERS, live_in, zone_name
from nora.memory.adapters.tools.intentions import _read_times

HOUR = 3_600_000


@pytest.fixture(autouse=True)
def berlin() -> None:
    live_in("Europe/Berlin")


def at(text: str) -> int:
    return int(datetime.fromisoformat(text).timestamp() * 1000)


def test_a_time_without_an_offset_is_hers_in_winter_and_in_summer() -> None:
    assert read_time("2027-01-05 09:00") == datetime(2027, 1, 5, 8, tzinfo=UTC)
    assert read_time("2027-07-05 09:00") == datetime(2027, 7, 5, 7, tzinfo=UTC)
    assert read_time("2027-07-05 09:00+08:00") == datetime(2027, 7, 5, 1, tzinfo=UTC)
    day = read_time("2027-07-05")
    assert day is not None and day.isoformat() == "2027-07-05T00:00:00+02:00"


@pytest.mark.parametrize(("day", "start", "hours"), [
    ("2027-01-05", "2027-01-05T00:00+01:00", 24),
    ("2027-03-28", "2027-03-28T00:00+01:00", 23),
    ("2027-10-31", "2027-10-31T00:00+02:00", 25),
])
def test_a_day_alone_is_that_day_however_long_it_is(day: str, start: str, hours: int) -> None:
    assert parse_interval(day) == (at(start), at(start) + hours * HOUR)
    assert parse_interval(f"{day}/{day}") == parse_interval(day)


def test_a_reminder_is_kept_in_her_zone() -> None:
    kept = _read_times({"kind": "time", "at": "2027-01-05 09:00"})
    assert kept == {"kind": "time", "at": "2027-01-05T09:00:00+01:00", "zone": "Europe/Berlin"}


def test_a_night_is_one_to_five_by_the_clock_also_after_it_changed() -> None:
    stay = Stay("p", "p", "c", at("2027-03-26T22:00+01:00"), at("2027-03-30T12:00+02:00"),
                0.0, 0.0, 10.0, 5)
    nights = _windowed_dwell([stay], HERS.zone, 1, 5, weekdays_only=False)
    # The night of the change has no two o'clock.
    assert [hours / HOUR for hours in nights.values()] == [4, 3, 4, 4]
    assert list(nights)[-1] == at("2027-03-30T00:00+02:00")


def test_a_copied_time_is_still_in_the_one_zone() -> None:
    told = datetime.now(HERS)
    for made in (copy.deepcopy(told), pickle.loads(pickle.dumps(told))):  # noqa: S301 -- our own
        assert made == told and made.tzinfo is HERS


def test_her_clock_is_in_her_zone_whatever_the_container_was_given(monkeypatch) -> None:
    monkeypatch.setenv("TZ", "Asia/Hong_Kong")
    live_in("Europe/Berlin")
    assert state_time(datetime(2027, 1, 5, 8, tzinfo=UTC).astimezone()) == (
        "Tue 2027-01-05T09:00+01:00 (Europe/Berlin)")


def test_what_starts_with_a_config_lives_where_it_says(example_config_path: Path) -> None:
    text = example_config_path.read_text()
    assert text.count("\n# timezone = ") == 1
    example_config_path.write_text(text.replace(
        "\n# timezone = ", '\ntimezone = "America/New_York"  # '))
    cli._config(argparse.Namespace(config=str(example_config_path)))
    assert zone_name() == "America/New_York"
    cfg = load(example_config_path, require_secrets=False)
    assert cfg.analytics.tz_name == "America/New_York", "the location summaries follow it"


@pytest.mark.parametrize(("given", "lives"), [
    ("Europe/London", "Europe/London"), (None, "Asia/Hong_Kong"),
    ("Nowhere/Else", "Asia/Hong_Kong"),
])
def test_without_the_setting_the_containers_zone_counts(
        example_config_path: Path, monkeypatch, given: str | None, lives: str) -> None:
    monkeypatch.delenv("TZ", raising=False)
    if given:
        monkeypatch.setenv("TZ", given)
    cli._config(argparse.Namespace(config=str(example_config_path)))
    assert zone_name() == lives
