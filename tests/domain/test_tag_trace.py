import pytest

from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, VALID_OUTCOMES, TagTrace


def test_a_tag_trace_holds_messages_transcript_and_outcome():
    trace = TagTrace(
        tag_id="t1",
        conversation_id="c1",
        messages=({"role": "user", "content": [{"text": "hi"}]},),
        transcript=(),
        outcome=TOOL_DELIVERY_OUTCOME,
        created_at=1_723_000_000_000,
    )
    assert trace.tag_id == "t1"
    assert trace.outcome == TOOL_DELIVERY_OUTCOME
    assert trace.messages == ({"role": "user", "content": [{"text": "hi"}]},)


def test_an_unknown_outcome_is_refused():
    with pytest.raises(ValueError, match="outcome"):
        TagTrace(
            tag_id="t1",
            conversation_id="c1",
            messages=(),
            transcript=(),
            outcome="made_up",
            created_at=1_723_000_000_000,
        )


def test_valid_outcomes_matches_the_spec_six():
    assert frozenset({
        TOOL_DELIVERY_OUTCOME,
        "recovered",
        "silent",
        "vetoed",
        "timeout",
        "llm_error",
    }) == VALID_OUTCOMES
