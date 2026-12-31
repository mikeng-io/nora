"""A study whose work issue lacks its record is named (docs/research/README.md)."""

from __future__ import annotations

import pytest

from scripts.governance_inventory import study_gaps

STUDY = "Why.\n\n## Study\n\n| **Question** | Does it help? |\n"
ANSWER = "\n## Answer\n\nRefuted.\n"


@pytest.mark.parametrize(
    "body, state, reason, missing",
    [
        (STUDY, "OPEN", "", []),
        (STUDY + ANSWER, "CLOSED", "COMPLETED", []),
        (STUDY, "CLOSED", "NOT_PLANNED", []),
        (STUDY, "CLOSED", "COMPLETED", ["Answer"]),
        ("An idea; the Study comes later.", "OPEN", "", ["Study"]),
        (None, "CLOSED", "COMPLETED", ["Study", "Answer"]),
    ],
)
def test_a_study_owes_its_record(body, state, reason, missing):
    found = study_gaps({"body": body, "state": state, "stateReason": reason})
    assert found == [f"The study has no `## {name}`." for name in missing]
