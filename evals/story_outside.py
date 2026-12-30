"""The outside world of an invented story, in the form a case's `world` has today."""

from __future__ import annotations

from pathlib import Path
from typing import Any

FILE = "outside.yaml"


def outside_bytes(directory: Path) -> bytes:
    """What of the story the outside world is made of, so that the story's digest covers it."""
    path = directory / FILE
    return path.read_bytes() if path.is_file() else b""


def outside_world(_directory: Path) -> dict[str, Any]:
    """The case world that answers as the story's outside does.

    None is made of it yet, so whatever Nora asks for outside is refused and counted.
    """
    return {}
