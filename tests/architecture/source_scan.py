"""The part of Nora's code a check has to parse: the modules that contain what it looks for."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def trees(*names: str, root: Path = ROOT) -> Iterator[tuple[str, ast.Module]]:
    """Each module under `nora/` whose text holds one of `names`, by its path, parsed.

    A name in a tree is in the text too, so no other module can match, and parsing is the cost.
    Nothing is kept between calls: a read belongs to the test that made it.
    """
    for path in sorted((root / "nora").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if any(name in source for name in names):
            yield path.relative_to(root).as_posix(), ast.parse(source)
