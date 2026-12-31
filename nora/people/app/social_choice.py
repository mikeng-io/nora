"""The caller's own choice about their social accounts being read, off or on.

It is recorded under each id a person has or had, and any that is off keeps them off, so off is
written under one id and on under every one of them."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from uuid import UUID

from nora.domain.api import Caller, OperationAnswer, OperationOutcome
from nora.domain.managed_ports import BindingStore
from nora.domain.values import now_utc
from nora.people.app.own_operations import Applied, submit_own
from nora.people.app.session_operations import ManagementOperation

log = logging.getLogger("nora.people.social_choice")

TURN_OFF_SOCIAL_READING = "turn_off_social_reading"
TURN_ON_SOCIAL_READING = "turn_on_social_reading"
SOCIAL_READING_KINDS = frozenset({TURN_OFF_SOCIAL_READING, TURN_ON_SOCIAL_READING})


class SocialChoiceOperations:
    """Turn the caller's social reading off or on, and read their own choice. `social_off` is
    the one read every reader of the choice asks (`IdentityAccess.social_off`)."""

    def __init__(
        self, *, bindings: BindingStore, social_off: Callable[[str], Awaitable[bool]],
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._bindings = bindings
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
            await self._bindings.set_social(
                ids if on else ids[:1], reading=on, set_by=ids[0])
            if await self.own(person_id) is not on:
                return OperationOutcome.UNCERTAIN, None
            return OperationOutcome.COMPLETE, None

        return await submit_own(
            caller, kind=kind, operation_id=operation_id, subject=None, apply=_apply,
            bindings=self._bindings, observed_at=self._clock(), repeatable=not on,
        )
