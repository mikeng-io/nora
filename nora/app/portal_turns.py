"""A portal turn's own steps before it takes its room's slot (docs/design/web/chat.md «One
conversation»). The acts of the lines a turn already wrote are settled. One that answers ends the
turn with no model call: one turn never answers twice. A heads-up alone leaves the answer owed
(docs/design/cognition/acts.md), so the turn runs again, its next line numbered after them. Then
`direct` is asked again on the primary unit: denied ends the turn, and a `direct` that cannot be
asked puts it back without spending an attempt."""

from __future__ import annotations

import json
import logging
from typing import Any

from nora.domain.lineage import PORTAL
from nora.domain.managed import Verdict
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import ConversationTarget

log = logging.getLogger("nora.app.portal_turns")
#: Her newest lines a turn looks through for its own, and a time after every line.
_NEWEST, _NEVER = 64, 2**62


class PortalTurns:
    def __init__(self, *, access: Any, policy: Any, acts: Any, lines: Any) -> None:
        self._access = access
        self._policy = policy
        self._acts = acts  # the record store's delivery acts; None without the graph
        self._lines = lines  # her sent lines of a room (`SqlTranscriptHistory.own_sends`)

    async def ready(self, runner: Any, work: Any) -> bool:
        """Whether the claimed turn may take the slot. When not, it has been ended or put back."""
        lines = await self._written(work)
        await self._settle(work, tuple(lines))
        if any(lines.values()):
            await runner._finish(work, "done", {"disposition": "answered"})
            return False
        allowed = await self._direct(work.conversation_id)
        if allowed is None:
            await runner._repark(work, seconds=None, waiting_for="direct_unavailable")
        elif not allowed:
            await runner._finish(work, "intentional_skip", {"admission": "direct_denied"})
        else:
            runner._adapters[PORTAL].next_line[f"w-{work.id}"] = 1 + max(
                (int(handle.rsplit(":", 1)[1]) for handle in lines), default=-1)
        return bool(allowed)

    async def _written(self, work: Any) -> dict[str, bool]:
        """This turn's lines, each with whether it answers (one recorded before the mark does)."""
        # Her newest lines of the room hold this turn's: no later turn of the room runs before it.
        mine = f"turn:{work.id}:"
        sent = await self._lines.own_sends(
            ((PORTAL, work.conversation_id),), start_ms=0, end_ms=_NEVER, limit=_NEWEST)
        raws = (json.loads(hit.row.raw_json or "{}") for hit in sent)
        return {raw["message_id"]: raw.get("fulfils") is not False for raw in raws
                if str(raw.get("message_id")).startswith(mine)}

    async def _settle(self, work: Any, lines: tuple[str, ...]) -> None:
        if self._acts is None:
            return
        target = ConversationTarget(PORTAL, work.conversation_id, "dm")
        for handle in lines:  # one that fails is a failed attempt: the turn is tried again
            await self._acts.settle_done(target, work.payload["tag_id"], handle)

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
