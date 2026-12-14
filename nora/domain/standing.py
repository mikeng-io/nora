"""Keep one position per conversation. Separate configurable prompt budgets from database
ceilings so operators can tune folds without migrations.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from nora.domain.lineage import Lineage

#: Keep the absolute corruption guard aligned with the database check.
STANDING_BODY_CEILING_CHARS = 4000

#: Refuse overflow because silent truncation can drop the oldest unresolved position. It rides
#: every turn, and 1200 characters approach 1200 tokens in a CJK-heavy room.
DEFAULT_STANDING_MAX_CHARS = 1200

#: The default bound on the debrief's store calls, each bounded by it. It
#: lives here, beside the caps, so `StandingConfig` and `FirePath` share one
#: number: a number asserted in two places without a cross-check drifts.
DEFAULT_STANDING_STORE_TIMEOUT_SECONDS = 5.0

#: Budget a timeout for each store await: prior position, watermark batch read, media join and
#: revised position, counted by a test. Shared here so configuration need not import engagement.
STANDING_STORE_CALLS_PER_FOLD = 4

#: Begin or claim, assemble, remember, admit, and settle or retain unresolved IDs.
GRAPH_DEBRIEF_STORE_CALLS = 5

#: Use a higher fixed ceiling to catch configuration errors without constraining normal tuning.
WORKING_SET_CEILING_ITEMS = 20

#: Count bytes because PostgreSQL checks the encoded JSON text and multibyte characters vary in
#: size. A close, not exact, match to PostgreSQL's re-serialisation: enough for a typo backstop.
WORKING_SET_CEILING_BYTES = 2400

#: Filter expired items before rendering because stale findings should disappear even without a
#: sweep.
WORKING_SET_TTL_HOURS = 48.0

#: Give findings their own item budget so higher-priority commitments cannot crowd them out.
DEFAULT_WORKING_SET_MAX_ITEMS = 5

#: Keep the prior set on overflow because truncating could silently discard undelivered work.
DEFAULT_WORKING_SET_MAX_CHARS = 600


@dataclass(frozen=True, slots=True)
class WorkingSetItem:
    """A finding awaiting delivery. Code supplies the timestamp because the model cannot attest
    to when it was found.
    """

    what: str
    source: str
    # Epoch ms, the same clock `Standing.updated_at` uses.
    found_at: int
    bears_on: str | None = None

    def __post_init__(self) -> None:
        if not self.what or not self.what.strip():
            raise ValueError("a WorkingSetItem needs a what")
        if not self.source or not self.source.strip():
            raise ValueError("a WorkingSetItem needs a source")
        if self.found_at < 0:
            raise ValueError("found_at is never negative")
        if self.bears_on is not None and not self.bears_on.strip():
            # `None` is "no plan named"; a value has to be a real one, not a
            # second spelling of absence — the same argument
            # `last_folded_row_id`'s `None`-vs-`0` split makes.
            raise ValueError("bears_on is a plan or None, never a blank string")


def _working_set_payload(
    items: tuple[WorkingSetItem, ...],
) -> list[dict[str, object]]:
    """Share the mapping so stored fields cannot bypass the size ceiling."""
    return [
        {
            "what": item.what, "source": item.source,
            "found_at": item.found_at, "bears_on": item.bears_on,
        }
        for item in items
    ]


def working_set_to_json(items: tuple[WorkingSetItem, ...]) -> list[dict[str, object]]:
    """Supply the native value because the JSONB driver handles encoding."""
    return _working_set_payload(items)


def working_set_from_json(raw: object) -> tuple[WorkingSetItem, ...]:
    """Decode stored working sets defensively even though the column should never contain null."""
    if not isinstance(raw, list):
        return ()
    items: list[WorkingSetItem] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        what = entry.get("what")
        source = entry.get("source")
        found_at = entry.get("found_at")
        bears_on = entry.get("bears_on")
        if not isinstance(what, str) or not isinstance(source, str):
            continue
        if not isinstance(found_at, int):
            continue
        items.append(WorkingSetItem(
            what=what, source=source, found_at=found_at,
            bears_on=bears_on if isinstance(bears_on, str) else None,
        ))
    return tuple(items)


@dataclass(frozen=True, slots=True)
class Standing:
    """Key by platform and conversation so the position can join messages. Fold count never
    resets. Keep per-turn facts elsewhere because the next turn would overwrite them.
    """

    platform: str
    conversation_id: str
    body: str
    fold_count: int
    updated_at: int
    # Only None means never folded because a numeric sentinel could match a real row. Read from
    # after_id=0 on cold start.
    last_folded_row_id: int | None = None
    # An empty tuple covers rows without findings. Keep defaulted fields after required ones.
    working_set: tuple[WorkingSetItem, ...] = ()
    # Derive disclosure boundaries from citations in storage because the model cannot grant
    # visibility. compare=False keeps equality about content; a hand-built row is fail-closed.
    lineage: Lineage = field(default=Lineage(), compare=False)
    exclude_persons: tuple[str, ...] = field(default=(), compare=False)
    # None marks an unrevised optional section. Validate before construction so omitted and
    # blank sections remain distinct.
    hold_open: str | None = None
    i_owe: str | None = None

    def __post_init__(self) -> None:
        if not self.body or not self.body.strip():
            raise ValueError("a Standing needs a body")
        if len(self.body) > STANDING_BODY_CEILING_CHARS:
            raise ValueError(
                f"Standing.body is {len(self.body)} characters, over the "
                f"{STANDING_BODY_CEILING_CHARS}-character ceiling"
            )
        if self.fold_count < 0:
            raise ValueError("fold_count is never negative")
        if (self.last_folded_row_id is not None
                and self.last_folded_row_id < 1):
            # `None` means "never folded" and the read starts from the
            # beginning; `0` would be a second spelling of that state that
            # compares unequal to it, and messages ids start at 1 anyway.
            raise ValueError("last_folded_row_id is a row id or None")
        if len(self.working_set) > WORKING_SET_CEILING_ITEMS:
            raise ValueError(
                f"Standing.working_set holds {len(self.working_set)} items, "
                f"over the {WORKING_SET_CEILING_ITEMS}-item ceiling"
            )
        rendered_bytes = len(json.dumps(
            _working_set_payload(self.working_set),
        ).encode("utf-8"))
        if rendered_bytes > WORKING_SET_CEILING_BYTES:
            raise ValueError(
                f"Standing.working_set is {rendered_bytes} bytes rendered, "
                f"over the {WORKING_SET_CEILING_BYTES}-byte ceiling"
            )
        for name, value in (("hold_open", self.hold_open), ("i_owe", self.i_owe)):
            if value is not None and not value.strip():
                # Reject blank strings because None already represents an unrevised section.
                raise ValueError(
                    f"Standing.{name} is a section body or None, never a "
                    f"blank string"
                )
            if value is not None and len(value) > STANDING_BODY_CEILING_CHARS:
                raise ValueError(
                    f"Standing.{name} is {len(value)} characters, over the "
                    f"{STANDING_BODY_CEILING_CHARS}-character ceiling"
                )


@dataclass(frozen=True, slots=True)
class StandingHead:
    """Pair the head with its actual revision id. Leave the token absent on a broken chain
    because guessing could admit stale writes.
    """

    standing: Standing
    revision_id: str | None
