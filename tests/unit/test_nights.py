"""Which home somebody has left, by where they spend their nights."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nora.analytics.rollup import MobilityRollup
from nora.domain.mobility import LabelResult, Stay, _windowed_dwell
from nora.domain.nights import nights_at, without_left_homes
from nora.testing.mobility import FakeMobilityStore
from tests.unit.test_place_identity import CFG, HOME_A, HOME_B

TZ = "Asia/Hong_Kong"
NOON = datetime(2026, 11, 28, 12, tzinfo=ZoneInfo(TZ))
HOME = LabelResult("home", 0.5, 1)


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _night(ago: int, start: float = -2, end: float = 7) -> Stay:
    """A stay around the night that was `ago` nights before the newest, by hours of its day."""
    day = NOON.replace(hour=0) - timedelta(days=ago)
    return Stay(subject_id="s", person_id="s", circle_id="c1", lat=0.0, lng=0.0, radius_m=30.0,
                started_ts=_ms(day + timedelta(hours=start)),
                ended_ts=_ms(day + timedelta(hours=end)), fix_count=9)


@pytest.mark.parametrize(("stay", "nights"), [
    (_night(0), {0}), (_night(3, 0, 40), {2, 3}), (_night(1, 0, 2.9), set()),
    (_night(1, 9, 20), set()), (_night(14), set())])
def test_a_night_is_spent_where_most_of_its_hours_were(stay: Stay, nights: set[int]) -> None:
    assert nights_at([stay], now_ms=_ms(NOON), tz_name=TZ) == nights


@pytest.mark.parametrize(("old", "new", "kinds"), [
    # Left two weeks ago for a home they sleep at.
    ([14, 15, 16], [0, 1, 2], ("unlabeled", "home")),
    # One night there within two weeks, and it is still a home.
    ([13, 15, 16], [0, 1, 2], ("home", "home")),
    # Two nights elsewhere are a visit, and three long ago say nothing of this week.
    ([14, 15, 16], [0, 1], ("home", "home")),
    ([14, 15, 16], [7, 8, 9], ("home", "home")),
    # Nobody was seen at night at all: nothing is unlearned from that.
    ([], [], ("home", "home")),
])
def test_a_home_gives_way_once_they_sleep_at_another(
    old: list[int], new: list[int], kinds: tuple[str, str],
) -> None:
    found = without_left_homes(
        {"old": HOME, "new": HOME, "gym": LabelResult("unlabeled", 0.0, None)},
        {"old": [_night(n) for n in old], "new": [_night(n) for n in new], "gym": []},
        now_ms=_ms(NOON), tz_name=TZ)
    assert (found["old"].kind, found["new"].kind) == kinds


async def test_the_rollup_calls_only_the_new_home_a_home_after_a_move() -> None:
    store, fixes = FakeMobilityStore(), 0
    rollup = MobilityRollup(store=store, config=CFG)
    for spot, nights in ((HOME_A, range(24, 16, -1)), (HOME_B, range(8, -1, -1))):
        for ago in nights:
            for step in range(12):
                at = _ms(NOON.replace(hour=0) - timedelta(days=ago)) + step * 2_700_000
                fixes += 1
                await store._seed_fix_for_test(
                    id=fixes, person_id="s", ts=at, lat=spot[0], lng=spot[1], accuracy_m=40.0,
                    wire_state="live", recorded_at=at)
        now = _ms(NOON - timedelta(days=nights[-1]))
        await store._seed_poll_for_test(at_ms=now)
        await rollup.run_once(subject_id="s", person_ids=["s"], circle_id="c1", through_ms=now)
        kinds = {round(p.lat, 3): p.kind for p in await store.places_for_subject(subject_id="s")}
        assert kinds[round(spot[0], 3)] == "home"
    assert kinds == {round(HOME_A[0], 3): "unlabeled", round(HOME_B[0], 3): "home"}


def test_a_night_is_one_to_five_by_the_clock_also_after_it_changed() -> None:
    def at(text: str) -> int:
        return int(datetime.fromisoformat(text).timestamp() * 1000)

    stay = Stay("p", "p", "c", at("2027-03-26T22:00+01:00"), at("2027-03-30T12:00+02:00"),
                0.0, 0.0, 10.0, 5)
    nights = _windowed_dwell([stay], ZoneInfo("Europe/Berlin"), 1, 5, weekdays_only=False)
    # The night of the change has no two o'clock.
    assert [held / 3_600_000 for held in nights.values()] == [4, 3, 4, 4]
    assert list(nights)[-1] == at("2027-03-30T00:00+02:00")
