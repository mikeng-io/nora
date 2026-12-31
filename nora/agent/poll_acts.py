"""Her poll and vote acts, sharing the `Deliverer`'s guards, cap and act record, and the room hold
every act of hers confirms."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ..domain.actions import ActionOwner
from ..domain.kept import kept
from ..domain.models import DeliveryStatus, NormalizedMessage
from ..domain.ports import SendResult
from ..memory import STOPPED, ActRefused

log = logging.getLogger("nora.guards")


class PollActs:
    """A `Deliverer` mixin: every attribute it reads is the `Deliverer`'s own."""

    _adapter: Any
    _store: Any
    _target: Any
    _delivery_acts: Any
    _metrics: Any
    _on_delivered: Any
    _send_permitted: Any
    _hold: Any
    _tag_id: str
    _nora_sender_id: str
    _doctrine_sha256: str
    _audience: str
    _last_outcome: str
    _attempts: int
    _send_calls: int
    _votes: int
    _polled: bool
    _unsure_votes: set[str]
    send_unresolved: int
    _delivered_count: int
    _sent_message_ids: list[int]
    _sent_texts: list[str]
    _links: Any
    _intent: str | None

    async def _admit(self, texts: tuple[str, ...]) -> bool:
        raise NotImplementedError

    def _log_failure(self, event: str, error: Exception) -> None:
        raise NotImplementedError

    async def _hold_confirmed(self) -> bool:
        """Renew the room's hold before a message leaves; a lost or unreadable one sends nothing."""
        if self._hold is None or await self._hold.confirm():
            return True
        log.warning("delivery refused: the room's hold is not confirmed (tag=%s)", self._tag_id)
        self._metrics.inc("nora_silent_failures_total", reason="hold_unconfirmed",
                          platform=self._target.platform, audience=self._audience)
        self._last_outcome = "hold_unconfirmed"
        return False

    async def _never_left(self, row_id: int) -> None:
        """Close the row of a message nobody was asked to send: a bridge looks for the one open."""
        # The turn is being stopped: an error here may not take the stop's place.
        try:
            await self._store.set_delivery_outcome(row_id=row_id, status=DeliveryStatus.FAILED)
        except Exception as error:  # noqa: BLE001 — logged by _log_failure
            self._log_failure("a message that never left stays open", error)

    async def _hold_lapsed(self) -> bool:
        """Whether a stall voided the hold (lost, not cancelled); otherwise this send speaks."""
        if self._hold is not None:
            if self._hold.still is not None and not await self._hold.still():
                self._hold.lost = True
            self._hold.lost = self._hold.lost or not self._hold.alive()
            self._hold.spoke = self._hold.spoke or not self._hold.lost
        return self._hold is not None and self._hold.lost

    async def poll(self, *, question: str, options: tuple[str, ...], multiple: bool) -> str:
        """A poll is a reply: its words pass every text guard and its row is written before the
        bridge call. Returns sent, unsupported, send_uncertain, send_failed or a refusal reason."""
        self._send_calls += 1
        if self._polled:
            self._last_outcome = "poll_spent"
            return self._last_outcome
        if not hasattr(self._adapter, "poll"):
            self._last_outcome = "unsupported"
            return self._last_outcome
        # A document link no tool gave her is removed, as it is from a reply.
        question = self._links.scrub(question).strip()
        options = tuple(self._links.scrub(o).strip() for o in options)
        self._polled = True  # before the first await, so parallel calls post one poll
        if not await self._admit((question, *options)):
            self._polled = self._last_outcome == "held"
            return self._last_outcome
        self._attempts += 1
        body = f"[poll] {question} ({' / '.join(options)})"
        row = NormalizedMessage(
            platform=self._target.platform, conversation_id=self._target.conversation_id,
            conversation_type=self._target.conversation_type, sender_id=self._nora_sender_id,
            sender_name=None, timestamp=int(time.time() * 1000),
            body=body,
            raw={"tag_id": self._tag_id, "source": "poll", "doctrine_sha256": self._doctrine_sha256,
                 **({} if self._intent is None else {"intent": self._intent}),
                 "poll": {"question": question, "options": list(options), "multiple": multiple}},
        )
        try:
            row_id = await kept(self._store.append(
                message=row, is_nora=True, delivery_status=DeliveryStatus.PENDING),
                self._never_left)
        except Exception as error:  # noqa: BLE001 — logged by _log_failure
            self._log_failure("poll audit_write_failed; staying silent", error)
            self._last_outcome = "audit_write_failed"
            return self._last_outcome
        adapter = self._adapter
        if getattr(adapter, "action_owner", None) is None and hasattr(adapter, "bind_owner"):
            adapter = adapter.bind_owner(ActionOwner(kind="live_invocation", id=str(row_id)))
        self.send_unresolved += 1  # stays up if a cancelled turn never learns the outcome

        asked = False

        async def create() -> SendResult:
            nonlocal asked
            if await self._hold_lapsed():
                return SendResult(ok=False, never_left=True)
            asked = True
            return await adapter.poll(target=self._target, question=question,
                                      options=options, multiple=multiple)

        try:
            result = (await create() if self._delivery_acts is None else (
                await self._delivery_acts.run("platform.poll", self._target, self._tag_id,
                                              self._attempts - 1, create, fulfils=True)
                or SendResult(ok=False, uncertain=True)))
        except asyncio.CancelledError:
            if not asked:
                await self._never_left(row_id)
            raise
        except ActRefused as refusal:
            return await self._poll_settled(row_id, body, SendResult(ok=False), str(refusal))
        except Exception as error:  # noqa: BLE001 — logged by _log_failure
            self._log_failure("poll raised", error)
            result = SendResult(ok=False, uncertain=True)
        lapsed = self._hold is not None and self._hold.lost and not (
            result.ok or result.uncertain)
        return await self._poll_settled(row_id, body, result, "hold_unconfirmed" if lapsed else "")

    async def _poll_settled(self, row_id: int, body: str, result: SendResult,
                            refusal: str) -> str:
        """Settle the poll's message row; only a confirmed create counts as delivered."""
        status = ("withheld" if refusal == STOPPED else "sent" if result.ok
                  else "uncertain" if result.uncertain
                  else "failed" if result.supported else "unsupported")
        try:
            await self._store.set_delivery_outcome(
                row_id=row_id, ts=result.timestamp,
                status=(DeliveryStatus.SENT if result.ok else DeliveryStatus.UNCERTAIN
                        if result.uncertain else DeliveryStatus.WITHHELD
                        if refusal == STOPPED else DeliveryStatus.FAILED),
                platform_message_id=result.platform_message_id if result.ok else None,
                platform_message_ids=tuple(result.platform_message_ids) if result.ok else None)
        except Exception as error:  # noqa: BLE001 — logged by _log_failure
            self._log_failure("poll delivery_status update failed", error)
        if status != "withheld":
            self._metrics.inc("nora_replies_total", status=status,
                              platform=self._target.platform)
        if result.ok:
            self._sent_message_ids.append(row_id)
            self._sent_texts.append(body)
            self._delivered_count += 1
            self._on_delivered.settle()
        elif status not in ("unsupported", "withheld"):
            self._metrics.inc("nora_silent_failures_total", reason=f"send_{status}",
                              platform=self._target.platform, audience=self._audience)
        self._last_outcome = refusal or {"sent": "sent", "uncertain": "send_uncertain",
                                         "failed": "send_failed",
                                         "unsupported": "unsupported"}[status]
        self.send_unresolved -= 1
        return self._last_outcome

    async def vote(self, *, poll: str, options: tuple[str, ...]) -> str:
        """Replace her selection on a poll. Indexes only cross the wire, so only the publication
        and room holds apply; the vote is never the turn's answer. Returns as `poll` does."""
        if poll in self._unsure_votes:
            return "send_uncertain"
        if not hasattr(self._adapter, "vote"):
            return "unsupported"
        try:
            if not (await self._send_permitted() if callable(self._send_permitted)
                    else self._send_permitted):
                return "held"
        except ActRefused as refusal:
            return str(refusal)
        if not await self._hold_confirmed():
            return self._last_outcome

        async def cast() -> SendResult:
            if await self._hold_lapsed():
                return SendResult(ok=False, never_left=True)
            return await self._adapter.vote(target=self._target, poll=poll, options=options)

        self._votes += 1
        try:
            result = (await cast() if self._delivery_acts is None else (
                await self._delivery_acts.run("platform.vote", self._target, self._tag_id,
                                              self._votes - 1, cast)
                or SendResult(ok=False, uncertain=True)))
        except ActRefused as refusal:
            return str(refusal)
        except Exception as error:  # noqa: BLE001 — logged by _log_failure
            self._log_failure("vote raised", error)
            result = SendResult(ok=False, uncertain=True)
        if result.uncertain:
            self._unsure_votes.add(poll)
        return ("sent" if result.ok else "send_uncertain" if result.uncertain
                else "send_failed" if result.supported else "unsupported")

