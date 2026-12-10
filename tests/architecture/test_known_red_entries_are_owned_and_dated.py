"""CI ledger entries carry bounded dates and an accountable issue."""

from pathlib import Path
from tomllib import TOMLDecodeError

import pytest

from scripts import ci_ledger

NODE = "tests/unit/test_widget.py::test_widget"
ENTRY = f'''[entries."{NODE}"]
kind = "red"
signatures = ["AssertionError tests/unit/test_widget.py:18"]
cause = "The widget rolls over early."
owner = "https://linear.app/example/issue/TEST-1/widget-rollover"
added = 2026-01-01
expires = 2026-01-15
source_run = 123
'''


def test_known_red_entries_are_owned_and_dated():
    root = Path(__file__).resolve().parents[2]
    ci_ledger.parse_ledger((root / ci_ledger.LEDGER).read_text())
    parsed = ci_ledger.parse_ledger(ENTRY)
    assert set(parsed) == {NODE}
    assert (parsed[NODE].expires - parsed[NODE].added).days == 14


@pytest.mark.parametrize(("before", "after", "reason"), [
    ('kind = "red"\n', "", "expected kind"),
    ('kind = "red"', 'kind = "skip"', "kind must be"),
    ('signatures = ["AssertionError tests/unit/test_widget.py:18"]',
     'signatures = []', "signatures"),
    ('signatures = ["AssertionError tests/unit/test_widget.py:18"]',
     'signatures = ["AssertionError"]', "signatures"),
    ('cause = "The widget rolls over early."\n', "", "expected kind"),
    ('owner = "https://linear.app/example/issue/TEST-1/widget-rollover"',
     'owner = "https://example.invalid/anything"', "issue URL"),
    ('expires = 2026-01-15', 'expires = 2026-01-16', "plus 14 days"),
    ('expires = 2026-01-15', 'expires = 2025-12-31', "plus 14 days"),
    ('source_run = 123', 'source_run = true', "positive CI run ID"),
    (NODE, "test_widget", "repo-relative pytest node"),
])
def test_ledger_schema_rejects_invalid_entries(before, after, reason):
    with pytest.raises(ValueError, match=reason):
        ci_ledger.parse_ledger(ENTRY.replace(before, after))


def test_ledger_schema_rejects_a_duplicate_node():
    with pytest.raises(TOMLDecodeError):
        ci_ledger.parse_ledger(ENTRY + ENTRY)
