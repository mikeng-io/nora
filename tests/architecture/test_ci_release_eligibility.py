"""Which pull requests release-please could have written, and so earn the release bypass."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from scripts import ci_plan, ci_turn

ROOT = Path(__file__).resolve().parents[2]


def _release_repo(
    root: Path, edits: dict[str, str], *, base_over: dict[str, str] | None = None,
    delete: list[str] | None = None, chmod: dict[str, int] | None = None,
) -> dict:
    """A real git repo + release-shaped event for release_eligible."""
    def run(*args):
        return subprocess.run(["git", *args], cwd=root, check=True,  # noqa: S603 - fixed git argv, tmp repo
                              capture_output=True, text=True)
    root.mkdir(parents=True, exist_ok=True)
    run("init", "-q")
    run("config", "user.email", "t@t")
    run("config", "user.name", "t")
    base_files = {
        "nora/__init__.py": '__version__ = "1.0.0"\n',
        "pyproject.toml": '[project]\nversion = "1.0.0"\n',
        "uv.lock": '[[package]]\nname = "nora"\nversion = "1.0.0"\n'
                   '[[package]]\nname = "dep"\nversion = "3"\n',
        ".release-please-manifest.json": '{\n  ".": "1.0.0"\n}\n',
        "CHANGELOG.md": "# changelog\n",
        **(base_over or {}),
    }
    for rel, content in base_files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(content)
    run("add", ".")
    run("commit", "-qm", "base")
    base = run("rev-parse", "HEAD").stdout.strip()
    for rel, content in edits.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(content)
    for rel in delete or []:
        run("rm", "-q", rel)
    run("add", "-A")
    for rel in chmod or {}:
        # the mode is set in the index, not on the filesystem: the diff under
        # test is a git mode change (100644 -> 100755), nothing else
        run("update-index", "--chmod=+x", rel)
    run("commit", "-qm", "release bump")
    head = run("rev-parse", "HEAD").stdout.strip()
    return {"pull_request": {
        "base": {"sha": base},
        "head": {"sha": head, "ref": ci_plan.RELEASE_HEAD_REF,
                 "repo": {"full_name": "mikeng-io/nora"}},
    }}


_RELEASE_BUMP = {
    "nora/__init__.py": '__version__ = "1.0.1"\n',
    "pyproject.toml": '[project]\nversion = "1.0.1"\n',
    "uv.lock": '[[package]]\nname = "nora"\nversion = "1.0.1"\n'
               '[[package]]\nname = "dep"\nversion = "3"\n',
    ".release-please-manifest.json": '{\n  ".": "1.0.1"\n}\n',
    "CHANGELOG.md": "# changelog\n\n## 1.0.1\n",
}


def test_a_real_release_diff_is_eligible(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    event = _release_repo(tmp_path, _RELEASE_BUMP)
    assert ci_plan.release_eligible(tmp_path, event)


def _unavailable(repo, sha):
    raise RuntimeError("no answer from GitHub")


@pytest.mark.parametrize(("edits", "verdict", "body", "short"), [
    ({}, lambda repo, sha: 0, None, True),
    ({}, lambda repo, sha: 1, None, False),
    ({}, lambda repo, sha: ci_turn.LATER, None, False),
    ({}, lambda repo, sha: ci_turn.LATER, ci_turn.EARLY, True),
    ({}, lambda repo, sha: 1, ci_turn.EARLY, False),
    ({}, _unavailable, ci_turn.EARLY, False),
    ({"nora/feature.py": "VALUE = 1\n"}, lambda repo, sha: 0, None, False),
], ids=["passed", "failed", "not over", "opened early", "early and failed", "no answer",
        "more than a version"])
def test_a_release_repeats_no_job_that_passed_on_the_same_code(
    tmp_path, monkeypatch, edits, verdict, body, short,
):
    repo = tmp_path / "repo"
    event = _release_repo(repo, {**_RELEASE_BUMP, **edits})
    event["pull_request"]["body"] = body
    asked = []

    def release_verdict(repo, sha):
        asked.append(sha)
        return verdict(repo, sha)

    monkeypatch.setattr(ci_plan, "_release_verdict", release_verdict)
    (tmp_path / "event.json").write_text(json.dumps(event))
    for name, value in {
        "GITHUB_REPOSITORY": "mikeng-io/nora", "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_EVENT_PATH": str(tmp_path / "event.json"),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    monkeypatch.chdir(repo)
    assert ci_plan.main() == 0
    values = dict(line.split("=", 1) for line in (tmp_path / "output").read_text().splitlines())
    planned = {job for job, runs in json.loads(values["plan"]).items() if runs}
    assert values["text_only"] == str(short).lower()
    assert (planned == {"contracts"}) is short
    assert asked == ([] if edits else [event["pull_request"]["base"]["sha"]])


def test_a_release_verdict_that_hangs_is_no():
    # Left to end, it would answer yes, and the limit without `seconds` would let it.
    assert not ci_turn.holds(lambda: time.sleep(10) or 0, seconds=0.05)


def test_the_job_that_asks_for_the_verdict_can_read_runs():
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["classify"]
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    plan = next(step for step in job["steps"] if step.get("id") == "plan")
    assert plan["env"]["GH_TOKEN"] == "${{ github.token }}"  # noqa: S105 - the expression, no secret


@pytest.mark.parametrize("extra", [
    {"nora/agent/whereis.py": "x = 1\n"},
    {"nora/__init__.py": '__version__ = "1.0.1"\nprint("hi")\n'},
    {"scripts/affected_tests.py": "x = 1\n"},
])
def test_a_runtime_or_content_change_is_not_eligible(tmp_path, monkeypatch, extra):
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    event = _release_repo(tmp_path, {**_RELEASE_BUMP, **extra})
    assert not ci_plan.release_eligible(tmp_path, event)


def test_a_fork_head_is_not_eligible(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    event = _release_repo(tmp_path, _RELEASE_BUMP)
    event["pull_request"]["head"]["repo"]["full_name"] = "someone-else/nora"
    assert not ci_plan.release_eligible(tmp_path, event)


def test_a_function_local_version_edit_is_not_eligible(tmp_path, monkeypatch):
    """`__version__ = "safe"` inside a function is not the release field —
    the AST compare, not line spelling, must reject it."""
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    base_init = ('__version__ = "1.0.0"\n\n'
                 'def f():\n    __version__ = "safe"\n    return __version__\n')
    head_init = base_init.replace('"safe"', '"broken"')
    event = _release_repo(
        tmp_path, {**_RELEASE_BUMP, "nora/__init__.py": head_init},
        base_over={"nora/__init__.py": base_init})
    assert not ci_plan.release_eligible(tmp_path, event)


def test_a_version_edit_in_an_unrelated_toml_section_is_not_eligible(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    base = '[project]\nversion = "1.0.0"\n[tool.x]\nversion = "9"\n'
    # the release bump lands AND an unrelated section changes
    head = '[project]\nversion = "1.0.1"\n[tool.x]\nversion = "10"\n'
    event = _release_repo(
        tmp_path, {**_RELEASE_BUMP, "pyproject.toml": head},
        base_over={"pyproject.toml": base})
    assert not ci_plan.release_eligible(tmp_path, event)


def test_a_deleted_release_file_is_not_eligible(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    edits = {k: v for k, v in _RELEASE_BUMP.items() if k != "uv.lock"}
    event = _release_repo(tmp_path, edits, delete=["uv.lock"])
    assert not ci_plan.release_eligible(tmp_path, event)


def test_a_mode_change_is_not_eligible(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    event = _release_repo(
        tmp_path, _RELEASE_BUMP, chmod={"CHANGELOG.md": 0o755})
    assert not ci_plan.release_eligible(tmp_path, event)


def test_a_side_effect_version_expression_is_not_eligible(
    tmp_path, monkeypatch,
):
    """`__version__ = str(print(...))` parses equal after scrubbing but is
    not the version line — the strict byte rule rejects it."""
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    event = _release_repo(
        tmp_path,
        {**_RELEASE_BUMP,
         "nora/__init__.py": '__version__ = str(print("SIDE EFFECT"))\n'})
    assert not ci_plan.release_eligible(tmp_path, event)


def test_a_docstring_line_spelling_the_version_is_not_eligible(
    tmp_path, monkeypatch,
):
    """A docstring line that spells `__version__ = "x.y.z"` passes the byte
    pattern — only the AST compare knows it is not the assignment."""
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    base_init = '__version__ = "1.0.0"\n"""release notes."""\n'
    head_init = '__version__ = "1.0.0"\n__version__ = "9.9.9"\n"""rel."""\n'
    event = _release_repo(
        tmp_path, {**_RELEASE_BUMP, "nora/__init__.py": head_init},
        base_over={"nora/__init__.py": base_init})
    assert not ci_plan.release_eligible(tmp_path, event)


def test_a_coding_cookie_change_is_not_eligible(tmp_path, monkeypatch):
    """A `# coding:` change parses to an identical AST but runs different —
    two hunks is already ineligible; non-ASCII makes it doubly so."""
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    base_init = '# coding: utf-8\n__version__ = "1.0.0"\n"""café."""\n'
    head_init = ('# coding: latin-1\n__version__ = "1.0.1"\n"""café."""\n')
    event = _release_repo(
        tmp_path, {**_RELEASE_BUMP, "nora/__init__.py": head_init},
        base_over={"nora/__init__.py": base_init})
    assert not ci_plan.release_eligible(tmp_path, event)


def test_a_second_hunk_beside_the_version_bump_is_not_eligible(
    tmp_path, monkeypatch,
):
    """Even a comment/whitespace line next to the bump fails: release PRs
    change nothing else — that strictness is intended."""
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    head_init = '# touched\n__version__ = "1.0.1"\n'
    event = _release_repo(
        tmp_path, {**_RELEASE_BUMP, "nora/__init__.py": head_init},
        base_over={"nora/__init__.py": '__version__ = "1.0.0"\n'})
    assert not ci_plan.release_eligible(tmp_path, event)


def test_a_crlf_or_bom_version_line_is_not_eligible(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    for i, init in enumerate(
        ('__version__ = "1.0.1"\r\n', '\ufeff__version__ = "1.0.1"\n')
    ):
        root = tmp_path / str(i)
        event = _release_repo(
            root, {**_RELEASE_BUMP, "nora/__init__.py": init})
        assert not ci_plan.release_eligible(root, event)


def test_an_unrelated_branch_name_is_not_eligible(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    event = _release_repo(tmp_path, _RELEASE_BUMP)
    event["pull_request"]["head"]["ref"] = "feature/x"
    assert not ci_plan.release_eligible(tmp_path, event)


def _release_repo_with_symlink(root: Path, mode: int = 0o120000) -> dict:
    """Base/head where nora/__init__.py is a symlink (or a mode-100755 file):
    the raw diff is modification-only but the object is not a regular file."""
    def run(*args):
        return subprocess.run(["git", *args], cwd=root, check=True,  # noqa: S603
                              capture_output=True, text=True)
    root.mkdir(parents=True, exist_ok=True)
    run("init", "-q")
    run("config", "user.email", "t@t")
    run("config", "user.name", "t")
    for rel, content in {
        "pyproject.toml": '[project]\nversion = "1.0.0"\n',
        "uv.lock": '[[package]]\nname = "nora"\nversion = "1.0.0"\n',
        ".release-please-manifest.json": '{\n  ".": "1.0.0"\n}\n',
        "CHANGELOG.md": "# changelog\n",
        "real_v1.py": "X = 10\n", "real_v2.py": "X = 11\n",
    }.items():
        (root / rel).write_text(content)
    link = root / "nora/__init__.py"
    link.parent.mkdir(parents=True)
    if mode == 0o120000:
        link.symlink_to('__version__ = "1.0.0"')
        run("add", ".")
        run("commit", "-qm", "base")
        base = run("rev-parse", "HEAD").stdout.strip()
        link.unlink()
        link.symlink_to('__version__ = "1.0.1"')
    else:
        (root / "nora").mkdir(exist_ok=True)
        link.write_text('__version__ = "1.0.0"\n')
        run("add", ".")
        run("update-index", "--chmod=+x", "nora/__init__.py")
        run("commit", "-qm", "base")
        base = run("rev-parse", "HEAD").stdout.strip()
        link.write_text('__version__ = "1.0.1"\n')
    run("add", "-A")
    if mode != 0o120000:
        run("update-index", "--chmod=+x", "nora/__init__.py")
    run("commit", "-qm", "retarget")
    head = run("rev-parse", "HEAD").stdout.strip()
    return {"pull_request": {
        "base": {"sha": base},
        "head": {"sha": head, "ref": ci_plan.RELEASE_HEAD_REF,
                 "repo": {"full_name": "mikeng-io/nora"}},
    }}


def test_a_symlink_retarget_is_not_a_release_diff(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    event = _release_repo_with_symlink(tmp_path / "ln")
    assert not ci_plan.release_eligible(tmp_path / "ln", event)


def test_an_executable_release_file_is_not_eligible(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    event = _release_repo_with_symlink(tmp_path / "x", mode=0o100755)
    assert not ci_plan.release_eligible(tmp_path / "x", event)


@pytest.mark.parametrize("verdict", [1, ci_plan.ci_turn.LATER])
def test_a_release_commit_on_code_that_did_not_pass_runs_every_job(
    tmp_path, monkeypatch, verdict,
):
    pr_event = _release_repo(tmp_path, _RELEASE_BUMP)["pull_request"]
    (event := tmp_path / "event.json").write_text(json.dumps(
        {"before": pr_event["base"]["sha"], "after": pr_event["head"]["sha"]}))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    monkeypatch.setattr(ci_plan, "_release_verdict", lambda *_: verdict)
    assert ci_plan.main() == 0
    values = dict(
        line.split("=", 1) for line in (tmp_path / "output").read_text().splitlines())
    assert values["text_only"] == "false"
    assert {job for job, chosen in json.loads(values["plan"]).items() if chosen} == (
        set(ci_plan.JOBS) - {"codeql-python", "graph-reader-pins", "ory-journey"})
