"""The instructions a request carried are read from the request itself, or not at all."""

import pytest

from nora.subject.request_evidence import subject_instructions
from tests.integration.subject.evidence_fixtures import judge_trajectory


def test_the_captured_request_gives_the_instructions():
    observed = subject_instructions(judge_trajectory())
    assert observed["status"] == "observed"
    assert "Generated subject instructions" in str(observed["messages"])


@pytest.mark.parametrize("calls", [None, [], [{"model": "generated", "messages": [
    {"role": "user", "content": "no instructions"}]}]], ids=["missing", "none", "without"])
def test_a_request_without_instructions_is_unavailable_never_empty(calls):
    assert subject_instructions(judge_trajectory(model_calls=calls)) == {
        "status": "unavailable", "cause": "subject_instructions_not_captured", "messages": None}
