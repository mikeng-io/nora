"""Track open questions by unit. Require an anchor for merges and retirement, and a closing
condition so a revisit can judge progress. Bound index text at construction to avoid silent
truncation. Replacement implies retirement but a settled question may retire without a
successor.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from xml.sax.saxutils import unescape

from nora.domain.lineage import Lineage
from nora.domain.note_body import citations_in
from nora.domain.prompt import one_line

if TYPE_CHECKING:
    # Annotation-only: `observations` imports `models`, which imports this
    # module — a runtime import here closes a cycle (`RetainedSource.head`
    # is the only use, and `from_json` defers `parse_handle` to the call).
    from nora.domain.observations import SourceEvent

#: Bound titles at write time because every tag needs the complete index without silent
#: truncation.
TITLE_MAX_CHARS = 60
DESCRIPTION_MAX_CHARS = 200
#: Cap retained pointers because a single note must not pin the room's entire object history.
NOTE_OBJECT_REFS_MAX = 8
#: Enforce the same cap in revision and proposal constructors because they cannot read
#: configuration.
BODY_MAX_CHARS = 8000

#: Keep the database ceiling above the operating cap because corruption and oversized proposals
#: are different failures.
NOTE_BODY_CEILING_CHARS = 32000

#: Use calendar days for anchors because a date carries no instant. Other times are epoch
#: milliseconds.
_MIN_ANCHOR_DATE = 1_000_00_00

#: One calendar day, in epoch ms — shared by `anchor_bounds_ms` and
#: `default_revisit_at` so the two never disagree about what a "day" is.
MS_PER_DAY = 86_400_000

#: Revisit near the anchor to catch advance arrangements without repeatedly prompting too early.
REVISIT_LEAD_DAYS = 3

#: **`DATELESS_REVISIT_HORIZON_DAYS = 7`**: an undated note's wake cadence
#: (+7d, capped by the strike ceiling).
DATELESS_REVISIT_HORIZON_DAYS = 7


def anchor_bounds_ms(anchor_date: int) -> tuple[int, int] | None:
    """Return the first and last epoch milliseconds of the anchor day. Invalid dates yield None
    so an unreadable anchor cannot expire a note.
    """
    import datetime as _dt

    try:
        day = _dt.date(
            anchor_date // 10_000, anchor_date // 100 % 100, anchor_date % 100,
        )
    except (ValueError, TypeError):
        return None
    # UTC delays expiry until 08:00 HKT the next day so anchors never expire early.
    start = int(
        _dt.datetime.combine(day, _dt.time.min, tzinfo=_dt.UTC).timestamp() * 1000
    )
    return start, start + MS_PER_DAY - 1


def default_revisit_at(
    *,
    anchor_date: int | None,
    now_ms: int,
    lead_days: int = REVISIT_LEAD_DAYS,
    dateless_horizon_days: int = DATELESS_REVISIT_HORIZON_DAYS,
) -> int:
    """Schedule relative to a valid anchor. Use the bounded dateless horizon when the date is
    absent or unreadable.
    """
    if anchor_date is not None:
        bounds = anchor_bounds_ms(anchor_date)
        if bounds is not None:
            return bounds[0] - lead_days * MS_PER_DAY
    return now_ms + dateless_horizon_days * MS_PER_DAY


def note_handle(title: str) -> str:
    """Normalize stored and displayed titles alike because the model addresses notes by name and
    the index escapes titles. Literal entities can still fail to match.
    """
    # Collapse whitespace because the displayed title occupies a single attribute line.
    return one_line(unescape(title.strip(), _ATTR_ENTITIES)).casefold()


#: saxutils.unescape skips &quot;. Decoding both sides breaks literal entity round-trips.
_ATTR_ENTITIES = {"&quot;": '"'}


def _required(value: str, what: str) -> str:
    """Reject whitespace-only values because a truthiness check accepts them."""
    if not value or not value.strip():
        raise ValueError(f"a note needs a {what}")
    return value


@dataclass(frozen=True, slots=True)
class SourceRef:
    """Store the resolved scope and handle because a later recency scan could miss or
    misidentify the object.
    """

    platform: str
    conversation_id: str
    handle: str
    thread: str = ""

    def to_json(self) -> dict[str, str]:
        return {
            "platform": self.platform,
            "conversation_id": self.conversation_id,
            "thread": self.thread,
            "handle": self.handle,
        }

    @staticmethod
    def from_json(value: object) -> SourceRef | None:
        """A stored entry back, or `None` when it is not one — a malformed
        row carries no pointer and resolves exactly nothing, the same
        refusal as a scope that does not match."""
        if not isinstance(value, dict):
            return None
        platform = value.get("platform")
        conversation_id = value.get("conversation_id")
        handle = value.get("handle")
        if not (isinstance(platform, str) and platform
                and isinstance(conversation_id, str) and conversation_id
                and isinstance(handle, str) and handle):
            return None
        # Deferred: `observations` sits behind `models` in this import cycle.
        from nora.domain.observations import parse_handle
        kind, _digest = parse_handle(handle)
        if not kind:
            return None
        thread = value.get("thread", "")
        if not isinstance(thread, str):
            return None
        return SourceRef(
            platform=platform, conversation_id=conversation_id,
            handle=handle,
            thread=thread,
        )


def merged_source_refs(*groups: Iterable[SourceRef]) -> tuple[SourceRef, ...]:
    """Preserve each matter's pointers in order; overflow needs explicit curation."""
    refs = tuple(dict.fromkeys(ref for group in groups for ref in group))
    if len(refs) > NOTE_OBJECT_REFS_MAX:
        raise ValueError(
            f"a note keeps at most {NOTE_OBJECT_REFS_MAX} object refs; revise them first")
    return refs


