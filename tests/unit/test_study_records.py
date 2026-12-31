"""A study whose work issue lacks its record is named (docs/research/README.md)."""

from __future__ import annotations

import pytest

from scripts.governance_inventory import study_gaps

STUDY = "Why.\n\n## Study\n\n| line | says |\n|---|---|\n| **Refuted if** | no better |\n"
ANSWER = "\n## Answer\n\n**Refuted.** 3 of 9 beside 4 of 9.\n"
NO_STUDY = "`## Study` does not say what would refute it."
NO_ANSWER = "`## Answer` does not say supported, refuted or not settled."


@pytest.mark.parametrize(
    "body, state, reason, missing",
    [
        (STUDY, "OPEN", "", []),
        (STUDY + ANSWER, "CLOSED", "COMPLETED", []),
        (STUDY, "CLOSED", "NOT_PLANNED", []),
        (STUDY, "CLOSED", "COMPLETED", [NO_ANSWER]),
        (STUDY + "\n## Answer\n", "CLOSED", "COMPLETED", [NO_ANSWER]),
        ("## Study\n", "OPEN", "", [NO_STUDY]),
        ("## Study\n\n| **Refuted if** | |\n", "OPEN", "", [NO_STUDY]),
        ("An idea; the Study comes later.", "OPEN", "", [NO_STUDY]),
        (None, "CLOSED", "COMPLETED", [NO_STUDY, NO_ANSWER]),
    ],
)
def test_a_study_owes_its_record(body, state, reason, missing):
    assert study_gaps({"body": body, "state": state, "stateReason": reason}) == missing
