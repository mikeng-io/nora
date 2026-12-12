"""Stored transcript windows and references. Callers resolve room scope first."""

from __future__ import annotations

from dataclasses import dataclass

from nora.domain.models import TranscriptRow

__all__ = ["RECORD_QUERY_MAX", "RECORD_REF_TABLES", "RecordHit", "RecordQuery", "RecordRefHit"]

#: The tables a message stimulus's `ref` names a row of: a message or an edit names the
#: message, a reaction and a delete name their own row.
RECORD_REF_TABLES: tuple[str, ...] = ("messages", "message_reaction", "message_delete")

#: The most hits one call returns. A read that answers "what was said over
#: this stretch" hands back verbatim group text, so it is bounded the way
#: `transcript_read` is; more is the next call with a narrower window.
RECORD_QUERY_MAX = 30


@dataclass(frozen=True, slots=True)
class RecordQuery:
    """What to read: these rooms, `[start_ms, end_ms)`, optionally one
    person's messages, optionally messages containing `text`."""

    rooms: tuple[tuple[str, str], ...]
    start_ms: int
    end_ms: int
    person_id: str | None = None
    text: str | None = None
    limit: int = RECORD_QUERY_MAX
    related_persons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RecordHit:
    """One recorded message: its room, the row as a transcript reads it (the
    newest edit folded in, what it first said on `row.edit`), its reactions as
    `(emoji, how many people)`, and whether its author deleted or unsent it."""

    platform: str
    conversation_id: str
    row: TranscriptRow
    reactions: tuple[tuple[str, int], ...] = ()
    deleted: bool = False
    graph_id: str | None = None
    excluded_identities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RecordRefHit:
    """The message a stimulus's `ref` names, for the Cognition session's
    grounding (`nora.domain.cognition_ground`): the hit, and for a reaction the
    emoji it left. A reaction and a delete are rows of their own tables; the hit
    is the MESSAGE they touch."""

    table: str
    row_id: int
    hit: RecordHit
    emoji: str = ""
    #: For a `message_reaction` ref, whether that row took the reaction back
    #: — the stimulus's own change, distinct from the target's current state.
    removed: bool = False