@dataclass(frozen=True, slots=True)
class RetainedSource:
    """Keep head=None visible when a retained reference cannot resolve in scope so the reader
    sees the gap.
    """

    ref: SourceRef
    head: SourceEvent | None
    matter: str = ""


@dataclass(frozen=True, slots=True)
class Note:
    """Use the unit for disclosure and established_in to route a promoted event. Keep a head id
    because compare-and-swap needs a specific revision both writers can name.
    """

    id: str
    unit: str
    title: str
    description: str
    uncertainty: str
    closing_condition: str
    established_in: str
    created_at: int
    head_revision_id: str
    anchor_date: int | None = None
    anchor_entity_ids: tuple[str, ...] = ()
    # Keep pointers live beyond the recency window because object closure alone cannot settle a
    # note.
    object_refs: tuple[SourceRef, ...] = ()
    retired_at: int | None = None
    replaced_by: str | None = None
    # Use fixed retirement reasons so counts by cause remain comparable.
    retire_reason: str | None = None
    revisit_at: int | None = None
    strikes: int = 0
    last_wake_revision_id: str | None = None
    event_id: str | None = None
    reminder_id: str | None = None
    # Derive visibility from stored citations because a model cannot authorize disclosure.
    lineage: Lineage = field(default=Lineage(), compare=False)
    exclude_persons: tuple[str, ...] = field(default=(), compare=False)

    def __post_init__(self) -> None:
        _required(self.title, "title")
        _required(self.description, "description")
        _required(self.uncertainty, "statement of what is uncertain")
        _required(self.closing_condition, "closing condition")
        if len(self.title) > TITLE_MAX_CHARS:
            raise ValueError(
                f"a note title is at most {TITLE_MAX_CHARS} characters "
                f"(got {len(self.title)}) — it is injected on every tag"
            )
        if len(self.description) > DESCRIPTION_MAX_CHARS:
            raise ValueError(
                f"a note description is at most {DESCRIPTION_MAX_CHARS} "
                f"characters (got {len(self.description)}) — it is injected on "
                "every tag"
            )
        if self.anchor_date is None and not self.anchor_entity_ids:
            raise ValueError(
                "a note needs an anchor — a date, entities, or both. Without "
                "one there is no referent to look it up by later, nothing to "
                "compare for a merge, and no way to retire it mechanically"
            )
        if self.anchor_date is not None and self.anchor_date < _MIN_ANCHOR_DATE:
            raise ValueError(
                f"anchor_date is a YYYYMMDD calendar day, got {self.anchor_date}"
            )
        if len(self.object_refs) > NOTE_OBJECT_REFS_MAX:
            raise ValueError(
                f"a note keeps at most {NOTE_OBJECT_REFS_MAX} object refs "
                f"(got {len(self.object_refs)}) — it is a pointer set, "
                "not a second store"
            )
        if self.replaced_by is not None and self.retired_at is None:
            raise ValueError(
                "a note replaced by another must also be retired: a standing "
                "note would render in the index beside its own replacement"
            )
        if self.strikes < 0:
            raise ValueError(f"strikes cannot be negative, got {self.strikes}")

    @property
    def is_standing(self) -> bool:
        """Check retirement directly because a settled note need not have a successor."""
        return self.retired_at is None

    @property
    def written_anchor_entities(self) -> tuple[str, ...]:
        """Keep the author's entity strings for the anchor check. Never match on them because
        one occasion can have several names and unrelated occasions can share a name.
        """
        return tuple(sorted(set(self.anchor_entity_ids)))


