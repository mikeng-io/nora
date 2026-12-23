"""The caller's own choice about their social accounts being read, off or on.

It is held with each identity and any id that is off keeps the person off, so off is written
under one id and on under every one of them."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import MappingProxyType
from uuid import UUID

from nora.domain.api import Caller, OperationAnswer, OperationOutcome
from nora.domain.managed import (
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    social_choice_id,
)
from nora.domain.managed_ports import BindingStore, IdentityRegistry
from nora.people.app.own_operations import Applied, submit_own
from nora.people.app.session_operations import ManagementOperation

log = logging.getLogger("nora.people.social_choice")

TURN_OFF_SOCIAL_READING = "turn_off_social_reading"
TURN_ON_SOCIAL_READING = "turn_on_social_reading"
SOCIAL_READING_KINDS = frozenset({TURN_OFF_SOCIAL_READING, TURN_ON_SOCIAL_READING})


def _now_utc() -> datetime:
    return datetime.now(UTC)


class SocialChoiceOperations:
    """Turn the caller's social reading off or on, and read their own choice. `social_off` is
    the one read every reader of the choice asks (`IdentityAccess.social_off`)."""

    def __init__(
        self, *, bindings: BindingStore, registry: IdentityRegistry,
        social_off: Callable[[str], Awaitable[bool]],
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._bindings = bindings
        self._registry = registry
        self._social_off = social_off
        self._clock = clock

    async def own(self, person_id: str) -> bool | None:
        """Whether the holder's social accounts are read; None when that cannot be told."""
        try:
            return not await self._social_off(person_id)
        except Exception as exc:  # noqa: BLE001 — unknown, never a guess
            log.error("social choice unavailable: error=%s", type(exc).__name__)
            return None

    async def submit(
        self, caller: Caller, *, kind: str, operation_id: UUID,
    ) -> OperationAnswer[ManagementOperation]:
        """Apply `kind` to the caller; `complete` only once every reader would find it so."""
        if kind not in SOCIAL_READING_KINDS:
            raise ValueError(f"not a social reading kind: {kind!r}")
        on = kind == TURN_ON_SOCIAL_READING

        async def _apply(person_id: str) -> Applied:
            ids = await self._bindings.identity_ids(person_id)
            if not ids:
                return OperationOutcome.UNAVAILABLE, None
            for external_id in ids if on else ids[:1]:
                written = await self._registry.set_social(external_id=external_id, enabled=on)
                if external_id != ids[0] and written.status is OutcomeStatus.DENIED:
                    continue  # a former id the registry never held keeps no choice
                if written.status is not OutcomeStatus.COMPLETE:
                    # Off may be sent again; on may have been the last id that kept them off.
                    return (OperationOutcome.UNCERTAIN if on
                            else OperationOutcome.UNAVAILABLE), None
            if on:  # what they chose themselves decides for an id nobody holds a record of
                await self._bindings.record_operation(OperationRecord(
                    social_choice_id(ids[0]), kind, OperationJournalState.COMPLETE,
                    MappingProxyType({})))
            if await self.own(person_id) is not on:
                return OperationOutcome.UNCERTAIN, None
            return OperationOutcome.COMPLETE, None

        return await submit_own(
            caller, kind=kind, operation_id=operation_id, subject=None, apply=_apply,
            bindings=self._bindings, observed_at=self._clock(), repeatable=not on,
        )
