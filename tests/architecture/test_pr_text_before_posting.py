"""The local check gives the verdict `pr-metadata` would, before the text is posted."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import check_pr_text
from tests.architecture.test_contribution_content import BODY

TITLE = "docs: clarify setup"
BUILDER_ONLY = "".join(line for line in BODY.splitlines(True) if "| reviewer" not in line)
CASE = "evals/corpora/new.yaml"
ROOT = Path(__file__).resolve().parents[2]
RULES = {
    name: (ROOT / name).read_text()
    for name in (
        "scripts/check_contribution_content.py",
        "scripts/check_commit_subject.py",
        ".github/pull_request_template.md",
    )
}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A branch one valid commit ahead of `base` and master; returns a function that commits."""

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
    commit("chore: start", {"README.md": "start\n", **RULES})
    git("update-ref", "refs/remotes/origin/master", "base")
    git("switch", "-q", "-c", "docs/setup")
    commit("docs: clarify setup", {"README.md": "clear\n"})
    monkeypatch.chdir(tmp_path)
    commit.git = git
    return commit


def _body_file(tmp_path, body=BODY):
    text = tmp_path.parent / f"{tmp_path.name}-body.md"
    text.write_text(body)
    return text


def run(tmp_path, capfd, body=BODY, title=TITLE):
    text = _body_file(tmp_path, body)
    code = check_pr_text.main([str(text), "--title", title, "--base", "base"])
    return code, capfd.readouterr().out


def needs_reviewer(tmp_path, capfd):
    code, out = run(tmp_path, capfd, body=BUILDER_ONLY)
    return code == 1 and "needs a `reviewer` row" in out


def test_text_that_would_pass_is_accepted(repo, tmp_path, capfd):
    assert run(tmp_path, capfd) == (0, "PR text follows the rules.\n")


@pytest.mark.parametrize(
    "change,message",
    [
        ({"body": BODY + "\n## Round 1 review fixes\nDone.\n"}, "Use the PR template headings"),
        ({"body": BODY.replace("| builder |", "| builder (code) |")}, "needs a role of builder"),
        ({"title": "Clarify setup"}, "Conventional Commit title"),
    ],
)
def test_text_that_would_fail_is_refused(repo, tmp_path, capfd, change, message):
    code, out = run(tmp_path, capfd, **change)
    assert code == 1 and message in out


def test_the_branch_and_every_commit_are_judged(repo, tmp_path, capfd):
    repo("fix: short", {"a.txt": "a\n"})
    repo.git("branch", "-m", "setup")
    code, out = run(tmp_path, capfd)
    assert code == 1 and "`fix:` commits need a body" in out and "Name the branch" in out


def test_a_commit_already_on_the_base_is_not_judged(repo, tmp_path, capfd):
    repo("fix: short", {"a.txt": "a\n"})
    repo.git("branch", "-f", "base")
    assert run(tmp_path, capfd)[0] == 0


@pytest.mark.parametrize("version,code", [(1, 1), (2, 0)])
def test_a_changed_eval_case_needs_its_reviewer_row(repo, tmp_path, capfd, version, code):
    repo("test: add a case", {CASE: f"schema_version: {version}\n"})
    result, out = run(tmp_path, capfd, body=BUILDER_ONLY)
    assert result == code and ("needs a `reviewer` row" in out) == bool(code)
    assert run(tmp_path, capfd)[0] == 0


def test_a_renamed_eval_case_is_judged_and_a_removed_one_is_not(repo, tmp_path, capfd):
    repo("test: add a case", {CASE: "schema_version: 1\n"})
    repo.git("branch", "-f", "base")
    repo.git("mv", CASE, "evals/corpora/moved.yaml")
    repo("test: move the case", {})
    assert needs_reviewer(tmp_path, capfd)
    repo.git("rm", "-q", "evals/corpora/moved.yaml")
    repo("test: retire the case", {})
    assert run(tmp_path, capfd, body=BUILDER_ONLY)[0] == 0


def test_a_case_past_the_first_page_of_files_is_seen(repo, tmp_path, capfd):
    many = {f"docs/{n:03}.md": "x\n" for n in range(120)}
    repo("test: add a case", {**many, CASE: "schema_version: 1\n"})
    assert needs_reviewer(tmp_path, capfd)


def test_a_branch_is_judged_by_the_rules_on_master_not_its_own(repo, tmp_path, capfd):
    name = "scripts/check_contribution_content.py"
    lax = RULES[name] + "\n\ndef pr_problems(*_args, **_kwargs):\n    return []\n"
    template = RULES[".github/pull_request_template.md"] + "\n## Summary\n"
    repo("chore: loosen", {name: lax, ".github/pull_request_template.md": template})
    code, out = run(tmp_path, capfd, body=BODY + "\n## Summary\nMore.\n")
    assert code == 1 and "Use the PR template headings" in out


def test_a_subject_git_kept_with_leading_space_is_refused(repo, tmp_path, capfd):
    repo.git("commit", "-q", "--allow-empty", "--cleanup=verbatim", "-m", " docs: indented")
    code, out = run(tmp_path, capfd)
    assert code == 1 and "- Commit " in out


def test_an_eval_case_is_read_from_the_commit_not_the_working_tree(repo, tmp_path, capfd):
    repo("test: add a case", {CASE: "schema_version: 1\n"})
    (tmp_path / CASE).write_text("schema_version: 2\n")
    assert needs_reviewer(tmp_path, capfd)


def test_an_eval_case_github_would_not_send_as_text_is_refused(repo, tmp_path, capfd):
    repo("test: add a long case", {CASE: "schema_version: 2\n" + "#" * 1_000_000})
    code = check_pr_text.main([str(_body_file(tmp_path)), "--title", TITLE, "--base", "base"])
    assert code == 1 and "cannot read evals/corpora/new.yaml" in capfd.readouterr().err
    repo.git("rm", "-q", CASE)
    (tmp_path / CASE).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / CASE).symlink_to("../../README.md")
    repo("test: link a case", {})
    code = check_pr_text.main([str(_body_file(tmp_path)), "--title", TITLE, "--base", "base"])
    assert code == 1 and "cannot read evals/corpora/new.yaml" in capfd.readouterr().err