@dataclass(frozen=True, slots=True)
class NoteRevision:
    """Append against the head the writer read. Only the first revision has parent None. Record
    the writer because allowing background writes to reset strikes would defeat the loop
    breaker.
    """

    id: str
    note_id: str
    body: str
    parent_revision_id: str | None
    written_at: int
    established_by: str
    entity_ids: tuple[str, ...] = field(default_factory=tuple)
    # Both provenance fields are None on tag writes because only background proposals carry an
    # instruction digest and model.
    instruction_sha256: str | None = None
    model: str | None = None

    @property
    def citations(self) -> tuple[str, ...]:
        """What this revision cites, as `note_revision.citations` stores it
        (`citations_in`): derived from the body every writer has already held
        to the schema, so the column and the body cannot disagree."""
        return citations_in(self.body)

    def __post_init__(self) -> None:
        if not self.body or not self.body.strip():
            raise ValueError("a revision needs a body")
        # Bound each body because a row-count budget cannot limit unbounded text.
        if len(self.body) > BODY_MAX_CHARS:
            raise ValueError(
                f"a note body is at most {BODY_MAX_CHARS} characters (got "
                f"{len(self.body)}). Bodies are read whole by background passes "
                f"against a per-tick budget counted in rows, so an unbounded "
                f"one silently eats the allowance"
            )
        if not self.established_by or not self.established_by.strip():
            raise ValueError(
                "a revision needs established_by: the strike reset in §9.6 "
                "distinguishes a tag-path revision from the revisitor's own, "
                "and cannot without it"
            )


#: Reuse writer provenance because a separate flag could disagree about who authored the
#: revision.
TAG_PATH_PREFIX = "tag:"


def is_tag_path_revision(established_by: str) -> bool:
    """Count only tag-path revisions because automated rewrites would otherwise reset their own
    strike counter.
    """
    return established_by.startswith(TAG_PATH_PREFIX)


def tag_path_progressed_since_wake(
    *,
    head_revision_id: str,
    last_wake_revision_id: str | None,
    chain: Mapping[str, tuple[str | None, str]],
) -> bool:
    """Walk unseen parents because a newer background revision can hide a person's progress.
    None means no prior wake, so inspect the whole chain and stop on cycles.
    """
    seen: set[str] = set()
    current: str | None = head_revision_id
    while current is not None and current != last_wake_revision_id:
        if current in seen:
            break
        seen.add(current)
        entry = chain.get(current)
        if entry is None:
            break
        parent, established_by = entry
        if is_tag_path_revision(established_by):
            return True
        current = parent
    return False


