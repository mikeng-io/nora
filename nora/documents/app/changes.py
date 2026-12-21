"""Document change use cases shared by the v1 API and the legacy portal: state transitions and
revision restoration under the one change gate."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, cast
from uuid import UUID

from nora.documents.app.reads import NamedRooms
from nora.documents.check import Checked, check_document
from nora.domain.documents import (
    DOCUMENT_STATES,
    DocumentOperationIn,
    DocumentOperationRecord,
    DocumentState,
    DocumentStore,
    RevisionIn,
    RoomKey,
    StoredDocument,
    may_read,
)
from nora.domain.managed import CheckResult

PORTAL_WRITER = "portal:"
Checker = Callable[[dict[str, Any]], Checked]


class CommitUncertainError(Exception):
    """The mutating store call raised after pre-checks; whether it committed is unknown."""


@dataclass(frozen=True)
class StateChangeResult:
    """Result of changing a document's lifecycle state under the change gate."""

    status: Literal[
        "ok",
        "not_found",
        "bad_state",
        "stale_revision",
        "duplicate",
        "operation_conflict",
        "unavailable",
    ]
    document: StoredDocument | None = None
    rooms: frozenset[RoomKey] = frozenset()
    current_revision: int | None = None
    operation: DocumentOperationRecord | None = None


@dataclass(frozen=True)
class RestoreResult:
    """Hide indistinguishable refusals behind not_found. Distinguish missing revisions, conflicts,
    archived or current targets and invalid specs from checker or access outages."""

    status: Literal[
        "ok",
        "not_found",
        "no_such_revision",
        "conflict",
        "not_active",
        "current",
        "invalid",
        "duplicate",
        "operation_conflict",
        "unavailable",
    ]
    revision: int = 0
    current_revision: int | None = None
    operation: DocumentOperationRecord | None = None


async def _resolve_rooms(named_rooms: NamedRooms, person_id: str) -> frozenset[RoomKey] | None:
    result = await named_rooms(person_id)
    if isinstance(result, CheckResult):
        return None
    return result


async def _recheck_access(
    named_rooms: NamedRooms, person_id: str, stored: StoredDocument,
) -> tuple[Literal["ok", "not_found", "unavailable"], frozenset[RoomKey]]:
    rooms = await _resolve_rooms(named_rooms, person_id)
    if rooms is None:
        return "unavailable", frozenset()
    if not may_read(stored.summary, person_id, rooms):
        return "not_found", frozenset()
    return "ok", rooms


async def change_document_state(
    *,
    store: DocumentStore,
    named_rooms: NamedRooms,
    person_id: str,
    document_id: UUID,
    state: str,
    observed_revision: int | None = None,
    operation: DocumentOperationIn | None = None,
) -> StateChangeResult:
    """Change a document's lifecycle state, asking access before reading and again before writing.
    A deleted or unreadable document is `not_found`, identical to unknown."""
    if state not in DOCUMENT_STATES:
        return StateChangeResult("bad_state")
    rooms_before = await _resolve_rooms(named_rooms, person_id)
    if rooms_before is None:
        return StateChangeResult("unavailable")
    stored = await store.get_visible(
        document_id=document_id, person_id=person_id, rooms=rooms_before,
    )
    if stored is None:
        return StateChangeResult("not_found")
    verdict, rooms_after = await _recheck_access(named_rooms, person_id, stored)
    if verdict != "ok":
        return StateChangeResult(verdict)
    wanted = cast(DocumentState, state)
    if observed_revision is not None and stored.summary.revision != observed_revision:
        return StateChangeResult("stale_revision", current_revision=stored.summary.revision)
    if operation is None and stored.summary.state == wanted:
        return StateChangeResult("ok", document=stored, rooms=rooms_after)
    try:
        outcome = await store.change_state(
            document_id=document_id,
            state=wanted,
            set_by=person_id,
            observed_revision=observed_revision,
            allow_from_deleted=False,
            skip_if_unchanged=True,
            operation=operation,
        )
    except Exception as exc:
        if operation is not None:
            raise CommitUncertainError("state change commit outcome unknown") from exc
        raise
    if outcome.status == "ok" and outcome.document is not None:
        return StateChangeResult(
            "ok", document=outcome.document, rooms=rooms_after, operation=outcome.operation,
        )
    if outcome.status == "stale_revision":
        return StateChangeResult("stale_revision", current_revision=outcome.current_revision)
    if outcome.status == "duplicate":
        return StateChangeResult("duplicate", operation=outcome.operation)
    if outcome.status == "operation_conflict":
        return StateChangeResult("operation_conflict")
    return StateChangeResult("not_found")


