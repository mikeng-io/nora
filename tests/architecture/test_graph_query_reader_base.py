"""Which approved baseline the reader census compares a PR base against.

A base with the pins file is compared against that file. A base without it is
the bootstrap case only when it descends from the bootstrap commit, so a base
branch that moved forward for an unrelated merge keeps the bootstrap
inventory, and an unrelated base cannot launder the census by omitting the file.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from tests.architecture.test_graph_query_reader_allowlist import (
    _BOOTSTRAP,
    _CENSUS_MERGE,
    _OPEN,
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
