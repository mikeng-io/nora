"""Which approved baseline the reader census compares a PR base against.

A base with the pins file is compared against that file. A base without it is
the bootstrap case only when it descends from the bootstrap commit and no commit
in its history ever held a pins file, so a base branch that moved forward for an
unrelated merge keeps the bootstrap inventory, while an unrelated base, or one
that carried the pins and dropped them, cannot launder the census.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from tests.architecture import test_graph_query_reader_allowlist as census
from tests.architecture.graph_reader_sources import (
    GRAPH_SCHEMA,
    bootstrap_fallback,
    first_landing,
)
from tests.architecture.test_graph_query_reader_allowlist import (
    _BOOTSTRAP,
    _CENSUS_MERGE,
    _OPEN,
    _PINNED,
    _PINS,
    _ROOT,
    _base_pins,
    _read_pins,
    _require_shrink,
)

# A later base branch tip: no pins file, and the bootstrap commit is its ancestor.
_MOVED_BASE = "3d610920b8b5ef94f41ce4978368761659b392c3"
# A commit of this branch that carries the pins file.
_PINNED_BASE = "4130e7c215dfc44a3e25bdcd428dbb72224ff4a6"


def test_a_moved_base_without_pins_uses_the_bootstrap_inventory():
    assert _base_pins(_MOVED_BASE) == _base_pins(_BOOTSTRAP)
    assert _base_pins(_MOVED_BASE, _OPEN) == _base_pins(_BOOTSTRAP, _OPEN)


def test_a_base_without_pins_that_does_not_descend_from_the_bootstrap_has_no_baseline():
    # The bootstrap commit's own parent: no pins file, not a descendant.
    with pytest.raises(AssertionError, match="no approved graph query reader baseline"):
        _base_pins(_CENSUS_MERGE)


def test_a_base_with_pins_is_compared_against_its_file_and_cannot_grow():
    stored = subprocess.run(  # noqa: S603 — a fixed commit and a repository path.
        ["git", "show", f"{_PINNED_BASE}:{_PINS.relative_to(_ROOT)}"],
        cwd=_ROOT, capture_output=True, text=True, timeout=10, check=True,
    ).stdout
    base = _base_pins(_PINNED_BASE)
    assert base == stored
    entries = json.loads(base)
    grown = [*entries, {**entries[0], "symbol": "generated_new_reader", "count": 1}]
    with pytest.raises(AssertionError):
        _require_shrink(_read_pins(json.dumps(grown)), _read_pins(base))


@pytest.fixture
def history(tmp_path):
    """A synthetic repository: bootstrap, a later tip that never held the pins,
    a tip that held them and then dropped them, and an unrelated root."""
    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 — fixed Git commands in a temporary repository.
            ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=tmp_path, capture_output=True, text=True, timeout=10, check=True,
        ).stdout.strip()

    def commit(name: str, path: str = "generated.txt", body: str | None = None) -> str:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body or name)
        git("add", "-A")
        git("commit", "-q", "-m", name)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "user.name", "Fixture")
    bootstrap = commit("bootstrap")
    moved = commit("moved")
    commit("pinned", _PINNED[0], "[]")
    git("rm", "-q", _PINNED[0])
    git("commit", "-q", "-m", "dropped")
    dropped = git("rev-parse", "HEAD")
    git("checkout", "-q", "--orphan", "unrelated")
    unrelated = commit("unrelated")
    return tmp_path, bootstrap, moved, dropped, unrelated


def test_only_a_never_pinned_descendant_takes_the_bootstrap_inventory(history):
    root, bootstrap, moved, dropped, unrelated = history
    assert bootstrap_fallback(moved, _PINNED, bootstrap, root)
    assert not bootstrap_fallback(dropped, _PINNED, bootstrap, root)
    assert not bootstrap_fallback(unrelated, _PINNED, bootstrap, root)


def test_a_base_that_dropped_its_pins_has_no_baseline(history, monkeypatch):
    root, bootstrap, _, dropped, _ = history
    monkeypatch.setattr(census, "_ROOT", root)
    monkeypatch.setattr(census, "_BOOTSTRAP", bootstrap)
    with pytest.raises(AssertionError, match="no approved graph query reader baseline"):
        _base_pins.__wrapped__(dropped, root / _PINNED[0])


@pytest.fixture
def landing(tmp_path):
    """A pre-graph base, a base that held the graph schema, the head that adds the pins,
    and an unrelated root."""
    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 — fixed Git commands in a temporary repository.
            ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=tmp_path, capture_output=True, text=True, timeout=10, check=True,
        ).stdout.strip()

    def commit(name: str, path: str = "generated.txt", body: str | None = None) -> str:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body or name)
        git("add", "-A")
        git("commit", "-q", "-m", name)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "user.name", "Fixture")
    base = commit("pre-graph")
    graph = commit("graph", GRAPH_SCHEMA)
    head = commit("pinned", _PINNED[0], "[]")
    empty = git("hash-object", "-t", "tree", "/dev/null")
    unrelated = git("commit-tree", empty, "-m", "unrelated")
    return tmp_path, base, graph, head, unrelated


def test_only_a_pre_graph_ancestor_is_a_first_landing(landing):
    root, base, graph, head, unrelated = landing
    markers = (*_PINNED, GRAPH_SCHEMA)
    assert first_landing(base, markers, head, root)
    assert not first_landing(graph, markers, head, root)
    assert not first_landing(unrelated, markers, head, root)


def test_a_first_landing_takes_the_heads_own_pins(landing, monkeypatch):
    root, base, graph, head, _ = landing
    monkeypatch.setattr(census, "_ROOT", root)
    monkeypatch.setattr(census, "_BOOTSTRAP", head)
    assert _base_pins.__wrapped__(base, root / _PINNED[0]) == "[]"
    with pytest.raises(AssertionError, match="no approved graph query reader baseline"):
        _base_pins.__wrapped__(graph, root / _PINNED[0])
