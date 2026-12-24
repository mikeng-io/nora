"""A claim's short name, attribute and value: optional beside the note, and never its price."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nora.memory.domain.admission_proposals import CreateClaim, Revise
from nora.memory.domain.graph_operations import WAKE_OPERATIONS, parse_graph_operation
from tests.infra.test_pass_leftovers import CONTEXT

WAKE = replace(CONTEXT, occasion="wake", writer="reflection")
NOTE = "Generated note, long and careful."


def _parsed(**fields):
    raw = {"op": "create_claim", "part": "fact", "content": NOTE, "citations": ["seen"],
           "reasoning": "told", "confidence": "high", **fields}
    return parse_graph_operation(raw, WAKE, WAKE_OPERATIONS, {})


@pytest.mark.parametrize("fields,kept", [
    ({}, (None, None, None)),
    ({"short_name": "  Works at\n a bakery ", "attribute": "work", "value": "A bakery"},
     ("Works at a bakery", "work", "A bakery")),
    ({"short_name": "n" * 61}, (None, None, None)),
    ({"short_name": 7, "attribute": "work", "value": " "}, (None, None, None)),
    ({"short_name": "Works", "attribute": "shoe size", "value": "42"}, ("Works", None, None)),
    ({"short_name": "Works", "attribute": "work"}, ("Works", None, None)),
    ({"part": "trait", "short_name": "Early riser", "attribute": "other", "value": "Early"},
     ("Early riser", None, None)),
], ids=["none given", "all three", "too long", "wrong types", "unknown attribute", "no value",
        "a trait has no attribute"])
def test_a_label_that_does_not_fit_is_left_out_and_its_claim_is_kept(fields, kept):
    claim = _parsed(**fields)
    assert isinstance(claim, CreateClaim) and claim.content == NOTE
    assert (claim.short_name, claim.attribute, claim.value) == kept


def test_a_lesson_is_given_no_name_people_would_read():
    assert _parsed(part="lesson", short_name="Be brief").short_name is None


def test_a_correction_without_a_name_does_not_keep_the_old_one():
    revised = _parsed(op="revise", base="claim:old")
    assert isinstance(revised, Revise) and revised.replacement.short_name is None
