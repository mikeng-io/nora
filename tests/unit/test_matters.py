"""Matters: which situations are, which day one ends on, and which notes are one of them."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from nora.memory.app.matters import (
    MatterToJoin,
    find_joins,
    groups_of,
    render_joins,
    render_matters_to_join,
)
from nora.memory.domain.matters import (
    is_matter,
    is_over,
    last_day,
    named,
    same_company,
    sounds_alike,
    stated_sort,
    worn,
)

NOW = datetime(2026, 12, 20, 4, tzinfo=UTC)
ZONE = ZoneInfo("Asia/Hong_Kong")
AHEAD, PAST = NOW + timedelta(days=1), NOW - timedelta(days=1)


def _matter(id_: str, *, people=("ann",), rooms=("group",), direct=(), parts=0) -> MatterToJoin:
    return MatterToJoin(id_, "plan", id_.title(), f"About {id_}", AHEAD, frozenset(people),
                        frozenset(rooms), frozenset(direct), parts)


@pytest.mark.parametrize(("sort", "begins", "ends", "held", "matter"), [
    ("plan", None, None, False, True), ("question", None, None, False, True),
    ("ongoing", None, None, False, True), ("noticed", AHEAD, AHEAD, True, False),
    (None, None, None, False, False), (None, PAST, None, False, False),
    (None, AHEAD, None, False, True), (None, PAST, AHEAD, False, True),
    (None, None, None, True, True),
])
def test_a_situation_is_a_matter_by_its_sort_and_without_one_by_what_is_ahead(
    sort, begins, ends, held, matter,
):
    assert is_matter(sort, begins, ends, NOW, held=held) is matter


@pytest.mark.parametrize(("sort", "ends", "silent", "held", "over"), [
    ("plan", PAST, 1, True, True), ("plan", AHEAD, 90, False, False),
    ("ongoing", PAST, 1, False, True), ("question", None, 31, False, True),
    ("plan", None, 31, False, True), ("question", None, 29, False, False),
    ("question", None, 31, True, False), ("ongoing", None, 400, False, False),
    (None, None, 400, False, False),
])
def test_a_matter_is_over_when_its_time_passed_or_when_nothing_was_said_of_it_for_a_month(
    sort, ends, silent, held, over,
):
    assert is_over(sort, None, ends, NOW - timedelta(days=silent), NOW, held=held) is over


@pytest.mark.parametrize(("sort", "begins", "said", "held", "over"), [
    ("plan", "2026-12-19T20:00+08:00", "2026-12-18T12:00+08:00", False, True),
    ("plan", "2026-12-20T09:00+08:00", "2026-12-18T12:00+08:00", False, False),
    ("plan", "2026-12-19T20:00+08:00", "2026-12-20T09:00+08:00", False, False),
    ("plan", "2026-12-19T20:00+08:00", "2026-12-18T12:00+08:00", True, False),
    ("ongoing", "2026-12-19T20:00+08:00", "2026-12-18T12:00+08:00", False, False),
], ids=["its day has passed", "its day goes on", "spoken of since", "a step is open", "a move"])
def test_a_plan_that_says_no_end_is_over_after_its_day_unless_it_was_spoken_of_since(
    sort, begins, said, held, over,
):
    begins, said = datetime.fromisoformat(begins), datetime.fromisoformat(said)
    assert is_over(sort, begins, None, said, NOW, held=held) is over


@pytest.mark.parametrize(("one", "other", "alike"), [
    ("聖誕聚會安排未定", "聖誕聚會 12/27 入名安排", True),
    ("聖誕聚會安排未定", "熱水爐星期二維修", False),
    ("Print night at the studio", "The studio needs a date for print night", True),
    ("Release 8.0.3 waits for approval", "Dinner on Saturday", False),
    ("Dinner", "Dinner", False), ("", "", False),
])
def test_two_names_sound_alike_when_they_share_enough_of_their_words(one, other, alike):
    mine, theirs = named(one, ""), named(other, "")
    assert sounds_alike(mine, theirs) is alike and sounds_alike(theirs, mine) is alike


def test_other_words_for_a_matter_are_found_in_its_note_and_worn_ones_do_not_count():
    party = named("聖誕聚會安排未定", "大家想聖誕節一齊食飯，日子同地點未定。")
    meal = named("聖誕食飯", "有人問邊日得閒。")
    assert not sounds_alike(meal, named("聖誕聚會安排未定", ""))
    assert sounds_alike(meal, party) and sounds_alike(party, meal)
    others = [named(f"{what}安排未定", "") for what in ("燒烤", "搬屋", "行山", "維修", "旅行")]
    assert sounds_alike(others[0], others[1])
    assert not sounds_alike(others[0], others[1], worn(others))


def test_a_word_outside_the_list_is_no_sort():
    assert [stated_sort(w) for w in (" Plan ", "event", "", None, 3)] == ["plan", *[None] * 4]


def test_what_ends_at_midnight_ends_with_the_day_before():
    def day(at: str) -> str:
        begins, ends = last_day(datetime.fromisoformat(at), ZONE)
        assert ends - begins == timedelta(days=1)
        return begins.date().isoformat()

    assert day("2026-12-27T00:00+08:00") == "2026-12-26"
    assert day("2026-12-26T16:30+00:00") == "2026-12-27"


def test_two_plans_share_company_by_a_person_or_by_the_room_when_one_names_nobody():
    assert same_company(["ann"], "a", ["ann", "ben"], "b")
    assert not same_company(["ann"], "a", ["ben"], "a")
    assert same_company([], "a", ["ben"], "a") and not same_company([None], "a", ["ben"], "b")


def test_an_answer_makes_groups_one_step_deep_of_the_notes_it_was_shown():
    held = [_matter("dinner"), _matter("names"), _matter("bill"), _matter("trip"),
            _matter("private", rooms=("direct",), direct=("direct",))]
    found = groups_of("u", held, [
        {"main": 1, "parts": [2, 2, 1, 9, "x"]}, {"main": 2, "parts": [3]},
        {"main": 4, "parts": []}, {"main": 5, "parts": [4]}, {"main": 3}, {"main": 9, "parts": [3]},
    ])
    assert [(g.main.id, [p.id for p in g.parts]) for g in found] == [("dinner", ["names"])]


def test_a_matter_that_has_parts_is_never_made_a_part_of_another():
    held = [_matter("soup"), _matter("dinner", parts=12), _matter("release", parts=2)]
    assert 'parts="12"' in render_matters_to_join(held, ZONE)
    [found] = groups_of("u", held, [{"main": 1, "parts": [2, 3]}])
    assert (found.main.id, [p.id for p in found.parts]) == ("dinner", ["soup"])


def test_people_are_told_apart_by_numbers_and_never_by_their_ids():
    text = render_matters_to_join(
        [_matter("dinner", people=("person-ann", "person-ben")),
         _matter("names", people=("person-ben",))], ZONE)
    assert 'people="1 2"' in text and 'people="2"' in text and "person-" not in text
    assert 'until="2026-12-21 Mon"' in text


async def test_an_answer_nobody_can_read_joins_nothing_and_says_so():
    class Held:
        async def standing_alone(self, at):
            return {"u": [_matter("dinner"), _matter("names")], "alone": [_matter("trip")]}

    async def run(content: str, finish: str = "stop"):
        async def complete(*, system, prompt):
            return SimpleNamespace(content=content, finish_reason=finish, input_tokens=5,
                                   output_tokens=2)
        return await find_joins(
            Held(), SimpleNamespace(complete=complete), NOW, ZONE, per_minute=60)

    good = json.dumps({"groups": [{"main": 1, "parts": [2]}]})
    found = await run(good)
    assert (found.calls, found.failed_calls, len(found.groups)) == (1, 0, 1)
    assert "would hang 1 under 1" in "\n".join(render_joins(found))
    assert "Dinner" not in "\n".join(render_joins(found))
    for bad in (await run("nothing"), await run(good, "length")):
        assert (bad.failed_calls, bad.groups) == (1, [])