def proactive_row_forwarded_is_moved(
    *,
    duplicate_head: str,
    duplicate_chain: Mapping[str, tuple[str | None, str]],
    revision_id: str | None,
    created_at_ms: int,
    survivor_chain: Iterable[tuple[int, str]],
) -> bool:
    """Check tag edits on the duplicate's ancestry first. Only then scan the survivor for tag
    edits since booking because the booked revision belongs to the duplicate's chain.
    """
    if tag_path_progressed_since_wake(
        head_revision_id=duplicate_head, last_wake_revision_id=revision_id,
        chain=duplicate_chain,
    ):
        return True
    return any(
        is_tag_path_revision(established_by) and written_at > created_at_ms
        for written_at, established_by in survivor_chain
    )


class NoteSupersedeReason:
    """Restrict retirement to note-specific reasons even though the shared sink also accepts
    other vocabularies.
    """

    RETIRED_EXPIRED = "retired-expired"
    RETIRED_CLOSED = "retired-closed"
    #: Forward retired merges to the named survivor so lookups still find the open matter.
    RETIRED_MERGED = "retired-merged"
    #: Never an open question of the group: an entry about Nora's own turn,
    #: or one nobody raised. For operator triage only; no pass writes it.
    RETIRED_WITHDRAWN = "retired-withdrawn"

    #: Never forward legacy merged rows because their replacements need not be open.
    ALL: tuple[str, ...] = (
        RETIRED_EXPIRED, RETIRED_CLOSED, RETIRED_MERGED, RETIRED_WITHDRAWN,
    )


#: Bound forwarding because a manually edited chain can cycle.
MERGE_FORWARD_HOPS = 8



#: The modes recorded on `note_merge_decision` rows. Nothing writes new rows.
NOTE_MERGE_MODES: tuple[str, ...] = ("shadow", "on")

#: The database checks each survivor and duplicate pair against these outcomes. Refuse oversized
#: bodies whole and reject all groups that share a note.
NOTE_MERGE_OUTCOMES: tuple[str, ...] = (
    "would_merge", "merged", "stale", "too_long", "not_open", "overlap",
    "cross_room", "not_changed",
)

#: The model's `why` as kept on a decision row. A sentence, not a document.
MERGE_REASON_MAX_CHARS = 500


@dataclass(frozen=True, slots=True)
class NoteMergeDecision:
    """Keep titles with the decision for independent audit. Exclude these records from prompts
    because they include private titles and model rationale.
    """

    id: str
    unit: str
    mode: str
    outcome: str
    survivor_id: str
    duplicate_id: str
    survivor_title: str
    duplicate_title: str
    reason: str
    established_by: str
    ts: int

    def __post_init__(self) -> None:
        if self.mode not in NOTE_MERGE_MODES:
            raise ValueError(
                f"merge mode {self.mode!r} is not one of {NOTE_MERGE_MODES}"
            )
        if self.outcome not in NOTE_MERGE_OUTCOMES:
            raise ValueError(
                f"merge outcome {self.outcome!r} is not one of "
                f"{NOTE_MERGE_OUTCOMES}"
            )
        if self.survivor_id == self.duplicate_id:
            raise ValueError("a note cannot be folded into itself")
        if len(self.reason) > MERGE_REASON_MAX_CHARS:
            raise ValueError(
                f"a merge reason is at most {MERGE_REASON_MAX_CHARS} "
                f"characters (got {len(self.reason)}); clip it at the caller"
            )


class StaleNoteHeadError(Exception):
    """Reject a stale append because its prose depends on the old arrangement. An observed_head
    of None hides the distinction between absent and out-of-unit notes.
    """

    def __init__(self, message: str, *, observed_head: str | None) -> None:
        super().__init__(message)
        self.observed_head = observed_head


class RetiredNoteError(StaleNoteHeadError):
    """Retirement leaves the head unchanged, so also require an open note or the append may go
    unread. Keep stale-head handling but count retirement separately. Only retired merges
    provide a replacement.
    """

    def __init__(
        self, message: str, *, observed_head: str | None,
        retire_reason: str | None, replaced_by: str | None,
    ) -> None:
        super().__init__(message, observed_head=observed_head)
        self.retire_reason = retire_reason
        self.replaced_by = replaced_by