async def restore_revision(
    *,
    store: DocumentStore,
    named_rooms: NamedRooms,
    person_id: str,
    document_id: UUID,
    revision: int,
    base_revision: int,
    operation: DocumentOperationIn | None = None,
    check: Checker = check_document,
) -> RestoreResult:
    """Publish an earlier revision as a new revision, asking access before reading and again
    just before writing. Rechecks the stored spec against the current catalog."""
    rooms_before = await _resolve_rooms(named_rooms, person_id)
    if rooms_before is None:
        return RestoreResult("unavailable")
    current = await store.get_visible(
        document_id=document_id, person_id=person_id, rooms=rooms_before,
    )
    if current is None:
        return RestoreResult("not_found")
    old = await store.revision(document_id=document_id, revision=revision)
    if old is None:
        verdict, _ = await _recheck_access(named_rooms, person_id, current)
        return RestoreResult("no_such_revision") if verdict == "ok" else RestoreResult(verdict)
    if current.summary.state != "active":
        verdict, _ = await _recheck_access(named_rooms, person_id, current)
        return RestoreResult("not_active") if verdict == "ok" else RestoreResult(verdict)
    if base_revision != current.summary.revision:
        verdict, _ = await _recheck_access(named_rooms, person_id, current)
        if verdict != "ok":
            return RestoreResult(verdict)
        return RestoreResult("conflict", current_revision=current.summary.revision)
    if revision == current.summary.revision:
        verdict, _ = await _recheck_access(named_rooms, person_id, current)
        return RestoreResult("current") if verdict == "ok" else RestoreResult(verdict)
    checked = check(old.spec)
    if checked.status == "error":
        return RestoreResult("unavailable")
    verdict, _ = await _recheck_access(named_rooms, person_id, current)
    if verdict != "ok":
        return RestoreResult(verdict)
    if not checked.ok or checked.document is None:
        return RestoreResult("invalid")
    try:
        outcome = await store.add_revision(
            document_id=document_id,
            base_revision=base_revision,
            revision=RevisionIn(
                title=checked.title,
                spec=checked.document,
                text=checked.text,
                sha256=checked.sha256,
                media=old.media,
                written_by=f"{PORTAL_WRITER}{person_id}",
            ),
            operation=operation,
        )
    except Exception as exc:
        if operation is not None:
            raise CommitUncertainError("revision restore commit outcome unknown") from exc
        raise
    if outcome.status == "ok" and outcome.document is not None:
        return RestoreResult(
            "ok", revision=outcome.document.summary.revision, operation=outcome.operation,
        )
    if outcome.status == "duplicate" and outcome.operation is not None:
        return RestoreResult(
            "duplicate",
            revision=outcome.operation.revision or 0,
            operation=outcome.operation,
        )
    if outcome.status == "operation_conflict":
        return RestoreResult("operation_conflict")
    if outcome.status == "not_active":
        again = await store.get(document_id=document_id)
        if again is None or again.summary.state == "deleted":
            return RestoreResult("not_found")
        return RestoreResult("not_active")
    if outcome.status == "conflict":
        return RestoreResult("conflict", current_revision=outcome.current_revision)
    return RestoreResult("not_found")
