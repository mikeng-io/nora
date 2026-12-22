"""Files a recorded test opened or listed decide which edits select it."""

import subprocess

import pytest

from scripts import affected_tests as selector
from scripts.fixture_record import RECORD_NAME, FixtureUsage
from scripts.testmon_record import dep_hash
from tests.unit.test_affected_selection import (
    _CONSUMER,
    _EMPTY,
    _PEER,
    _SOURCE,
    _executed,
    _repo,
)
from tests.unit.test_fixture_record import run_mini_record

_TREE_CHECK = "tests/architecture/test_tree.py"


def test_unattributed_repo_read_forces_all(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {
        _CONSUMER: _EMPTY,
        "conftest.py": """
            from pathlib import Path
            from threading import Thread

            def pytest_sessionstart():
                worker = Thread(target=(Path("nora") / "source.py").read_text)
                worker.start()
                worker.join()
        """,
    })
    run_mini_record(repo)
    _executed(monkeypatch)
    assert selector.select([_SOURCE], repo) == selector.ALL


@pytest.mark.parametrize(("operation", "path", "reader", "wanted"), [
    ("add", "nora/a/new.py", "nora/a", _CONSUMER),
    ("add", "nora/a/new/deep/file.py", "nora/a", _CONSUMER),
    ("edit", "nora/a/b.py", "nora/a", None),
    ("edit", "nora/a/b.py", "open", _CONSUMER),
    ("add", "nora/a/new.py", "process", _TREE_CHECK),
    ("edit", "nora/a/b.py", "tmp", _PEER),
    ("delete", "nora/a/b.py", "nora/a", _CONSUMER),
    ("remove-tree", "nora/a/deep/file.py", "nora/a", _CONSUMER),
    ("edit", "nora/a/b.py", "nora", _PEER),
    ("edit", "nora/a/b.py", ".", _PEER),
    ("add", "new.data", ".", _CONSUMER),
    ("delete", "old.data", ".", _CONSUMER),
    ("edit", "old.data", ".", None),
    ("rename", "nora/a/deep/file.py", "nora/a", _CONSUMER),
], ids=["added-child", "new-subpackage", "unopened-child", "opened-file", "repo-wide",
        "temp-only", "deleted-module", "removed-subpackage", "no-grandparent",
        "no-root-for-nested-edit", "root-add", "root-delete", "root-edit", "rename"])
def test_recorded_reads_select_only_affected_tests(
    tmp_path, monkeypatch, operation, path, reader, wanted,
):
    # Encode the dynamically resolved paths as pieces to bypass the static reader.
    listing = '''
        import os
        import subprocess
        from pathlib import Path
        def test_reader(tmp_path):
            path = Path("".join(map(chr, {codes!r})))
            {body}
    '''
    def source(kind):
        target, body = {
            "open": ("nora/a/b.py", "assert path.read_bytes() == b''"),
            "process": (".", 'subprocess.run(["git", "ls-files"], cwd=Path.cwd(), check=True)'),
            "tmp": (".", 'assert list(tmp_path.iterdir()) == []'),
        }.get(kind, (kind, "for entry in os.scandir(path): entry.stat()"))
        return listing.format(codes=list(map(ord, target)), body=body)

    repo = _repo(tmp_path, {
        "nora/a/__init__.py": "", "nora/a/b.py": "",
        "nora/a/deep/file.py": "", "old.data": "original",
        ".gitignore": ".fixture-usage.json\n__pycache__/\n.pytest_cache/\n",
        _CONSUMER: source(reader),
        _PEER: source("open") if wanted == _PEER else _EMPTY,
        _TREE_CHECK: source(reader),
        "tests/architecture/__init__.py": "",
    })

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)  # noqa: S603

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "initial")
    run_mini_record(repo)
    target = repo / path
    if operation == "rename":
        destination = repo / "nora/renamed"
        destination.mkdir()
        (destination / "__init__.py").touch()
        target.rename(destination / "file.py")
    elif operation in {"delete", "remove-tree"}:
        target.unlink()
    else:
        for directory in reversed(target.parents):
            if directory.is_relative_to(repo) and not directory.is_dir():
                directory.mkdir()
                (directory / "__init__.py").touch()
        target.write_text("VALUE = 2")
    _executed(monkeypatch)
    paths = selector.git_changed_paths(repo, "HEAD", include_worktree=True)
    expected = [_TREE_CHECK, wanted] if wanted == _CONSUMER else [wanted] if wanted else []
    assert selector.select(paths, repo) == expected
    if reader == "process":
        # Compare below schema admission, where the selector uses the recorded reads.
        usage = FixtureUsage.read(repo / RECORD_NAME, dep_hash(repo))
        usage.reads[wanted].causes.clear()
        state = selector.FixtureState(repo, usage)
        monkeypatch.setattr(selector, "_fixture_state", lambda repo: state)
        assert selector.select(paths, repo) == [wanted]
