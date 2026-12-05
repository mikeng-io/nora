import pytest

from nora.app.bridge_payloads import _decision_from_dict
from nora.domain.ports import EngageDecision


@pytest.mark.parametrize(("grant", "ambient"), [
    ({"relevance_gate": True}, True),
    ({"relevance_gate": False}, False),
    ({"ambient": True}, True),
    ({"relevance_gate": True, "ambient": False}, False),
])
def test_a_queued_decision_preserves_its_ambient_grant(grant, ambient):
    payload = {"engage": False, "reason": "untagged", **grant}

    assert _decision_from_dict(payload) == EngageDecision(
        engage=False, reason="untagged", ambient=ambient,
    )
    assert payload == {"engage": False, "reason": "untagged", **grant}
