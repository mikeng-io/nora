"""Workers replace their entire checkpoint so corrections leave no stale plans. Keep confirmed
outputs separately because only successful tool results prove that a document or file exists.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

#: Items per list, and characters per item: past either, `checkpoint_update` is `bad_arguments`
#: and nothing is replaced. A checkpoint is a place-keeper, not a log.
MAX_ITEMS = 8
MAX_ITEM_CHARS = 160

#: The worker's four lists, in the order every renderer writes them.
SECTIONS: tuple[str, ...] = ("done", "doing", "next", "decisions")

#: Files kept (exported `to="keep"`) that a row remembers, each cut to this on one line.
MAX_KEPT_FILES = 40
MAX_KEPT_CHARS = 200


@dataclass(frozen=True)
class Checkpoint:
    """What the worker last wrote about its own progress: its words, unchecked."""

    done: tuple[str, ...] = ()
    doing: tuple[str, ...] = ()
    next: tuple[str, ...] = ()
    decisions: tuple[str, ...] = ()
    at: datetime | None = None

    def section(self, name: str) -> tuple[str, ...]:
        return getattr(self, name)  # type: ignore[no-any-return]

    @property
    def empty(self) -> bool:
        return not any(self.section(s) for s in SECTIONS)


@dataclass(frozen=True)
class Outputs:
    """Confirmed outputs and model rounds from execution. Include document titles only where the
    reader could look them up.
    """

    documents: tuple[tuple[str, str], ...] = ()
    kept_files: tuple[str, ...] = ()
    rounds: int | None = None

    @property
    def empty(self) -> bool:
        return not self.documents and not self.kept_files and not self.rounds


def parse_lists(**raw: object) -> tuple[dict[str, tuple[str, ...]], str]:
    """Normalize four lists of one-line strings or return an empty result and a problem. Reject
    oversized plans because truncation changes the worker's instructions.
    """
    out: dict[str, tuple[str, ...]] = {}
    for name in SECTIONS:
        value = raw.get(name)
        if not isinstance(value, list) or not all(isinstance(i, str) for i in value):
            return {}, f"`{name}` must be a list of strings"
        items = tuple(one for one in (" ".join(i.split()) for i in value) if one)
        if len(items) > MAX_ITEMS:
            return {}, f"`{name}` has too many items; shorten the list"
        for item in items:
            if len(item) > MAX_ITEM_CHARS:
                return {}, f"an item in `{name}` is too long; shorten it"
        out[name] = items
    return out, ""


def row_payload(
    checkpoint: Checkpoint | None, kept_files: tuple[str, ...], sources: Any = None,
) -> dict[str, Any]:
    """The checkpoint as JSON-shaped data for `compute_jobs.checkpoint`: the worker's lists
    (lists, never tuples, so the row reads back the same from either store) and, written by
    code, the kept files and what the worker had looked into, as a record stores its sources."""
    out: dict[str, Any] = {s: list(checkpoint.section(s)) for s in SECTIONS} if checkpoint else {}
    out["kept_files"] = [f[:MAX_KEPT_CHARS] for f in kept_files[:MAX_KEPT_FILES]]
    if sources is not None:
        out["sources"] = sources
    return out


def read_row(
    payload: Mapping[str, Any] | None, at: datetime | None,
) -> tuple[Checkpoint | None, tuple[str, ...]]:
    """`(the worker's checkpoint, the kept files)` from a row. A row with no checkpoint
    (`None`) or one holding junk reads as nothing, never as an error."""
    if not isinstance(payload, Mapping):
        return None, ()
    kept_raw = payload.get("kept_files")
    kept = tuple(str(f) for f in kept_raw) if isinstance(kept_raw, list) else ()
    lists: dict[str, tuple[str, ...]] = {}
    for name in SECTIONS:
        raw = payload.get(name)
        lists[name] = tuple(str(i) for i in raw) if isinstance(raw, list) else ()
    checkpoint = Checkpoint(at=at, **lists)
    return (None if checkpoint.empty else checkpoint), kept
