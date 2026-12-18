"""The local check gives the verdict `pr-metadata` would, before the text is posted."""

from __future__ import annotations

import subprocess

import pytest

from scripts import check_pr_text
from tests.architecture.test_contribution_content import BODY

TITLE = "docs: clarify setup"
BUILDER_ONLY = "".join(line for line in BODY.splitlines(True) if "| reviewer" not in line)
CASE = "evals/corpora/new.yaml"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A branch one valid commit ahead of `base`; returns a function that adds a commit."""

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)  # noqa: S603 -- fixed executable

    def commit(message, files):
        for name, text in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        git("add", "-A")
        git("commit", "-q", "-m", message)

    for name in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{name}_NAME", "Test")
        monkeypatch.setenv(f"{name}_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    git("init", "-q", "-b", "base")
    commit("chore: start", {"README.md": "start\n"})
    git("switch", "-q", "-c", "docs/setup")
    commit("docs: clarify setup", {"README.md": "clear\n"})
    monkeypatch.chdir(tmp_path)
    commit.git = git
    return commit


def run(tmp_path, capsys, body=BODY, title=TITLE):
    text = tmp_path.parent / f"{tmp_path.name}-body.md"
    text.write_text(body)
    code = check_pr_text.main([str(text), "--title", title, "--base", "base"])
    return code, capsys.readouterr().out


def test_text_that_would_pass_is_accepted(repo, tmp_path, capsys):
    assert run(tmp_path, capsys) == (0, "PR text follows the rules.\n")


@pytest.mark.parametrize(
    "change,message",
    [
        ({"body": BODY + "\n## Round 1 review fixes\nDone.\n"}, "Use the PR template headings"),
        ({"body": BODY.replace("| builder |", "| builder (code) |")}, "needs a role of builder"),
        ({"title": "Clarify setup"}, "Conventional Commit title"),
    ],
)
def test_text_that_would_fail_is_refused(repo, tmp_path, capsys, change, message):
    code, out = run(tmp_path, capsys, **change)
    assert code == 1 and message in out


def test_the_branch_and_every_commit_are_judged(repo, tmp_path, capsys):
    repo("fix: short", {"a.txt": "a\n"})
    repo.git("branch", "-m", "setup")
    code, out = run(tmp_path, capsys)
    assert code == 1 and "`fix:` commits need a body" in out and "Name the branch" in out


def test_a_commit_already_on_the_base_is_not_judged(repo, tmp_path, capsys):
    repo("fix: short", {"a.txt": "a\n"})
    repo.git("branch", "-f", "base")
    assert run(tmp_path, capsys)[0] == 0


@pytest.mark.parametrize("version,code", [(1, 1), (2, 0)])
def test_a_changed_eval_case_needs_its_reviewer_row(repo, tmp_path, capsys, version, code):
    repo("test: add a case", {CASE: f"schema_version: {version}\n"})
    result, out = run(tmp_path, capsys, body=BUILDER_ONLY)
    assert result == code and ("needs a `reviewer` row" in out) == bool(code)
    assert run(tmp_path, capsys)[0] == 0


def test_a_renamed_eval_case_is_judged_and_a_removed_one_is_not(repo, tmp_path, capsys):
    repo("test: add a case", {CASE: "schema_version: 1\n"})
    repo.git("branch", "-f", "base")
    repo.git("mv", CASE, "evals/corpora/moved.yaml")
    repo("test: move the case", {})
    assert run(tmp_path, capsys, body=BUILDER_ONLY)[0] == 1
    repo.git("rm", "-q", "evals/corpora/moved.yaml")
    repo("test: retire the case", {})
    assert run(tmp_path, capsys, body=BUILDER_ONLY)[0] == 0


def test_a_case_past_the_first_page_of_files_is_seen(repo, tmp_path, capsys):
    many = {f"docs/{n:03}.md": "x\n" for n in range(120)}
    repo("test: add a case", {**many, CASE: "schema_version: 1\n"})
    assert run(tmp_path, capsys, body=BUILDER_ONLY)[0] == 1
