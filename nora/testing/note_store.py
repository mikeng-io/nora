"""Avoid infra imports. Match SQL refusals so stale heads cannot advance. Hide cross-unit existence
with the same None as a miss. Validate note and first revision before atomic insertion. Search
current bodies only. Python literal matching cannot exercise SQL wildcard escaping. Expose
dictionaries for states the public port cannot create."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from nora.domain.notes import (
    MERGE_FORWARD_HOPS,
    Note,
    NoteRevision,
    NoteSupersedeReason,
    RetiredNoteError,
    SourceRef,
    StaleNoteHeadError,
    merged_source_refs,
    note_handle,
    proactive_row_forwarded_is_moved,
    tag_path_progressed_since_wake,
)
from nora.domain.reminders import (
    CANCELLED_DUPLICATE_NOTE,
    CANCELLED_NOTE_MOVED,
    OPEN_STATES,
    PROACTIVE_KIND,
    Reminder,
    ReminderState,
)
from nora.testing.reminders import FakeReminderStore


def _like_matches(body: str, query: str) -> bool:
    """Match literal text case-insensitively. Python containment needs no wildcard escaping."""
    return query.lower() in body.lower()


def _looks_like_an_id(value: str) -> bool:
    """Reject blank IDs only. Counter-based IDs cannot enforce PostgreSQL UUID validation."""
    return bool(value and value.strip())


def _refuse_if_retired(note: Note) -> None:
    """Only open notes accept revisions."""
    if note.retired_at is not None:
        raise RetiredNoteError(
            f"note {note.id} was retired ({note.retire_reason}) — read the "
            f"notebook again",
            observed_head=note.head_revision_id,
            retire_reason=note.retire_reason,
            replaced_by=note.replaced_by,
        )


def _open_proactive_row(reminders: FakeReminderStore, note_id: str) -> Reminder | None:
    """Find the unique pending or firing proactive row for a note, or None."""
    for r in reminders._rows.values():
        if (
            r.kind == PROACTIVE_KIND and r.state.value in OPEN_STATES
            and (r.payload or {}).get("note_id") == note_id
        ):
            return r
    return None


def _keep_open_reminder(a: Reminder, b: Reminder) -> tuple[Reminder, Reminder]:
    """Prefer firing rows, then earliest due time, creation time and ID as in SQL."""
    a_firing = a.state is ReminderState.FIRING
    b_firing = b.state is ReminderState.FIRING
    if a_firing != b_firing:
        return (a, b) if a_firing else (b, a)
    key = (a.due_at, a.created_at, a.id), (b.due_at, b.created_at, b.id)
    return (a, b) if key[0] <= key[1] else (b, a)


@dataclass
class InMemoryNoteStore:
    """Build a domain-only note store without an engine."""

    notes: dict[str, Note] = field(default_factory=dict)
    revisions: dict[str, NoteRevision] = field(default_factory=dict)
    # None skips reminder reconciliation because this store cannot infer existing reminders. Pass
    # the same reminder store to both sides to model a shared database.
    reminders: FakeReminderStore | None = None
    _ids: itertools.count[int] = field(default_factory=lambda: itertools.count(1))

    # Use deterministic UUID-shaped IDs because identifier screening rejects UUIDs but would miss
    # counters. Random IDs would prevent reproduction.
    @staticmethod
    def _shaped_id(n: int, kind: str) -> str:
        return f"{n:08x}-0000-4000-8000-{ord(kind[0]):012x}"

    async def create(
        self,
        *,
        unit: str,
        title: str,
        description: str,
        uncertainty: str,
        closing_condition: str,
        established_in: str,
        body: str,
        established_by: str,
        now_ms: int,
        anchor_date: int | None = None,
        anchor_entity_ids: tuple[str, ...] = (),
        object_refs: tuple[SourceRef, ...] = (),
        # Preserve first-revision provenance. Tag writes have no instruction digest while Cognition
        # writes may supply one.
        instruction_sha256: str | None = None,
        model: str | None = None,
        receipt: Any = None,
    ) -> Note:
        """See the module docstring's (3): both objects are built before either
        is stored, so a refused note leaves no half-written revision behind."""
        note_id = self._shaped_id(next(self._ids), "note")
        revision_id = self._shaped_id(next(self._ids), "rev")
        note = Note(
            id=note_id, unit=unit, title=title, description=description,
            uncertainty=uncertainty, closing_condition=closing_condition,
            established_in=established_in, created_at=now_ms,
            head_revision_id=revision_id, anchor_date=anchor_date,
            anchor_entity_ids=tuple(anchor_entity_ids),
            object_refs=tuple(object_refs),
        )
        revision = NoteRevision(
            id=revision_id, note_id=note_id, body=body, parent_revision_id=None,
            written_at=now_ms, established_by=established_by,
            instruction_sha256=instruction_sha256, model=model,
        )
        self.notes[note_id] = note
        self.revisions[revision_id] = revision
        if receipt is not None:
            await receipt(None, note)
        return note

    async def standing(self, *, unit: str) -> tuple[Note, ...]:
        """Return all standing notes oldest first by creation time then ID. Insertion order can
        differ from SQL when writes arrive out of order."""
        live = [
            n for n in self.notes.values()
            if n.unit == unit and n.is_standing
        ]
        live.sort(key=lambda n: (n.created_at, n.id))
        return tuple(live)

    async def successor(self, *, unit: str, note_id: str) -> Note | None:
        """`SqlNoteStore.successor`: the open note a `retired-merged` chain
        ends on, or `None`."""
        current = note_id
        for _ in range(MERGE_FORWARD_HOPS):
            note = self.notes.get(current)
            if note is None or note.unit != unit:
                return None
            if note.retired_at is None:
                return note if current != note_id else None
            if (note.retire_reason != NoteSupersedeReason.RETIRED_MERGED
                    or note.replaced_by is None):
                return None
            current = note.replaced_by
        return None

    async def merged_successor_by_title(
        self, *, unit: str, title: str,
    ) -> Note | None:
        """`SqlNoteStore.merged_successor_by_title`: exactly one open note the
        merged notes of this title forward to, or `None`."""
        wanted = note_handle(title)
        found: dict[str, Note] = {}
        for note in list(self.notes.values()):
            if (note.unit != unit
                    or note.retire_reason != NoteSupersedeReason.RETIRED_MERGED
                    or note_handle(note.title) != wanted):
                continue
            survivor = await self.successor(unit=unit, note_id=note.id)
            if survivor is not None:
                found[survivor.id] = survivor
        return next(iter(found.values())) if len(found) == 1 else None

    async def read(
        self, *, unit: str, note_id: str,
    ) -> tuple[Note, NoteRevision] | None:
        """The note and its HEAD revision, or `None` — including `None` for a
        note in another unit (module docstring (2)). Retired notes stay
        readable: retirement is a status change, not a delete."""
        note = self.notes.get(note_id)
        if note is None or note.unit != unit:
            return None
        return note, self.revisions[note.head_revision_id]

    async def append_revision(
        self,
        *,
        unit: str,
        note_id: str,
        body: str,
        parent_revision_id: str,
        established_by: str,
        now_ms: int,
        instruction_sha256: str | None = None,
        model: str | None = None,
        evidence_room: str | None = None,
        object_refs: tuple[SourceRef, ...] | None = None,
        receipt: Any = None,
    ) -> NoteRevision:
        """Reject stale heads. Return no observed head for absent or cross-unit notes to hide
        existence. Ignore evidence_room because the fake has no cited messages to derive lineage
        beyond origin."""
        note = self.notes.get(note_id)
        if note is None or note.unit != unit:
            raise StaleNoteHeadError(
                f"note {note_id} is not in unit {unit!r} — "
                f"read it again",
                observed_head=None,
            )
        _refuse_if_retired(note)
        if note.head_revision_id != parent_revision_id:
            raise StaleNoteHeadError(
                f"note {note_id} changed under you: this revision was written "
                f"against {parent_revision_id}, the head is "
                f"{note.head_revision_id} — read it again",
                observed_head=note.head_revision_id,
            )
        revision = NoteRevision(
            id=self._shaped_id(next(self._ids), "rev"), note_id=note_id, body=body,
            parent_revision_id=parent_revision_id, written_at=now_ms,
            established_by=established_by,
            instruction_sha256=instruction_sha256, model=model,
        )
        self.revisions[revision.id] = revision
        self.notes[note_id] = replace(
            note, head_revision_id=revision.id,
            object_refs=(
                tuple(object_refs)
                if object_refs is not None else note.object_refs))
        if receipt is not None:
            await receipt(None, revision)
        return revision

    async def search(
        self, *, unit: str, query: str, limit: int,
    ) -> tuple[tuple[Note, str], ...]:
        """Search only current standing heads in the unit so superseded text cannot match. Return
        nothing for nonpositive limits because a negative slice would still return rows."""
        if limit <= 0 or not query.strip():
            return ()
        hits: list[tuple[Note, str]] = []
        for note in await self.standing(unit=unit):
            body = self.revisions[note.head_revision_id].body
            if _like_matches(body, query):
                hits.append((note, body))
        return tuple(hits[:limit])

    async def revision_chain(
        self, *, unit: str, note_id: str,
    ) -> tuple[NoteRevision, ...]:
        """`SqlNoteStore.revision_chain`: every revision of one note, oldest
        first (`written_at`, then `id`); `()` when the note is not reachable
        from `unit`."""
        note = self.notes.get(note_id)
        if note is None or note.unit != unit:
            return ()
        chain = [r for r in self.revisions.values() if r.note_id == note_id]
        chain.sort(key=lambda r: (r.written_at, r.id))
        return tuple(chain)

    async def supersede(
        self,
        *,
        key: str,
        target: str,
        replaced_by: str | None,
        because: str,
        source: str | None,
        now_ms: int,
        expected_head: str | None = None,
    ) -> int:
        """Return zero for a changed expected head. Enforce refusals independently because callers
        may bypass domain validation. Only facts can store supersession sources."""
        if source is not None:
            # Refuse citations rather than silently losing them. Revision history closes a note and
            # there is no URL column.
            raise ValueError(
                f"InMemoryNoteStore.supersede cannot record a supersession source "
                f"({source!r}): `note` has no column for one. What closed a "
                f"note is its revision history, not a citation — the fact tier "
                f"needs `source` because a contradicting source IS the warrant "
                f"there, and the port carries it for that tier, not this one."
            )
        if because not in NoteSupersedeReason.ALL:
            raise ValueError(
                f"InMemoryNoteStore.supersede got because={because!r}; the "
                f"note tier's vocabulary is {NoteSupersedeReason.ALL}"
            )
        if replaced_by is not None and not _looks_like_an_id(replaced_by):
            raise ValueError(
                f"InMemoryNoteStore.supersede got a malformed replaced_by "
                f"{replaced_by!r}. A caller bug, not an absent row."
            )
        note = self.notes.get(target)
        if note is None or note.unit != key or note.retired_at is not None:
            return 0
        if expected_head is not None and note.head_revision_id != expected_head:
            return 0
        self.notes[target] = replace(
            note, retired_at=now_ms, replaced_by=replaced_by,
            retire_reason=because,
        )
        return 1

    async def merge_into(
        self,
        *,
        unit: str,
        survivor_id: str,
        survivor_head: str,
        duplicate_id: str,
        duplicate_head: str,
        body: str,
        anchor_date: int | None,
        revisit_at: int,
        reset_strikes: bool,
        established_by: str,
        now_ms: int,
        instruction_sha256: str | None = None,
        model: str | None = None,
        on_reminder_outcome: Callable[[str], None] | None = None,
    ) -> NoteRevision:
        """Check both heads before either mutation for atomicity. When reminders are wired, repoint
        or cancel open rows in the same fold to prevent double firing. Unwired stores cannot
        prove reminder behavior."""
        if survivor_id == duplicate_id:
            raise ValueError("a note cannot be folded into itself")
        revision = NoteRevision(
            id=self._shaped_id(next(self._ids), "rev"), note_id=survivor_id,
            body=body, parent_revision_id=survivor_head, written_at=now_ms,
            established_by=established_by,
            instruction_sha256=instruction_sha256, model=model,
        )
        for note_id, head in (
            (survivor_id, survivor_head), (duplicate_id, duplicate_head),
        ):
            note = self.notes.get(note_id)
            if (
                note is None or note.unit != unit
                or note.retired_at is not None
                or note.head_revision_id != head
            ):
                raise StaleNoteHeadError(
                    f"note {note_id} moved or retired before the fold — read "
                    f"it again",
                    observed_head=None,
                )
        survivor = self.notes[survivor_id]
        refs = merged_source_refs(survivor.object_refs, self.notes[duplicate_id].object_refs)
        self.revisions[revision.id] = revision
        self.notes[survivor_id] = replace(
            survivor, head_revision_id=revision.id, anchor_date=anchor_date,
            object_refs=refs, revisit_at=revisit_at,
            strikes=0 if reset_strikes else survivor.strikes,
        )
        self.notes[duplicate_id] = replace(
            self.notes[duplicate_id], retired_at=now_ms,
            replaced_by=survivor_id,
            retire_reason=NoteSupersedeReason.RETIRED_MERGED,
        )
        # Shared contract fixtures omit this collaborator. Verify reminder behavior separately in
        # the fake and SQL stores.
        reminders = self.reminders
        if reminders is not None:
            self._repoint_proactive_rows(
                reminders, survivor_id=survivor_id, duplicate_id=duplicate_id,
                duplicate_head=duplicate_head, revision_id=revision.id,
                now_ms=now_ms, on_reminder_outcome=on_reminder_outcome,
            )
        return revision

    def _chain_by_id(self, note_id: str) -> dict[str, tuple[str | None, str]]:
        """Return the full chain for wake progress and forwarding checks."""
        return {
            r.id: (r.parent_revision_id, r.established_by)
            for r in self.revisions.values() if r.note_id == note_id
        }

    def _chain_pairs(self, note_id: str) -> list[tuple[int, str]]:
        """Supply the survivor chain as written_at and established_by pairs."""
        return [
            (r.written_at, r.established_by)
            for r in self.revisions.values() if r.note_id == note_id
        ]

    def _repoint_proactive_rows(
        self, reminders: FakeReminderStore, *, survivor_id: str,
        duplicate_id: str, duplicate_head: str, revision_id: str,
        now_ms: int, on_reminder_outcome: Callable[[str], None] | None,
    ) -> None:
        """Match SQL ordering synchronously so no insert can race the read and write."""
        # The caller already narrowed reminders. Pass that value to avoid another None check or
        # assertion.
        d_row = _open_proactive_row(reminders, duplicate_id)
        if d_row is None:
            return
        fired_at = datetime.fromtimestamp(now_ms / 1000, tz=UTC)
        if d_row.state is not ReminderState.FIRING:
            revision_id_linked = (d_row.payload or {}).get("revision_id")
            moved = proactive_row_forwarded_is_moved(
                duplicate_head=duplicate_head,
                duplicate_chain=self._chain_by_id(duplicate_id),
                revision_id=revision_id_linked,
                created_at_ms=int(d_row.created_at.timestamp() * 1000),
                survivor_chain=self._chain_pairs(survivor_id),
            )
            if moved:
                reminders._put(replace(
                    d_row, state=ReminderState.CANCELLED,
                    outcome=CANCELLED_NOTE_MOVED, fired_at=fired_at,
                ))
                if on_reminder_outcome is not None:
                    on_reminder_outcome("moved")
                return
        s_row = _open_proactive_row(reminders, survivor_id)
        if s_row is not None and s_row.state is not ReminderState.FIRING and (
            tag_path_progressed_since_wake(
                head_revision_id=revision_id,
                last_wake_revision_id=(s_row.payload or {}).get("revision_id"),
                chain=self._chain_by_id(survivor_id),
            )
        ):
            # Classify stale survivor reminders before tie-breaking so they cannot displace a live
            # duplicate.
            reminders._put(replace(
                s_row, state=ReminderState.CANCELLED,
                outcome=CANCELLED_NOTE_MOVED, fired_at=fired_at,
            ))
            if on_reminder_outcome is not None:
                on_reminder_outcome("moved")
            s_row = None
        if s_row is None:
            self._repoint_reminder(
                reminders, d_row, survivor_id=survivor_id,
                revision_id=revision_id, on_reminder_outcome=on_reminder_outcome,
                outcome="repointed",
            )
            return
        keep, drop = _keep_open_reminder(d_row, s_row)
        if drop.state is ReminderState.FIRING:
            # Leave both firing rows untouched. Repointing either could create two open reminders on
            # one note, which SQL forbids but a dict permits.
            if on_reminder_outcome is not None:
                on_reminder_outcome("skipped_firing_collision")
            return
        reminders._put(replace(
            drop, state=ReminderState.CANCELLED,
            outcome=CANCELLED_DUPLICATE_NOTE, fired_at=fired_at,
        ))
        if keep.id == d_row.id:
            self._repoint_reminder(
                reminders, keep, survivor_id=survivor_id,
                revision_id=revision_id, on_reminder_outcome=on_reminder_outcome,
                outcome="collision_repointed",
            )
        elif on_reminder_outcome is not None:
            on_reminder_outcome("collision_kept_survivor")

    def _repoint_reminder(
        self, reminders: FakeReminderStore, row: Reminder, *,
        survivor_id: str, revision_id: str,
        on_reminder_outcome: Callable[[str], None] | None, outcome: str,
    ) -> None:
        """Move note and revision IDs together for live rows or unclassified firing rows."""
        payload = dict(row.payload or {})
        payload["note_id"] = survivor_id
        payload["revision_id"] = revision_id
        reminders._put(replace(row, payload=payload))
        if on_reminder_outcome is not None:
            on_reminder_outcome(outcome)
