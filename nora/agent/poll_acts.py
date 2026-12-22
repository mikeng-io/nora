"""Her poll and vote acts, sharing the `Deliverer`'s guards, cap, hold and act record."""

from __future__ import annotations

import time
from typing import Any

from ..domain.actions import ActionOwner
from ..domain.models import DeliveryStatus, NormalizedMessage
from ..domain.ports import SendResult
from ..memory import ActRefused


class PollActs:
    """A `Deliverer` mixin: every attribute it reads is the `Deliverer`'s own."""

    _adapter: Any
    _store: Any
    _target: Any
    _delivery_acts: Any
    _metrics: Any
    _on_delivered: Any
    _send_permitted: Any
    _tag_id: str
    _nora_sender_id: str
    _doctrine_sha256: str
    _audience: str
    _last_outcome: str
    _attempts: int
    _send_calls: int
    _votes: int
    _delivered_count: int
    _sent_message_ids: list[int]

    async def _admit(self, texts: tuple[str, ...]) -> bool:
        raise NotImplementedError

    def _log_failure(self, event: str, error: Exception) -> None:
        raise NotImplementedError

    async def poll(self, *, question: str, options: tuple[str, ...], multiple: bool) -> str:
        """A poll is a reply: its words pass every text guard and its row is written before the
        bridge call. Returns sent, unsupported, send_uncertain, send_failed or a refusal reason."""
        self._send_calls += 1
        if not await self._admit((question, *options)):
            return self._last_outcome
        self._attempts += 1
        row = NormalizedMessage(
            platform=self._target.platform, conversation_id=self._target.conversation_id,
            conversation_type=self._target.conversation_type, sender_id=self._nora_sender_id,
            sender_name=None, timestamp=int(time.time() * 1000),
            body=f"[poll] {question} ({' / '.join(options)})",
            raw={"tag_id": self._tag_id, "source": "poll", "doctrine_sha256": self._doctrine_sha256,
                 "poll": {"question": question, "options": list(options), "multiple": multiple}},
        )
        try:
            row_id = await self._store.append(
                message=row, is_nora=True, delivery_status=DeliveryStatus.PENDING)
        except Exception as error:  # noqa: BLE001 — logged by _log_failure
            self._log_failure("poll audit_write_failed; staying silent", error)
            self._last_outcome = "audit_write_failed"
            return self._last_outcome
        adapter = self._adapter
        if getattr(adapter, "action_owner", None) is None and hasattr(adapter, "bind_owner"):
            adapter = adapter.bind_owner(ActionOwner(kind="live_invocation", id=str(row_id)))

        async def create() -> SendResult:
            return await adapter.poll(target=self._target, question=question,
                                      options=options, multiple=multiple)

        try:
            result = (await create() if self._delivery_acts is None else (
                await self._delivery_acts.run("platform.poll", self._target, self._tag_id,
                                              self._attempts - 1, create, fulfils=True)
                or SendResult(ok=False, uncertain=True)))
        except ActRefused as refusal:
            return await self._poll_settled(row_id, SendResult(ok=False), str(refusal))
        except Exception as error:  # noqa: BLE001 — logged by _log_failure
            self._log_failure("poll raised", error)
            result = SendResult(ok=False, uncertain=True)
        return await self._poll_settled(row_id, result, "")

    async def _poll_settled(self, row_id: int, result: SendResult, refusal: str) -> str:
        """Settle the poll's audit row; only a confirmed create counts as delivered."""
        status = ("sent" if result.ok else "uncertain" if result.uncertain
                  else "failed" if result.supported else "unsupported")
        try:
            await self._store.set_delivery_outcome(
                row_id=row_id, ts=result.timestamp,
                status=(DeliveryStatus.SENT if result.ok else DeliveryStatus.UNCERTAIN
                        if result.uncertain else DeliveryStatus.FAILED),
                platform_message_id=result.platform_message_id if result.ok else None,
                platform_message_ids=tuple(result.platform_message_ids) if result.ok else None)
        except Exception as error:  # noqa: BLE001 — logged by _log_failure
            self._log_failure("poll delivery_status update failed", error)
        self._metrics.inc("nora_replies_total", status=status, platform=self._target.platform)
        if result.ok:
            self._sent_message_ids.append(row_id)
            self._delivered_count += 1
            self._on_delivered.settle()
        elif status != "unsupported":
            self._metrics.inc("nora_silent_failures_total", reason=f"send_{status}",
                              platform=self._target.platform, audience=self._audience)
        self._last_outcome = refusal or {"sent": "sent", "uncertain": "send_uncertain",
                                         "failed": "send_failed",
                                         "unsupported": "unsupported"}[status]
        return self._last_outcome

    async def vote(self, *, poll: str, options: tuple[str, ...]) -> str:
        """Replace her selection on a poll. Indexes only cross the wire, so only the publication
        hold applies; the vote is never the turn's answer. Returns as `poll` does."""
        if not (await self._send_permitted() if callable(self._send_permitted)
                else self._send_permitted):
            return "held"

        async def cast() -> SendResult:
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
            return "send_uncertain"
        return ("sent" if result.ok else "send_uncertain" if result.uncertain
                else "send_failed" if result.supported else "unsupported")

