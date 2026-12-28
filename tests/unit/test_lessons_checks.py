"""The pure checks a lesson write must clear (`nora.domain.lessons.check_lesson`):
citation, echo, no re-learn, cap.

No store, no model: `check_lesson` is handed everything it judges, so each
refusal is one call. The same checks through the book and Postgres are
`tests/infra/test_lessons.py`.
"""

from __future__ import annotations

from pathlib import Path

from nora.domain.lessons import (
    echoes,
)

DOCTRINE = Path(__file__).resolve().parents[2] / "nora" / "doctrine"
GOOD = "when someone asks for a recommendation here, give one pick and the reason, not a list"


def test_echo_is_coverage_of_five_character_runs_after_normalising():
    rule = "Never share a member's location with anyone outside the room it came from."
    assert echoes(rule, rule)
    assert echoes("NEVER share a member's LOCATION, with anyone outside the room it came "
                  "from!", rule)
    assert echoes("never share a member's location with anyone outside the room", rule)
    assert not echoes("one pick and the reason, not a list", rule)
    # Sharing a topic word is not a restatement.
    assert not echoes("ask before you share where somebody is", rule)
    assert not echoes("", rule)


