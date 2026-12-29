"""A claim's title, summary, attribute and value: optional beside the content, never its price."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from nora.memory.domain.admission_proposals import CreateClaim, NamedEntity, Revise
from nora.memory.domain.attributes import ATTRIBUTES, CORE, OTHER
from nora.memory.domain.claim_parts import unknown_attribute
from nora.memory.domain.events import MAX_PLACES
from nora.memory.domain.graph_operations import WAKE_OPERATIONS, parse_graph_operation
from tests.infra.test_pass_leftovers import CONTEXT

WAKE = replace(CONTEXT, occasion="wake", writer="reflection")
NOTE = "Generated note, long and careful."


def _parsed(**fields):
    raw = {"op": "create_claim", "part": "fact", "content": NOTE, "citations": ["seen"],
           "reasoning": "told", "confidence": "high", **fields}
    return parse_graph_operation(raw, WAKE, WAKE_OPERATIONS, {})


@pytest.mark.parametrize("fields,kept", [
    ({}, (None, None, None, None)),
    ({"title": "  Works at\n a bakery ", "summary": "Bakes on weekdays.", "attribute": "work",
      "value": "A bakery"}, ("Works at a bakery", "Bakes on weekdays.", "work", "A bakery")),
    ({"title": "Release 8.0.3", "summary": "Built, not installed.", "attribute": "Status",
      "value": "Installing"}, ("Release 8.0.3", "Built, not installed.", "status", "Installing")),
    ({"title": "n" * 61, "summary": "s" * 281}, (None, None, None, None)),
    ({"title": 7, "summary": [], "attribute": "work", "value": " "}, (None, None, None, None)),
    ({"title": "Shoes", "attribute": "shoe size", "value": "42"}, ("Shoes", None, "other", "42")),
    ({"title": "Works", "attribute": "work"}, ("Works", None, None, None)),
    ({"part": "trait", "title": "Early riser", "attribute": "other", "value": "Early"},
     ("Early riser", None, None, None)),
], ids=["none given", "a person's", "a project's", "too long", "wrong types",
        "a word the vocabulary lacks", "no value", "a trait has no attribute"])
def test_a_part_that_does_not_fit_is_left_out_and_its_claim_is_kept(fields, kept):
    claim = _parsed(**fields)
    assert isinstance(claim, CreateClaim) and claim.content == NOTE
    assert (claim.title, claim.summary, claim.attribute, claim.value) == kept


@pytest.mark.parametrize("word,persons,projects", [
    ("alias", "Kit", "Heron"),
    ("location", "Near the harbour", "The client's office"),
    ("role", "Keeps the goal", "The version clients get"),
    ("date", "Wedding on 3 May", "14 January"),
    ("status", "On parental leave", "Waiting for approval"),
    ("constraint", "No meat", "Only after the client agrees"),
    ("instruction", "No reminders before nine", "Report on Fridays, in English"),
])
def test_each_core_word_says_something_of_a_person_and_of_a_project(word, persons, projects):
    assert word in CORE
    for value in (persons, projects):
        claim = _parsed(title="Generated", attribute=word, value=value)
        assert (claim.attribute, claim.value) == (word, value)


def test_only_a_word_the_vocabulary_lacks_is_counted_as_unknown():
    words = ("shoe size", " Status ", "other", "", None, 7)
    assert [unknown_attribute({"attribute": word}) for word in words] == [
        True, False, False, False, False, False]


@pytest.mark.parametrize("said, kept", [
    ("Cedar Hall", []), ([None, "Cedar Hall", {}], []), ([{"what": "place"}], []),
    ([{"what": "person", "name": "Paul"}, {"name": "tea"}], []),
    ([{"what": "subject", "name": "n" * 81}], []),
    ([{"what": "subject", "name": " the\n logo ", "aliases": "標誌", "same_as": 7}],
     [NamedEntity("the logo")]),
    ([{"what": "game", "name": "go", "aliases": ["圍棋", 3, "", "圍棋", "baduk"], "same_as": "e"}],
     [NamedEntity("go", ("圍棋", "baduk"), "e")]),
])
def test_a_named_thing_that_does_not_fit_is_left_out_and_its_claim_is_kept(said, kept):
    claim = _parsed(entities=said)
    assert isinstance(claim, CreateClaim) and [*claim.entities] == kept


@pytest.mark.parametrize("entities, places, named", [
    ([], [{"name": "Cedar Hall", "same_as": "e"}], [NamedEntity("Cedar Hall", same_as="e")]),
    ([], [{"name": "Cedar Hall"}, {"name": "", "same_as": "e"}, {"name": "x", "same_as": 7}], []),
    ([{"what": "place", "name": "Cedar hall"}], [{"name": " cedar  HALL", "same_as": "e"}],
     [NamedEntity("Cedar hall", same_as="e")]),
    ([{"what": "place", "name": "The hall", "aliases": ["Cedar Hall"], "same_as": "f"}],
     [{"name": "Cedar Hall", "same_as": "e"}], [NamedEntity("The hall", ("Cedar Hall",), "f")]),
    ([{"what": "game", "name": "go"}], [{"name": "Cedar Hall", "same_as": "e"}],
     [NamedEntity("go"), NamedEntity("Cedar Hall", same_as="e")]),
])
def test_a_place_may_carry_the_id_and_is_one_with_the_entry_of_its_name(entities, places, named):
    claim = _parsed(part="situation", entities=entities, places=places)
    assert isinstance(claim, CreateClaim) and [*claim.entities] == named
    assert claim.replace_entities is bool(entities), "a place alone sets no list anew"


@pytest.mark.parametrize("part, said, sets", [
    ("fact", [{"what": "game", "name": "go"}], True), ("fact", [], False), ("fact", None, False),
    ("fact", [{"what": "game"}], False), ("lesson", [{"what": "game", "name": "go"}], False),
])
def test_only_a_list_that_names_something_sets_anew_what_a_claim_is_about(part, said, sets):
    claim = _parsed(part=part, entities=said)
    assert isinstance(claim, CreateClaim) and claim.replace_entities is sets
    assert bool(claim.entities) is sets


def test_no_more_places_are_joined_than_a_plan_has():
    places = [{"name": f"Hall {n}", "same_as": f"e{n}"} for n in range(MAX_PLACES + 2)]
    claim = _parsed(part="situation", entities=[], places=places)
    assert isinstance(claim, CreateClaim)
    assert len(claim.places) == len(claim.entities) == MAX_PLACES


def test_only_a_situation_has_places():
    claim = _parsed(part="fact", entities=[], places=[{"name": "Cedar Hall", "same_as": "e"}])
    assert isinstance(claim, CreateClaim) and claim.entities == ()


def test_a_lesson_is_given_no_part_people_would_read():
    lesson = _parsed(part="lesson", title="Be brief", summary="Short answers.")
    assert (lesson.title, lesson.summary) == (None, None)


def test_a_revision_without_parts_does_not_keep_the_old_ones():
    revised = _parsed(op="revise", base="claim:old")
    assert isinstance(revised, Revise)
    assert (revised.replacement.title, revised.replacement.summary) == (None, None)


@pytest.mark.parametrize("language", ["en", "zh-Hant", "zh-Hans"])
def test_the_page_has_a_label_for_every_word_of_the_vocabulary(language):
    labels = (Path(__file__).parents[2] / "portal/src/i18n" / f"{language}.ts").read_text("utf-8")
    assert [word for word in ATTRIBUTES if word != OTHER
            and f'"you.attribute.{word}": ' not in labels] == []


@pytest.mark.parametrize("given,kept", [
    ({"valid_from": "2026-12-27T00:00:00+08:00", "part_of_day": "Evening"}, "evening"),
    ({"valid_from": "2026-12-27T19:30:00+08:00", "part_of_day": "evening"}, None),
    ({"valid_from": "2026-12-27T00:00:00+08:00", "part_of_day": "noon"}, None),
    ({"part_of_day": "evening"}, None),
], ids=["a day alone", "an hour says more", "no such part", "no day"])
def test_the_part_of_a_day_stands_only_beside_a_day_without_an_hour(given, kept):
    assert _parsed(part="situation", sort="plan", **given).part_of_day == kept
