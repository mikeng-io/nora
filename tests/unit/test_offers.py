"""An offer's fold: a person's latest pick stands, and it is answered once everyone has picked."""

from __future__ import annotations

import pytest

from nora.domain.observation_fold import ObservationHead, StoredObservation, fold_observation
from nora.domain.observation_render import observation_summary
from nora.domain.observations import Observation, SourceScope
from nora.domain.offers import OfferPayload, offer_problem
from nora.platform.bridge.rehydrate import observation_from_dict, observation_to_dict
from tests.builders import HONG_KONG

SCOPE = SourceScope("signal", "nora", "generated-room")
ADA, BEN = "generated-ada", "generated-ben"
OFFER = OfferPayload(offer="choice", question="Where to?",
                     options=(("1", "Harbour"), ("2", "Garden")), asked=(ADA, BEN), close_ms=9_000)


def _seen(payload: OfferPayload, actor: str = "", at: int = 1_000) -> Observation:
    return Observation(
        object_kind="offer", scope=SCOPE, object_ref="generated-offer",
        operation="revise" if payload.picked else "create", payload=payload, actor_id=actor,
        actor_status="known" if actor else "not_applicable", occurred_ms=at, received_ms=at,
        time_quality="upstream")


def _pick(actor: str, option: str, label: str) -> Observation:
    return _seen(OfferPayload(
        question="Where to?", asked=(actor,), picked=option, label=label), actor)


def _folded(*observations: Observation) -> ObservationHead:
    head = None
    for n, observation in enumerate(observations, 1):
        head = fold_observation(head, StoredObservation(n, f"e{n}", f"d{n}", observation))
    assert head is not None
    return head


def test_the_latest_pick_stands_and_everyone_asked_answers_it():
    one = _folded(_seen(OFFER), _pick(ADA, "1", "Harbour"), _pick(ADA, "2", "Garden"))
    assert one.state["picks"][ADA]["option"] == "2" and one.state["answered"] is False
    both = _folded(_seen(OFFER), _pick(ADA, "1", "Harbour"), _pick(BEN, "1", "Harbour"))
    assert both.state["answered"] is True
    assert both.state["question"] == "Where to?"


def test_a_pass_reads_who_picked_what_in_words():
    assert observation_summary(_pick(ADA, "2", "Garden"), zone=HONG_KONG) == (
        f"{ADA} picked “Garden” for “Where to?”")
    assert "Harbour" in observation_summary(_seen(OFFER), zone=HONG_KONG)


def test_no_platform_can_report_a_pick():
    with pytest.raises(ValueError, match="no platform reports an offer"):
        observation_from_dict(observation_to_dict(_pick(ADA, "1", "Harbour")))


@pytest.mark.parametrize(("question", "options", "asked"), [
    (" ", ["a", "b"], [ADA]), ("Where?", ["a"], [ADA]), ("Where?", ["a", " "], [ADA]),
    ("Where?", ["a", "A "], [ADA]), ("Where?", ["a", "b"], []),
])
def test_an_offer_nobody_could_answer_names_what_to_change(question, options, asked):
    assert offer_problem(question, options, asked)
    assert offer_problem("Where?", ["a", "b"], [ADA]) is None
