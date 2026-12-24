import pytest

from nora.app.bridge_payloads import _decision_from_dict
from nora.domain.ports import EngageDecision


@pytest.mark.parametrize(("grant", "ambient"), [
    ({"ambient": True}, True),
    ({"ambient": False}, False),
    ({}, False),
    # A row saved by v7.21.54 names the grant `relevance_gate`; an unknown key is dropped.
    ({"relevance_gate": True}, True),
    ({"relevance_gate": False}, False),
    ({"a_removed_field": "value"}, False),
])
def test_a_queued_decision_preserves_its_ambient_grant(grant, ambient):
    payload = {"engage": False, "reason": "untagged", **grant}

    assert _decision_from_dict(payload) == EngageDecision(
        engage=False, reason="untagged", ambient=ambient,
    )
    assert payload == {"engage": False, "reason": "untagged", **grant}
