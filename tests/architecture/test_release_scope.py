"""Exercise release eligibility against real git history, not mocked subjects."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("release_scope", ROOT / "scripts/release_scope.py")
assert spec and spec.loader
scope = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scope)


def run(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True)  # noqa: S603


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run("init", "-q")
    run("config", "user.email", "test@example.invalid")
    run("config", "user.name", "Test")
    run("config", "core.hooksPath", "/dev/null")
    (tmp_path / "README.md").write_text("base")
    run("add", ".")
    run("commit", "-qm", "docs: initial")
    run("tag", "v1.0.0")
    return tmp_path


def commit(repo, path, subject):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("changed")
    run("add", ".")
    run("commit", "-qm", subject)


@pytest.mark.parametrize(
    "path,subject,expected",
    [
        ("docs/design/new-capability.md", "feat: propose a capability", False),
        ("docs/setup.md", "fix: clarify setup", False),
        ("README.md", "feat: decorate README", False),
        ("tests/test_new.py", "fix: improve test", False),
        (".github/workflows/ci.yml", "feat: add a check", False),
        ("scripts/ci_shards.py", "ci: use more machines", False),
        ("scripts/release_alert.py", "ci: say what failed", False),
        ("scripts/cite.py", "fix: a script of another name", True),
        ("nora/feature.py", "docs: describe a feature", True),
        ("nora/feature.py", "feat: implement a feature", True),
        ("nora/feature.py", "fix(feature)!: change runtime behavior", True),
        ("nora/doctrine/voice.md", "doctrine: change runtime voice", True),
        ("nora/skills/example/SKILL.md", "change: adjust runtime guidance", True),
        (".agents/skills/example/SKILL.md", "chore: update builder guidance", False),
        (".githooks/pre-commit", "chore: update hook", False),
        (".codex/config.toml", "chore: update agent config", False),
        (".mcp.json", "chore: update agent tools", False),
        ("SECURITY.md", "docs: clarify reporting", False),
        ("docs/x.md", "fix!: remove supported behavior", True),
        ("docs/x.md", "docs: milestone\n\nRelease-Bump: minor", False),
        ("unknown/new.py", "chore: add an unknown input", True),
        ("uv.lock", "security: update a vulnerable dependency", True),
    ],
)
def test_eligibility_follows_paths_not_commit_types(repo, path, subject, expected):
    commit(repo, path, subject)
    assert scope.eligible("v1.0.0") is expected


def test_no_image_takes_in_a_file_that_starts_no_release():
    recipes = [ROOT / "Dockerfile", *ROOT.glob("deploy/**/Dockerfile*")]
    taken = [word.removeprefix("./") for recipe in recipes
             for line in recipe.read_text().splitlines() if line.startswith("COPY ")
             for word in line.split()[1:-1]]
    assert "scripts/check_version_stamp.py" in taken
    assert not [path for path in taken
                if path in scope.NON_RUNTIME_FILES or path.startswith("scripts/ci_")
                or path.rstrip("/") in ("", ".", "scripts")
                or (path.startswith("scripts/") and "*" in path)]


def test_later_docs_do_not_release_after_the_previous_range_is_published(repo):
    commit(repo, "nora/feature.py", "feat: implement a feature")
    commit(repo, "docs/feature.md", "docs: describe the feature")
    assert scope.eligible("v1.0.0")
    run("tag", "v1.1.0")
    commit(repo, "docs/design/future.md", "feat: describe future work")
    assert not scope.eligible("v1.1.0")


def test_failed_history_read_never_grants_release(repo):
    with pytest.raises(subprocess.CalledProcessError):
        scope.eligible("missing-tag")


def test_git_generated_revert_of_released_runtime_code_qualifies(repo):
    commit(repo, "nora/feature.py", "feat: implement a feature")
    run("tag", "v1.1.0")
    run("revert", "--no-edit", "HEAD")
    assert scope.eligible("v1.1.0")


@pytest.mark.parametrize(
    "path",
    [
        ".dockerignore",
        "scripts/check_version_stamp.py",
        "scripts/release_bundle.py",
        "scripts/gen_version_manifest.py",
        "scripts/build-image.sh",
        "config.example.toml",
        "identity.example.toml",
        "alembic.ini",
    ],
)
def test_shipped_and_build_inputs_qualify(repo, path):
    commit(repo, path, "fix: repair a runtime input")
    assert scope.eligible("v1.0.0")


@pytest.mark.parametrize(
    "path",
    [
        "nora/documents/catalog-prompt.md",
        "nora/prompts/reflection/passes/wake.md",
        "nora/prompts/reflection/10_evidence.md",
        "nora/prompts/reflection/checks/doctrine-check.md",
    ],
)
def test_model_prompt_inputs_are_runtime_code(repo, path):
    commit(repo, path, "fix: correct a runtime prompt")
    assert scope.eligible("v1.0.0")


def test_generated_metadata_is_excluded_but_a_release_subject_on_other_work_is_not(repo):
    for path in scope.METADATA_FILES:
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("version metadata")
    run("add", ".")
    run("commit", "-qm", "chore(master): release 1.0.1")
    assert not scope.eligible("v1.0.0")
    commit(repo, "nora/ordinary.py", "chore(master): release 1.0.2")
    assert scope.eligible("v1.0.0")


def test_docs_only_merge_is_excluded(repo):
    run("switch", "-qc", "docs-topic")
    commit(repo, "docs/new.md", "docs: add guidance")
    run("switch", "-q", "master")
    run("merge", "--no-ff", "docs-topic", "-m", "merge: add guidance")
    assert not scope.eligible("v1.0.0")


def docs_branch_that_took_master_in(repo):
    """A documents branch brings released code in from master, then lands after that release."""
    run("switch", "-qc", "docs-topic")
    commit(repo, "docs/new.md", "docs: add guidance")
    run("switch", "-q", "master")
    commit(repo, "nora/feature.py", "feat: implement a feature")
    run("tag", "v1.1.0")
    run("switch", "-q", "docs-topic")
    run("merge", "--no-ff", "master", "-m", "chore: bring master into the guide")
    run("switch", "-q", "master")
    run("merge", "--no-ff", "docs-topic", "-m", "Merge pull request #1 from docs-topic")


def test_docs_branch_that_took_released_code_in_from_master_is_excluded(repo):
    docs_branch_that_took_master_in(repo)
    assert not scope.eligible("v1.1.0")


def test_change_taken_back_before_its_release_is_excluded(repo):
    commit(repo, "nora/feature.py", "feat: implement a feature")
    run("revert", "--no-edit", "HEAD")
    assert not scope.eligible("v1.0.0")


def test_shipped_change_beside_such_a_docs_branch_still_qualifies(repo):
    docs_branch_that_took_master_in(repo)
    commit(repo, "nora/feature_two.py", "docs: describe a feature")
    assert scope.eligible("v1.1.0")


def test_shipped_change_made_inside_a_merge_from_master_qualifies(repo):
    docs_branch_that_took_master_in(repo)
    run("switch", "-qc", "docs-again")
    commit(repo, "docs/more.md", "docs: add more")
    run("switch", "-q", "master")
    commit(repo, "docs/other.md", "docs: add another")
    run("switch", "-q", "docs-again")
    run("merge", "--no-ff", "--no-commit", "master")
    (repo / "nora/feature.py").write_text("changed while merging")
    run("add", ".")
    run("commit", "-qm", "chore: bring master into the guide")
    run("switch", "-q", "master")
    run("merge", "--no-ff", "docs-again", "-m", "Merge pull request #2 from docs-again")
    assert scope.eligible("v1.1.0")


def test_runtime_rename_into_docs_still_qualifies(repo):
    commit(repo, "nora/input.md", "fix: add runtime input")
    run("tag", "v1.1.0")
    (repo / "docs").mkdir()
    run("mv", "nora/input.md", "docs/input.md")
    run("commit", "-qm", "chore: move input")
    assert scope.eligible("v1.1.0")
