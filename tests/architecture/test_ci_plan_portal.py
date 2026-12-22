"""Which web job a change to either portal selects."""

from __future__ import annotations

import pytest

from scripts import ci_plan


@pytest.mark.parametrize(
    ("path", "selected", "absent"),
    [
        ("portal/src/main.tsx", {"portal-static", "codeql-javascript"}, {"portal", "python"}),
        ("app/src/lib/documents/catalog.ts", {"portal", "portal-static"}, {"python"}),
        ("app/public/icons/icon-192.png", {"portal-static"}, {"python"}),
    ],
)
def test_the_new_portal_is_checked_when_it_or_a_file_it_shares_changes(path, selected, absent):
    plan = ci_plan.classify([path])
    assert all(plan[job] for job in selected)
    assert all(not plan[job] for job in absent)
