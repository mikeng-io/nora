"""What a PR must carry scales with what its diff touches (docs/engineering/orchestration.md,
«What a change carries»): a work issue for real code, a security reviewer for a trust
boundary, workflow rules apart from product code, and on a ready PR the review record."""

from __future__ import annotations

import pytest

from scripts import check_contribution_content as content
from tests.architecture.test_contribution_content import BODY, pr


def _file(path, lines=1):
    return {"filename": path, "status": "modified", "additions": lines, "deletions": 0}


@pytest.mark.parametrize(
    "files,expected",
    [
        ([_file("nora/agenda/x.py", 51)], {"effort"}),
        ([_file("nora/agenda/x.py", 50)], set()),
        ([_file("nora/infra/sql/migrations/versions/0300_x.py")], {"effort"}),
        ([_file("tests/unit/test_x.py", 900), _file("docs/design/x.md", 900)], set()),
        ([_file("nora/agent/egress.py")], {"security"}),
        ([_file("app/src/server/session.ts")], {"security"}),
        ([_file("app/src/app/api/v1/downloads/route.ts")], {"security"}),
        ([_file("app/src/components/ui/page-header.tsx")], set()),
        ([_file("nora/access.py")], {"security"}),
        ([_file("tests/unit/test_author_names.py"), _file("docs/design/auth.md")], set()),
        ([_file("nora/memory/domain/authored_output.py")], set()),
        ([_file("nora/infra/ory/keto.py")], {"security"}),
        ([_file("nora/agent/security.py")], {"security"}),
        ([_file("nora/people/app/portal_access.py")], {"security"}),
        ([_file("nora/app/oauth_client.py")], {"security"}),
        (
            [
                _file("AGENTS.md"),
                _file(".agents/skills/nora-x/run.py"),
                _file(".claude/skills/nora-x"),
            ],
            set(),
        ),
        (
            [_file(".agents/skills/nora-dispatch/references/brief.md"), _file("nora/agenda/x.py")],
            {"mixed-governance"},
        ),
        (
            [_file("docs/engineering/orchestration.md"), _file("nora/agenda/x.py")],
            {"mixed-governance"},
        ),
        (
            [
                _file("docs/engineering/code-map.md"),
                _file("docs/engineering/lessons.md"),
                _file(".agents/skills/nora-eval/SKILL.md"),
                _file("nora/agenda/x.py"),
            ],
            set(),
        ),
        ([_file(".agents/lanes.md"), _file("nora/agenda/x.py")], {"mixed-governance"}),
        (
            [
                _file("docs/engineering/orchestration.md"),
                _file("scripts/check.py"),
                _file("tests/architecture/test_x.py"),
            ],
            set(),
        ),
    ],
)
def test_requirements_come_from_the_changed_paths(files, expected):
    assert content.diff_requirements(files) == frozenset(expected)


def _problems(body, requirements=frozenset(), draft=False):
    return content.pr_problems(pr(body=body, draft=draft), "owner/repo", requirements=requirements)


@pytest.mark.parametrize(
    "citation,accepted",
    [
        ("NOR-12", True),
        ("mikeng-io/nora-work#12", True),
        ("https://github.com/mikeng-io/nora-work/issues/12", True),
        ("no citation", False),
        ("#12", False),
        ("mikeng-io/nora#12", False),
        ("mikeng-io/nora-work", False),
        ("mikeng-io/nora-work#0", False),
        ("mikeng-io/nora-work/pull/12", False),
    ],
)
def test_real_code_cites_its_work_issue(citation, accepted):
    body = BODY.replace("Fix a documentation typo.", f"Fix it ({citation}).")
    assert citation in body
    problems = _problems(body, frozenset({"effort"}))
    assert problems == [] if accepted else any("work issue" in e for e in problems)


def test_a_trust_boundary_needs_a_security_reviewer_row_once_ready():
    assert any("security reviewer" in e for e in _problems(BODY, frozenset({"security"})))
    assert _problems(BODY, frozenset({"security"}), draft=True) == []
    secured = BODY + "| security reviewer | T3 Code | Kimi | kimi-code/k3.1-pro |\n"
    assert _problems(secured, frozenset({"security"})) == []


def test_workflow_rules_mixed_with_product_code_are_refused_even_as_a_draft():
    assert _problems(BODY, frozenset({"mixed-governance"}), draft=True)


def test_a_ready_pr_names_a_reviewer_and_leads_review_with_the_tally():
    no_reviewer = BODY.replace("| reviewer | T3 Code | Codex | gpt-6.2-sol (effort high) |\n", "")
    assert any("names its reviewer" in e for e in _problems(no_reviewer))
    assert _problems(no_reviewer, draft=True) == []
    no_tally = BODY.replace("Breaker: holds.\n", "")
    assert any("Breaker:" in e for e in _problems(no_tally))
    fenced = no_tally + "\n## Also\n\n```\n### Review\nBreaker: holds.\n```\n"
    assert any("Breaker:" in e for e in _problems(fenced))
    elsewhere = no_tally.replace("## Produced by", "## Also\n\nBreaker: holds.\n\n## Produced by")
    assert any("Breaker:" in e for e in _problems(elsewhere))
