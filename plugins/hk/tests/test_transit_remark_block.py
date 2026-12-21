"""An operator's free-text service remark is the one model-facing block `transit_read` adds to a
prompt: it keeps core's block shape, and no hostile remark or operator name forges an element,
moves the shape or breaks an opening tag (core's prompt-document and adversarial suites,
tests/unit/test_prompt_documents.py and tests/unit/test_prompt_adversarial.py)."""

from __future__ import annotations

import re
from collections import Counter

import pytest
from nora_hk.transit.arrivals import Answer, Departure, Direction, describe

from tests.unit.test_prompt_adversarial import _BREAKS_A_LINE, ALL_PAYLOADS, PAYLOADS
from tests.unit.test_prompt_documents import outline, parse


def arrivals(body: str = "Diverted via Castle Peak Road", *, name: str = "KMB") -> str:
    answer = Answer(
        operator=name, reachable=True, as_of="2026-09-08T23:00:00+08:00",
        directions=(Direction(towards="Tin Shui Chi", departures=(
            Departure(at="2026-09-08T23:05:00+08:00", in_minutes=5, scheduled=False),
        )),),
        remark=body,
    )
    return describe("969P", True, [name], [answer]).get("operator_note", "")


def _census(text: str) -> Counter[str]:
    return Counter(element.tag for element in parse(text).iter())


def test_the_remark_keeps_its_block_shape():
    assert outline(arrivals()) == "<transit_remark description fields source>"


@pytest.mark.parametrize("payload", sorted(ALL_PAYLOADS))
def test_no_payload_forges_an_element(payload):
    base = _census(arrivals())
    for rendered in (arrivals(ALL_PAYLOADS[payload]), arrivals(name=ALL_PAYLOADS[payload])):
        assert not {tag for tag, count in _census(rendered).items() if count > base[tag]}


@pytest.mark.parametrize("payload", sorted(PAYLOADS))
def test_the_shape_is_invariant_under_the_corpus(payload):
    base = outline(arrivals())
    assert outline(arrivals(PAYLOADS[payload])) == base
    assert outline(arrivals(name=PAYLOADS[payload])) == base


@pytest.mark.parametrize("payload", _BREAKS_A_LINE)
def test_no_payload_breaks_an_opening_tag(payload):
    rendered = arrivals(name=ALL_PAYLOADS[payload])
    for tag in re.finditer(r"<[a-z_]+\s[^>]*>", rendered, re.DOTALL):
        assert len(tag.group(0).splitlines()) == 1
