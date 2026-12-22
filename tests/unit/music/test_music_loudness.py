"""How loud a song is in each band, and what a change to a list sets going."""

from __future__ import annotations

from datetime import UTC, datetime

from nora.music.domain.model import BANDS, RATE, effects, heard, levels
from nora.music.domain.rules import Found, GroupMusic, Song

START = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
PER_SECOND = 100


def _song(entry: str, track: str, added_by: str | None = "mei") -> Song:
    return Song(entry, Found(track, track, None, 200), added_by)


def _band(level: float, seconds: int) -> list[float]:
    return [level] * (PER_SECOND * seconds)


def test_each_band_is_measured_against_its_own_loud_moments() -> None:
    loud, quiet = 1.0, 0.01
    power = [_band(loud, 1) + _band(quiet, 1) if b == 0 else _band(quiet, 1) + _band(loud, 1)
             for b in range(len(BANDS))]
    out = levels(power, PER_SECOND)
    n, frames = len(BANDS), len(out) // len(BANDS)
    assert frames == 2 * RATE
    assert [out[f * n] for f in (0, frames - 1)] == [255, 25]
    assert [out[f * n + 7] for f in (0, frames - 1)] == [25, 255]


def test_a_band_far_below_hearing_stays_at_nothing_beside_one_that_is_heard() -> None:
    power = [_band(1e-12, 1)] + [_band(0.5, 1)] * (len(BANDS) - 1)
    out = levels(power, PER_SECOND)
    assert set(out[0::len(BANDS)]) == {0}
    assert set(out[1::len(BANDS)]) == {255}


def test_going_past_a_song_plays_it_releases_its_sound_and_wants_the_next_two() -> None:
    before = (GroupMusic().add(_song("e1", "s1"), START).add(_song("e2", "s2"), START)
              .add(_song("e3", "s3"), START))
    after = before.go_past("e1", START)
    seen = effects(before, after)
    assert [s.id for s in seen.played] == ["e1"]
    assert (seen.wanted, seen.released, seen.seed) == (("s2", "s3"), frozenset({"s1"}), None)


def test_the_last_song_with_nothing_after_it_asks_for_a_pick_after_itself() -> None:
    before = GroupMusic().add(_song("e1", "s1"), START)
    seen = effects(before, before)
    assert (seen.played, seen.wanted, seen.released, seen.seed) == ((), ("s1",), frozenset(), "e1")


def test_a_song_still_listed_twice_keeps_its_sound_when_one_entry_is_removed() -> None:
    before = (GroupMusic().add(_song("e1", "s1"), START).add(_song("e2", "s2"), START)
              .add(_song("e3", "s2"), START))
    assert effects(before, before.remove("e2")).released == frozenset()


def test_a_song_is_heard_from_its_first_sound_to_its_last_whatever_lies_inside() -> None:
    def part(level: float, seconds: int) -> list[float]:
        return [level**2] * (PER_SECOND * seconds)

    power = (part(0, 2) + part(1, 1) + part(0, 3) + part(0.02, 1) + part(0, 1)
             + part(0.001, 1) + part(0, 1))
    assert heard(power, PER_SECOND) == (2.0, 7.0)
    assert heard(part(0, 3), PER_SECOND) == (0.0, 3.0)
