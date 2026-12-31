"""Say the drafts their askers approved: the fire path's relay without a model. The public door
only records an approval; the process that holds the platforms takes it up here, makes the relay's
checks again and sends the approved words as they are, once."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from nora.agent.markdown import render_markdown
from nora.agent.relay import Cleared, Relay, not_known
from nora.conversation import Draft, DraftReason, DraftRoom, SqlDrafts, StoredState
from nora.domain.audience import HEARTBEAT
from nora.domain.identity import room_handle
from nora.domain.lineage import ROW, Lineage, LineageEntry, room_key
from nora.domain.models import ConversationTarget, PersonRef
from nora.engagement.stages import deliver
from nora.memory import ActAuthority, act_event
from nora.obs.tracing import poll_span

log = logging.getLogger("nora.app.draft_send")

DRAFT_SEND_INTERVAL_SECONDS = 2.0

#: What the relay answers when a later look may find the room open: the approval waits.
_LATER = frozenset({"transport_down", "busy", "access_unavailable", "people_unread"})
#: What proves that nothing left, and why. Any other end is not known: a platform that timed out
#: and an outcome that could not be written both read as a failed send, after the room may have
#: heard it.
_NOT_SENT: dict[str, DraftReason] = {
    **dict.fromkeys(("egress_blocked", "egress_block", "doctrine_leak", "empty", "empty_reply",
                     "altered", "not_open_there"), "guard"),
    **dict.fromkeys(("audit_write_failed", "non_engagement_pass", "hold_unconfirmed"),
                    "unreachable"),
    **dict.fromkeys(("not_allowed_there", "unknown_room", "ambiguous_room", "unnamed_room",
                     "same_room", "unknown_source", "unmapped"), "not_allowed"),
}
#: Somebody else ended the draft before the send took it.
_GONE = "held"


def _made_from(draft: Draft) -> Lineage:
    """What Nora had looked up for a draft's words. One that does not say it is from its room."""
    source = draft.source
    if draft.sources is None:
        return not_known(source.platform, source.conversation_id)
    return Lineage.of({ROW: (LineageEntry.from_json(raw) for raw in draft.sources)})


def _ended(outcome: str) -> tuple[StoredState, DraftReason | None]:
    if outcome == "sent":
        return "sent", None
    reason = _NOT_SENT.get(outcome)
    return ("refused", reason) if reason is not None else ("uncertain", None)


class DraftSender:
    def __init__(
        self, *, drafts: SqlDrafts, relay: Relay, access: Any, adapters: Mapping[str, Any],
        records: Any, doctrine_store: Any, canary: str, metrics: Any, content_checks: bool,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._drafts = drafts
        self._relay = relay
        self._access = access
        self._adapters = adapters
        self._records = records
        self._doctrine_store = doctrine_store
        self._canary = canary
        self._metrics = metrics
        self._content_checks = content_checks
        self._clock = clock
        self._failing = False

    async def send_forever(
        self, *, interval_seconds: float = DRAFT_SEND_INTERVAL_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Say approved drafts every `interval_seconds` until cancelled."""
        while True:
            try:
                await self.send_approved()
                self._failing = False
            except Exception as error:  # noqa: BLE001 — the next tick tries again
                self._trouble(error)
            await sleep(interval_seconds)

    def _trouble(self, error: Exception) -> None:
        if not self._failing:  # an outage is told once, not every tick; never the words
            log.error("approved drafts unavailable: %s", type(error).__name__)
        self._failing = True

    async def send_approved(self) -> None:
        """One look: say every approved draft whose room is open now, in turn in one room and at
        once across rooms, so that no room waits for another. One that fails holds up no other,
        and stays as the store has it."""
        rooms: dict[DraftRoom, list[Draft]] = {}
        for draft in await self._drafts.owed(now=self._clock()):
            rooms.setdefault(draft.room, []).append(draft)
        await asyncio.gather(*map(self._send_in_turn, rooms.values()))

    async def _send_in_turn(self, drafts: list[Draft]) -> None:
        for draft in drafts:
            try:
                with poll_span("draft.send"):
                    await self._send(draft)
            except Exception as error:  # noqa: BLE001 — never log the asker or the words
                self._trouble(error)

    async def prune_all(self) -> int:
        """Remove the drafts that ended long ago; the retention sweep asks."""
        return await self._drafts.prune_ended(now=self._clock())

    async def _send(self, draft: Draft) -> None:
        asker = await self._access.canonical_person(draft.asker) or draft.asker

        async def _say(cleared: Cleared) -> str:
            return await self._deliver(draft, cleared)

        outcome = await self._relay.say_approved(
            room=room_handle(room_key(draft.room.platform, draft.room.conversation_id)),
            text=draft.text, requester=PersonRef(asker, draft.said_as),
            from_platform=draft.source.platform,
            from_conversation_id=draft.source.conversation_id, say=_say,
            sources=_made_from(draft))
        if outcome in _LATER or outcome == _GONE:
            return
        state, reason = _ended(outcome)
        await self._drafts.settle(draft.id, state, reason, now=self._clock())
        log.info("approved draft ended: %s %s", state, reason or "")

    async def _deliver(self, draft: Draft, cleared: Cleared) -> str:
        """Send through the message guards; the last of them takes the draft for its one try."""
        words = cleared.outbound
        if render_markdown(words).text != words:
            return "altered"
        room = cleared.destination
        target = ConversationTarget(room.platform, room.primary_id, "group")
        adapter = self._adapters[room.platform]
        identity = await adapter.resolve_identity()

        async def _take() -> bool:
            return await self._drafts.claim(draft.id, now=self._clock())

        handle = deliver.build(
            store=self._records, adapter=adapter, target=target,
            doctrine=self._doctrine_store.get(applies_to=HEARTBEAT), canary=self._canary,
            tag_id=f"draft-{draft.id}", nora_sender_id=identity.primary,
            conversation_id=target.conversation_id,
            # One message, no tools and no decoration: nothing is added to approved words.
            budgets={"message_send": 1}, terminal=frozenset(), metrics=self._metrics,
            audience=HEARTBEAT, composer=None, send_permitted=_take,
            content_checks=self._content_checks,
        )
        authority = ActAuthority(room.unit, cleared.requester.person_id,
                                 room=room_key(room.platform, room.primary_id))
        with act_event(f"draft-{draft.id}", authority):
            await handle.deliverer.deliver(words, source="draft", fulfils=False)
        return handle.deliverer.last_outcome


def draft_sender(
    cfg: Any, *, relay: Relay, access: Any, registry: Any, records: Any, doctrine_store: Any,
    metrics: Any, content_checks: bool,
) -> DraftSender | None:
    """The sender while `[cards]` is on, else None."""
    if relay.drafts is None:
        return None
    return DraftSender(
        drafts=relay.drafts, relay=relay, access=access, adapters=registry.adapters,
        records=records, doctrine_store=doctrine_store, canary=cfg.doctrine.canary,
        metrics=metrics, content_checks=content_checks)
