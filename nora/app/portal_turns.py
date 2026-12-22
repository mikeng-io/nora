"""A portal turn's own steps before it takes its room's slot (docs/design/web/chat.md «One
conversation»). A turn that already wrote her line ends with that line's act settled and no model
call: one turn never answers twice. Then `direct` is asked again on the primary unit: denied ends
the turn, and a `direct` that cannot be asked puts it back without spending an attempt."""

from __future__ import annotations

import logging
from typing import Any

from nora.domain.lineage import PORTAL
from nora.domain.managed import Verdict
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import ConversationTarget

log = logging.getLogger("nora.app.portal_turns")


class PortalTurns:
    def __init__(self, *, access: Any, policy: Any, acts: Any) -> None:
        self._access = access
        self._policy = policy
        self._acts = acts  # the record store's delivery acts; None without the graph

    async def ready(self, runner: Any, work: Any) -> bool:
        """Whether the claimed turn may take the slot. When not, it has been ended or put back."""
        lines = await runner._store.turn_lines(work)
        if lines:
            await self._settle(work, lines)
            await runner._finish(work, "done", {"disposition": "answered"})
            return False
        allowed = await self._direct(work.conversation_id)
        if allowed is None:
            await runner._repark(work, seconds=None, waiting_for="direct_unavailable")
        elif not allowed:
            await runner._finish(work, "intentional_skip", {"admission": "direct_denied"})
        return bool(allowed)

    async def _settle(self, work: Any, lines: tuple[str, ...]) -> None:
        if self._acts is None:
            return
        target = ConversationTarget(PORTAL, work.conversation_id, "dm")
        for handle in lines:
            try:
                await self._acts.settle_done(target, work.payload["tag_id"], handle)
            except Exception as error:  # noqa: BLE001 — her line stands; the act stays unsettled
                log.warning("portal reply act left unsettled (%s)", type(error).__name__)

    async def _direct(self, person: str) -> bool | None:
        """`direct` for the room's holder on the primary unit; None when it cannot be asked."""
        room = self._policy.conversation(PORTAL, person) if self._policy is not None else None
        if room is None or not room.unit:
            return None
        try:
            holder = await self._access.canonical_person(person) or person
            found = await self._access.check(
                scope=Scope(ScopeKind.UNIT, room.unit), person_id=holder, permit="direct")
        except Exception as error:  # noqa: BLE001 — an access outage is waited out, never a denial
            log.warning("direct could not be asked for a portal turn (%s)", type(error).__name__)
            return None
        return None if found.verdict is Verdict.UNAVAILABLE else found.allowed
