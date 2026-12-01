"""A PR that changes an eval case or the rubrics needs a reviewer of another vendor
(docs/engineering/evaluation-coverage.md, «The case lifecycle»), judged against the strict
`GitHub` fake of `test_contribution_content.py`."""

from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from scripts import check_contribution_content as content
from tests.architecture.test_contribution_content import PRODUCED, GitHub, pr


def _body(*rows):
    return (
        PRODUCED.replace("| role | Environment | Agent | Model |\n|---|---|---|---|\n", "")
        + "| role | Environment | Agent | Model |\n|---|---|---|---|\n"
        + "\n".join(rows)
        + "\n"
    )


CLAUDE = "| builder | T3 Code | Claude Code | claude-sonnet-5-5 |"
CLAUDE_REVIEW = "| reviewer | T3 Code | Claude Code | claude-opus-5-5 |"
CODEX_REVIEW = "| reviewer | T3 Code | Codex | gpt-6.2-sol |"
V1 = "schema_version: 1\ncorpus: x\ndefaults: {k: 3, bind: pass@k}\ncases: []\n"
V1_ROWS = {
    "evals/corpora/new.yaml": V1,
    "evals/rubrics.yaml": "rubrics: {}\n",
}


def _run(rows, files, contents=None):
    github = GitHub(pr(body=_body(*rows)))
    github.files, github.contents = files, contents or {}
    code = content.check_pr(github, "owner/repo", 104)
    return code, github.calls[-1][2]["conclusion"]


def _added(path):
    return {"filename": path, "status": "added"}


@pytest.mark.parametrize("path", sorted(V1_ROWS))
def test_a_reviewer_of_the_builders_vendor_is_refused_for_a_v1_case_and_the_rubrics(path):
    assert _run([CLAUDE, CLAUDE_REVIEW], [_added(path)], V1_ROWS) == (1, "failure")
    assert _run([CLAUDE, CODEX_REVIEW], [_added(path)], V1_ROWS) == (0, "success")


@pytest.mark.parametrize("path", sorted(V1_ROWS))
def test_no_reviewer_is_refused_for_a_v1_case_and_the_rubrics(path):
    assert _run([CLAUDE], [_added(path)], V1_ROWS) == (1, "failure")


def test_an_unknown_agent_is_refused_and_a_known_human_reviewer_passes():
    files = [_added("evals/rubrics.yaml")]
    human_review = "| reviewer | T3 Code | human | operator |"
    human_build = "| builder | T3 Code | human | operator |"
    unknown = "| reviewer | T3 Code | Gemini | gemini-4-neon |"
    assert _run([CLAUDE, unknown], files) == (1, "failure")
    assert _run([CLAUDE, human_review], files) == (0, "success")
    assert _run([CLAUDE, human_build, human_review], files) == (1, "failure")


def test_the_vendor_table_names_every_agent_harness_the_repo_uses():
    assert content.AGENT_VENDORS == {
        "Claude Code": "Anthropic",
        "Codex": "OpenAI",
        "Devin": "Cognition",
        "Antigravity": "Google",
        "Kimi": "Moonshot",
        "Kimi Code": "Moonshot",
        "human": "human",
    }


@pytest.mark.parametrize(
    "files, contents",
    [
        ([_added("evals/corpora/old.yaml")], {"evals/corpora/old.yaml": "- id: legacy\n"}),
        ([_added("evals/corpora/old.yaml")], {"evals/corpora/old.yaml": "schema_version: 2\n"}),
        ([{"filename": "evals/corpora/gone.yaml", "status": "removed"}], {}),
        ([{"filename": "evals/rubrics.yaml", "status": "removed"}], {}),
        ([_added("docs/setup.md"), _added("evals/judge.lock")], {}),
    ],
)
def test_a_legacy_corpus_a_removed_file_or_an_unrelated_change_needs_no_reviewer(files, contents):
    assert _run([CLAUDE, CLAUDE_REVIEW], files, contents) == (0, "success")


def test_a_trigger_beyond_the_first_page_of_files_is_still_found():
    files = [_added(f"docs/page{n}.md") for n in range(100)] + [_added("evals/rubrics.yaml")]
    assert _run([CLAUDE, CLAUDE_REVIEW], files) == (1, "failure")


def test_a_corpus_that_cannot_be_read_at_the_head_fails_the_check_never_passes_it():
    github = GitHub(pr(body=_body(CLAUDE, CODEX_REVIEW)))
    github.files = [_added("evals/corpora/new.yaml")]
    with pytest.raises(KeyError):
        content.check_pr(github, "owner/repo", 104)
    assert github.calls[-1][2]["conclusion"] == "failure"


def test_a_corpus_too_large_to_read_at_the_head_fails_the_check_never_passes_it():
    github = GitHub(pr(body=_body(CLAUDE, CODEX_REVIEW)))
    github.files = [_added("evals/corpora/new.yaml")]
    github.contents = {"evals/corpora/new.yaml": V1}
    github.encoding = "none"
    with pytest.raises(ValueError, match="cannot read"):
        content.check_pr(github, "owner/repo", 104)
    assert github.calls[-1][2]["conclusion"] == "failure"


# A corpus name is attacker-controlled: it must not steer the contents request to another file.
UNUSUAL_NAMES = [
    "evals/corpora/x.yaml?x=.yaml",
    "evals/corpora/x.yaml#.yaml",
    "evals/corpora/x%2eyaml.yaml",
    "evals/corpora/x y.yaml",
    "evals/corpora/Upper.yaml",
    "evals/corpora/x.yml",
    "evals/corpora/nested/new.yaml",
    "evals/corpora/README.md",
]


@pytest.mark.parametrize("path", UNUSUAL_NAMES)
def test_an_unusual_corpus_name_needs_another_vendor_without_being_read(path):
    github = GitHub(pr(body=_body(CLAUDE, CLAUDE_REVIEW)))
    github.files = [_added(path)]
    # The master file the old URL would have read is a legacy corpus: the reading is the trap.
    github.master = {"evals/corpora/x.yaml": "- id: legacy\n"}
    github.contents = {path: V1}
    assert content.check_pr(github, "owner/repo", 104) == 1
    assert github.calls[-1][2]["conclusion"] == "failure"
    assert not [call for call in github.calls if "/contents/" in call[1]]
    github = GitHub(pr(body=_body(CLAUDE, CODEX_REVIEW)))
    github.files = [_added(path)]
    assert content.check_pr(github, "owner/repo", 104) == 0


@pytest.mark.parametrize("path", UNUSUAL_NAMES)
def test_the_contents_request_quotes_the_path_so_a_name_stays_one_segment_run(path):
    url = urlsplit(content.contents_path("owner/repo", path, "abc"))
    assert unquote(url.path) == f"/repos/owner/repo/contents/{path}"
    assert parse_qs(url.query) == {"ref": ["abc"]}
    assert not url.fragment
