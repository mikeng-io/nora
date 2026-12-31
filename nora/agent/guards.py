"""Guardrail enforcement (spec B). ReplyGuard is constructed fresh per tag, so counters
are per-invocation by construction rather than by bookkeeping.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from ..doctrine.loader import Doctrine
from ..documents.drawn import as_drawn
from ..domain.actions import ActionOwner, NeverSentError
from ..domain.audience import NOTICE_AUDIENCES, ONE_TIME_CODE
from ..domain.cards import card_lines, card_texts, read_card
from ..domain.kept import kept
from ..domain.lineage import PORTAL
from ..domain.media import MediaBlob
from ..domain.models import (
    ConversationTarget,
    DeliveryStatus,
    EditTarget,
    NormalizedMessage,
    Touch,
    TranscriptRow,
)
from ..domain.ports import OutboundAttachment, OutboundQuote, SendResult, Styled
from ..domain.room_hold import CURRENT_HOLD
from ..memory import STOPPED, ActRefused, BarredAs
from ..obs.metrics import Metrics
from .egress import (
    LeakGuard,
    barred_parts,
    has_position,
    internal_span,
    rows_behind,
    scan_identifiers,
    scan_reply,
)
from .links import LinkCarry
from .markdown import render_markdown
from .outbound import Outbound, OutboundComposer
from .poll_acts import PollActs
from .portal_line import PortalLine
from .tool_hooks import (
    ReplyGuard as ReplyGuard,
)
from .tool_hooks import (
    ToolCallLog as ToolCallLog,
)
from .tool_hooks import (
    _list_tool_names as _list_tool_names,
)
from .tool_hooks import (
    _unwrap_tool_status as _unwrap_tool_status,
)
from .tool_hooks import (
    unknown_arguments_veto as unknown_arguments_veto,
)
from .unsent import UnsentWords

log = logging.getLogger("nora.guards")

#: How far back in the room her own lines are read, only once a draft was found to repeat a row.
_SAID_LINES = 500
#: Between two of them, so that the end of one and the start of the next are never one sentence.
_LINE_BREAK = "\n\0\n"


def _answers(text: str, metadata: Mapping[str, Any] | None) -> bool:
    """Words, or the reaction GIF sent in their place; any other bare file answers nothing."""
    media = (metadata or {}).get("media")
    return bool(text.strip()) or (isinstance(media, Mapping) and media.get("mode") == "alone")


class DeliveredObserver(Protocol):
    """Notify engagement only after delivery. Indicator failures must never interrupt the turn."""

    async def prepare_reaction(self) -> None: ...

    def finish_reaction(self, *, ok: bool) -> None: ...

    def settle(self) -> None: ...


class _NoDeliveredObserver:
    """Allow delivery without a reaction observer."""

    async def prepare_reaction(self) -> None:
        return None

    def finish_reaction(self, *, ok: bool) -> None:
        return None

    def settle(self) -> None:
        return None


class Deliverer(PollActs):
    """Audit before sending. Count failed attempts to bound retries. Share the guard's message cap
    because its check runs first and mismatched caps silently enforce the smaller limit."""

    def __init__(
        self,
        *,
        store,
        adapter,
        target: ConversationTarget,
        doctrine: Doctrine,
        canary: str,
        tag_id: str,
        nora_sender_id: str,
        message_cap: int,
        audience: str,
        metrics: Metrics,
        on_delivered: DeliveredObserver | None = None,
        composer: OutboundComposer | None = None,
        links: LinkCarry | None = None,
        send_permitted: bool | Callable[[], Awaitable[bool]] = True,
        intent: str | None = None,
        content_checks: bool = True,
    ) -> None:
        # Fire turns retain their brief's intent in the audited message.
        self._content_checks = content_checks
        self._intent = intent
        self._store = store
        self._delivery_acts = getattr(store, "delivery_acts", None) if send_permitted else None
        self._adapter = adapter
        self._target = target
        self._tag_id = tag_id
        self._sent_message_ids: list[int] = []
        self._nora_sender_id = nora_sender_id
        # Which path is speaking: `"tag"` or `"heartbeat"`. Carried only onto
        # `nora_silent_failures_total`; see the class docstring.
        self._audience = audience
        self._metrics = metrics
        self._leak = LeakGuard(doctrine, canary)
        self._doctrine_sha256 = doctrine.sha256
        self._message_cap = message_cap
        # A no-op observer avoids branching on None after delivery.
        self._on_delivered = on_delivered or _NoDeliveredObserver()
        # Missing decoration leaves a plain message. Missing caps or audience labels could silently
        # restrict sends or charge failures to the wrong budget.
        self._composer = composer
        # A fresh carrier prevents links crossing turns.
        self._links = links if links is not None else LinkCarry()
        # A publisher can hold a guarded send before storing or wire delivery.
        self._send_permitted = send_permitted
        self._held_texts: list[str] = []
        self._attempts = 0
        # Count entries separately because guard refusals never reach the platform attempt latch.
        self._send_calls = 0
        self._delivered_count = 0
        self._reaction_delivered = False
        self._votes = 0
        self._polled = False
        self._unsure_votes: set[str] = set()
        self.send_unresolved = 0  # wire-admitted sends with no recorded outcome, or in doubt
        self.unsent: UnsentWords | None = None  # set by a `message_send` that takes a card
        # Every message actually SENT this turn, recorded with a fire turn's determination.
        # Populated only on a successful send, so a refused/failed message is never recorded.
        self._sent_texts: list[str] = []
        # A false result alone cannot distinguish guard refusal from a failed platform send.
        self._last_outcome = ""
        #: The parts of what she wrote that repeat barred words she was shown, by what barred them.
        self.repeats: Mapping[BarredAs, tuple[str, ...]] = {}
        # The room hold this pass speaks under; none outside a room's slot.
        self._hold = CURRENT_HOLD.get()
    @property
    def last_outcome(self) -> str:
        """Empty before the first call, then sent or a metric reason. A send_failed outcome means
        the platform rejected a message that passed the guards."""
        return self._last_outcome

    @property
    def sent_texts(self) -> tuple[str, ...]:
        """Every message actually sent this turn, in order. A tuple so a
        caller cannot mutate the Deliverer's record."""
        return tuple(self._sent_texts)

    @property
    def held_texts(self) -> tuple[str, ...]:
        """Messages held for the calling publisher, in order."""
        return tuple(self._held_texts)

    @property
    def held_count(self) -> int:
        """Compare across a delivery call to distinguish held sends from refusals."""
        return len(self._held_texts)

    @property
    def delivered(self) -> bool:
        return self._delivered_count > 0 or self._reaction_delivered

    @property
    def sent_message_ids(self) -> tuple[int, ...]:
        return tuple(self._sent_message_ids)

    @property
    def delivered_count(self) -> int:
        """How many messages actually reached the group this tag.

        `delivered` is derived from this counter, so the two cannot disagree.
        `nora_messages_per_tag` reads it.
        """
        return self._delivered_count

    @property
    def attempts(self) -> int:
        """Messages this tag has SPENT: sent, refused, or failed in flight."""
        return self._attempts

    @property
    def attempted(self) -> bool:
        return self._attempts > 0

    @property
    def called(self) -> bool:
        """Include calls refused before a platform attempt so recovery can tell whether the model
        tried."""
        return self._send_calls > 0

    @property
    def exhausted(self) -> bool:
        """Use the message cap because one attempt need not exhaust a multi-message turn."""
        return self._attempts >= self._message_cap

    def _log_failure(self, event: str, error: Exception) -> None:
        otp = self._audience == ONE_TIME_CODE  # its tag names the challenge
        notice = self._audience in NOTICE_AUDIENCES  # an error may quote the row with its text
        log.error("%s (tag=%s): %s", event, "one-time code" if otp else self._tag_id,
                  type(error).__name__, exc_info=None if notice else error)

    async def _compose(self, styled: Styled) -> Outbound:
        """Preserve styled text if optional mention lookup fails."""
        if self._composer is None:
            return Outbound(styled)
        try:
            return await self._composer.compose(styled)
        except Exception:                  # decoration is never fatal
            log.exception("compose raised (tag=%s); sending plain text", self._tag_id)
            return Outbound(styled)

    async def _withheld(self, text: str) -> bool:
        """Whether this send may not go now: held for publication, or its matter was stopped."""
        try:
            allowed = (await self._send_permitted() if callable(self._send_permitted)
                       else self._send_permitted)
        except ActRefused as refusal:
            self._last_outcome = str(refusal)
            return True
        if not allowed:
            self._held_texts.append(text)
            self._last_outcome = "held"
        return not allowed

    async def _said_here(self, *forms: str) -> str:
        """What Nora has sent to this room, if one of `forms` repeats words not to be shared."""
        if not any(map(internal_span, forms)):
            return ""
        try:
            lines = await self._store.recent(
                conversation_id=self._target.conversation_id, limit=_SAID_LINES)
            sent = [line for line in lines
                    if line.is_nora and line.delivery_status == DeliveryStatus.SENT]
            cards = [card_texts(card.spec) for line in sent if (card := read_card(line.raw_json))]
        except Exception as error:  # noqa: BLE001 - logged by _log_failure
            self._log_failure("own lines unreadable; the draft is judged without them", error)
            return ""
        # What a GIF was searched by is kept behind its caption and never sent.
        bodies = [(line.body or "").partition("[GIF: ")[0] for line in sent]
        return _LINE_BREAK.join((*bodies, *cards, *map(as_drawn, cards)))

    def _repeats_internal(self, form: str, *, said: str, drawn: str | None = None) -> str | None:
        """`internal_span`, naming in the log the rows whose words it finds."""
        kind = internal_span(form, drawn=drawn, said=said)
        if kind:
            log.warning("draft repeats what may not be shared (tag=%s, rows=%s)", self._tag_id,
                        ", ".join(rows_behind(form, drawn=drawn, said=said)))
        return kind

    def _explain(self, kind: str, written: str, said: str) -> None:
        """Keep which parts of `written` were barred: her own words, never a link code added."""
        self.repeats = barred_parts(written, said=said) if kind == "internal_exposure" else {}

    async def _admit(self, texts: tuple[str, ...]) -> bool:
        """The cap, content guards and hold a reply passes, for each text and all of them joined."""
        if self.exhausted:
            self._metrics.inc("nora_guard_vetoes_total", rule="R-2")
            self._last_outcome = "cap_spent"
            return False
        failure = ""
        drafted = (*texts, "\n".join(texts)) if len(texts) > 1 else texts
        # Both forms, as `deliver` checks them: Markdown can split an identifier or uncover one.
        scanned = tuple(f for t in drafted for f in (t, render_markdown(t).text))
        said = await self._said_here(*scanned)
        kinds = (self._repeats_internal(t, said=said)
                 or scan_reply(t, content_checks=self._content_checks) for t in scanned)
        if not all(t.strip() for t in texts):
            failure = "empty_reply"
        elif any(self._leak.check(t) for t in scanned):
            self._metrics.inc("nora_leak_blocks_total")
            failure = "doctrine_leak"
        elif kind := next((k for k in kinds if k), ""):
            self._metrics.inc("nora_egress_blocks_total", kind=kind)
            self._explain(kind, "\n".join(texts), said)
            failure = "egress_block"
        if failure:
            self._metrics.inc("nora_silent_failures_total", reason=failure,
                              platform=self._target.platform, audience=self._audience)
            self._last_outcome = failure
            return False
        return await self._hold_confirmed() and not await self._withheld("\n".join(texts))

    async def card_fault(self, text: str, spec: Mapping[str, Any]) -> str:
        """Why a card may not go beside `text`, by the guards `deliver` asks, or "". It is judged on
        its own whatever is wrong with the text, then with the text as it leaves. A text at fault
        itself is `deliver`'s."""
        def fault(written: str, drawn: str) -> str:
            if self._leak.check(written) or self._leak.check(drawn):
                return "doctrine_leak"
            return self._repeats_internal(written, drawn=drawn, said=heard) or next(
                (k for f in (written, drawn)
                 if (k := scan_identifiers(f, content_checks=self._content_checks))), "")

        said, lines = card_texts(spec), card_lines(spec)
        card = said, as_drawn(said)
        heard = await self._said_here(
            *card, f"{text}\n{card[0]}", f"{render_markdown(text).text}\n{card[1]}")
        if any(self._links.scrub(form) != form for form in card):
            return "document_link"
        # The portal withholds positions from what it shows, whatever the content checks say.
        found = fault(*card) or ("coordinate" if has_position((lines, as_drawn(lines))) else "")
        if not found:
            text = self._links.scrub(text)
            plain = render_markdown(text).text
            if not fault(text, plain):
                found = fault(f"{text}\n{card[0]}", f"{plain}\n{card[1]}")
        if found == "doctrine_leak":
            self._metrics.inc("nora_leak_blocks_total")
        elif found:
            self._metrics.inc("nora_egress_blocks_total", kind=found)
        return found

    async def react(self, *, emoji: str, row: TranscriptRow, quote: OutboundQuote) -> bool:
        """An authored reaction is a reply, recorded beside its target, never as text."""
        self._send_calls += 1
        if not await self._admit((emoji,)):
            return False
        self._attempts += 1
        ok = withdrawn = False
        supported = True
        try:
            await self._on_delivered.prepare_reaction()
            async def react():
                if self._hold_lapsed():
                    return SendResult(ok=False, never_left=True)
                return await self._adapter.react(
                    target=self._target, emoji=emoji, to_author=quote.author_id,
                    to_timestamp=quote.ts, to_message_id=quote.platform_message_id or "",
                )

            result = (
                await react() if self._delivery_acts is None else await self._delivery_acts.run(
                    "platform.reaction", self._target, self._tag_id, self._attempts - 1, react,
                    author=quote.author_id,
                )
            )
            if result is not None:
                ok, supported = result.ok, result.supported
        except ActRefused as refusal:
            withdrawn = str(refusal) == STOPPED
        except Exception:
            log.exception("reaction failed (tag=%s)", self._tag_id)
        finally:
            self._on_delivered.finish_reaction(ok=ok)
        if withdrawn:
            self._last_outcome = STOPPED
            return False
        status = "sent" if ok else "failed" if supported else "unsupported"
        self._last_outcome = "sent" if ok else "send_failed" if supported else "unsupported"
        self._metrics.inc("nora_reactions_total", phase="reply", status=status,
                          platform=self._target.platform)
        if supported:
            self._metrics.inc("nora_replies_total", status=status, platform=self._target.platform)
        if not ok and supported:
            self._metrics.inc("nora_silent_failures_total", reason="send_failed",
                              platform=self._target.platform, audience=self._audience)
        if not ok:
            return False
        self._reaction_delivered = True
        message = NormalizedMessage(
            platform=self._target.platform, conversation_id=self._target.conversation_id,
            conversation_type=self._target.conversation_type,
            sender_id=self._nora_sender_id, sender_name=None,
            timestamp=int(time.time() * 1000), body="",
            raw={"tag_id": self._tag_id, "doctrine_sha256": self._doctrine_sha256},
            touch=Touch(kind="reaction", target=EditTarget(
                message_id=quote.platform_message_id or "",
                sent_ts=None if quote.platform_message_id else quote.ts),
                        target_author=quote.author_id, emoji=emoji),
        )
        try:
            await self._store.append_reaction(message_id=row.id, message=message, person_id=None)
        except Exception:
            # The platform already confirmed it. Do not invite a duplicate reaction.
            log.exception("reaction audit failed (tag=%s)", self._tag_id)
        self._on_delivered.settle()
        return True

    def _settled(self, result: SendResult, *, answers: bool) -> bool:
        """Close a send; an answer that may have arrived stays open: recovery never repeats it."""
        uncertain = getattr(result, "uncertain", False)
        if not (answers and uncertain):
            self.send_unresolved -= 1
        arrived = result.ok or uncertain
        if self.unsent is not None and answers and arrived:
            self.unsent.answered()
        return result.ok

    async def _record_outcome(self, row_id: int, result: SendResult, *, stopped: bool) -> None:
        try:
            await self._store.set_delivery_outcome(
                row_id=row_id,
                status=(DeliveryStatus.SENT if result.ok else DeliveryStatus.UNCERTAIN
                        if getattr(result, "uncertain", False) else DeliveryStatus.WITHHELD
                        if stopped else DeliveryStatus.FAILED),
                ts=result.timestamp,          # the platform's stamp, not ours
                # Save a handle for edits, reactions and quotes only on confirmed sends
                # because failures and uncertain sends cannot establish an ID.
                platform_message_id=result.platform_message_id if result.ok else None,
                platform_message_ids=(tuple(result.platform_message_ids)
                                      if result.ok else None),
            )
        except Exception as error:  # noqa: BLE001 — logged by _log_failure
            self._log_failure("delivery_status update failed", error)

    def _prepare_draft(
        self,
        text: str,
        *,
        source: str,
        attachments: tuple[OutboundAttachment, ...],
        record_text: str | None,
        media_blobs: tuple[MediaBlob, ...],
    ) -> tuple[
        str,
        str | None,
        tuple[OutboundAttachment, ...],
        tuple[MediaBlob, ...],
        tuple[OutboundAttachment, ...],
    ] | None:
        self._send_calls += 1
        if self.exhausted:
            log.warning("delivery refused: %d message(s) already spent of %d (tag=%s)",
                        self._attempts, self._message_cap, self._tag_id)
            self._metrics.inc("nora_guard_vetoes_total", rule="R-2")
            self._last_outcome = "cap_spent"
            return None
        if (not text or not text.strip()) and not attachments:
            log.warning("delivery refused: empty reply (tag=%s)", self._tag_id)
            self._metrics.inc("nora_silent_failures_total", reason="empty_reply",
                              platform=self._target.platform, audience=self._audience)
            self._last_outcome = "empty_reply"
            return None
        # Restore links after rejecting empty drafts so links alone cannot trigger a send. Do this
        # before the single render and egress scans so guards check what leaves.
        if record_text is not None:
            # Recorded GIF captions must match the links the room saw.
            record_text = self._links.scrub(record_text)
        stripped_before, documents_before = self._links.stripped, self._links.documents_added
        # A message the turn ends on may carry the not-saved note after a catalog read alone; a
        # `reply_send` may be a progress message, so it does not (`LinkCarry.apply`).
        text, carried = self._links.apply(text, final=source != "tool")
        documents = self._links.documents_added - documents_before
        if carried - documents > 0:
            self._metrics.inc("nora_reply_links_carried_total", outcome="appended")
        if documents:
            self._metrics.inc("nora_reply_links_carried_total", outcome="document_added")
        if self._links.stripped > stripped_before:
            # Reject document links absent from this turn's tool results.
            self._metrics.inc("nora_reply_links_carried_total", outcome="stripped")
            if not text.strip() and not attachments:
                # Recheck for a blank reply because stripping the only link may leave nothing to
                # send.
                log.warning("delivery refused: empty after removing a made-up link (tag=%s)",
                            self._tag_id)
                self._metrics.inc(
                    "nora_silent_failures_total", reason="empty_reply",
                    platform=self._target.platform, audience=self._audience,
                )
                self._last_outcome = "empty_reply"
                return None
        # Attach carried media after the empty check so it cannot rescue a blank draft.
        carried_media, carried_blobs = self._links.pending_media
        if carried_media:
            attachments = (*attachments, *carried_media)
            media_blobs = (*media_blobs, *carried_blobs)
        return text, record_text, attachments, media_blobs, carried_media

    def _record_block(self, reason: str, log_fmt: str, detail: str) -> None:
        log.error(log_fmt, detail, self._tag_id)
        self._metrics.inc("nora_silent_failures_total", reason=reason,
                          platform=self._target.platform, audience=self._audience)
        self._last_outcome = reason

    def _bind_adapter(self, row_id: int) -> Any:
        # Bind bridge sends only after the pending message row exists because it authorizes live
        # invocation. Never replace an existing work or challenge owner.
        adapter = self._adapter
        bind_owner = getattr(adapter, "bind_owner", None)
        if bind_owner is not None and getattr(adapter, "action_owner", None) is None:
            return bind_owner(ActionOwner(kind="live_invocation", id=str(row_id)))
        return adapter

    async def _persist_pending_row(
        self,
        row: NormalizedMessage,
        *,
        fulfils: bool,
        attachments: tuple[OutboundAttachment, ...],
        wire_text: str,
    ) -> tuple[PortalLine | None, int] | None:
        line = (await PortalLine.of(self._store, self._adapter, row, self._attempts - 1, fulfils,
                                    attachments, wire_text)
                if self._target.platform == PORTAL else None)
        try:                                                   # record-first
            row_id = line.row_id if line else await kept(self._store.append(
                message=row, is_nora=True, delivery_status=DeliveryStatus.PENDING,
            ), self._never_left)
        except Exception as error:  # noqa: BLE001 — logged by _log_failure
            self._log_failure("audit_write_failed; staying silent", error)
            self._metrics.inc(
                "nora_silent_failures_total", reason="audit_write_failed",
                platform=self._target.platform, audience=self._audience,
            )
            self._last_outcome = "audit_write_failed"
            return None
        return line, row_id

    def _finalize_delivery(
        self,
        *,
        result: SendResult,
        act_refusal: str | None,
        line: PortalLine | None,
        row_id: int,
        source: str,
        text: str,
        outbound: Outbound,
        attachments: tuple[OutboundAttachment, ...],
        carried_media: tuple[OutboundAttachment, ...],
        fulfils: bool,
        record_metadata: Mapping[str, Any] | None,
    ) -> bool:
        if result.ok:
            self._sent_message_ids.append(line.row_id if line else row_id)
            self._delivered_count += 1
            # Fallback is visible delivery, never model-authored success.
            if source != "fallback" and (not attachments or outbound.text.strip()):
                self._sent_texts.append(outbound.text)
            self._metrics.inc("nora_replies_total", status="sent", platform=self._target.platform)
            # Signal delivery immediately because draining the loop can take another model round.
            # Fallback is settled too: it was delivered, and a lingering indicator would misreport.
            self._on_delivered.settle()
            # Consume sent document links so later messages do not repeat them.
            self._links.mark_sent(text)
            if carried_media:
                self._links.media_sent()
                self._metrics.inc("nora_reply_links_carried_total", outcome="media_attached")
        elif getattr(result, "uncertain", False):
            # Not a proven non-send: its own status and reason, never folded into `failed`, and
            # still a possible silent failure, so the counter keeps it under the honest reason.
            self._metrics.inc("nora_replies_total", status="uncertain",
                              platform=self._target.platform)
            self._metrics.inc("nora_silent_failures_total", reason="send_uncertain",
                              platform=self._target.platform, audience=self._audience)
        elif act_refusal != STOPPED:  # what a person stopped is withheld, not a failed send
            self._metrics.inc("nora_replies_total", status="failed", platform=self._target.platform)
            self._metrics.inc("nora_silent_failures_total", reason="send_failed",
                              platform=self._target.platform, audience=self._audience)
        # Resolve uncertain sends explicitly: a pending message row keeps bridge authority alive.
        lapsed = self._hold is not None and self._hold.lost and not result.ok
        self._last_outcome = act_refusal or ("hold_unconfirmed" if lapsed else None) or (
            "sent" if result.ok else "send_uncertain" if getattr(result, "uncertain", False)
            else "send_failed")
        return self._settled(result, answers=fulfils and _answers(outbound.text, record_metadata))

    async def deliver(
        self, text: str, *, source: str = "tool", fulfils: bool = True,
        attachments: tuple[OutboundAttachment, ...] = (),
        record_text: str | None = None,
        record_metadata: Mapping[str, Any] | None = None,
        media_blobs: tuple[MediaBlob, ...] = (),
        quote: OutboundQuote | None = None,
    ) -> bool:
        drafted = text
        prepared = self._prepare_draft(
            text, source=source, attachments=attachments,
            record_text=record_text, media_blobs=media_blobs,
        )
        if prepared is None:
            return False
        text, record_text, attachments, media_blobs, carried_media = prepared

        # Render once so guards, audit and transport share the text and its style offsets.
        styled = render_markdown(text)
        # Check both forms: removing Markdown delimiters can reveal or obscure a doctrine match.
        reason = self._leak.check(styled.text) or self._leak.check(drafted)
        if reason:
            self._metrics.inc("nora_leak_blocks_total")
            self._record_block("doctrine_leak", "doctrine_leak_blocked: %s (tag=%s)", reason)
            return False
        # Markdown can uncover a span or destroy an identifier boundary.
        said = await self._said_here(styled.text, drafted)
        kind = (
            self._repeats_internal(styled.text, said=said)
            or self._repeats_internal(drafted, said=said)
            or scan_reply(styled.text, content_checks=self._content_checks)
            or scan_reply(drafted, content_checks=self._content_checks)
        )
        if kind:
            self._metrics.inc("nora_egress_blocks_total", kind=kind)
            self._explain(kind, drafted, said)
            self._record_block("egress_block", "egress_blocked: %s (tag=%s)", kind)
            return False
        # The room's hold first: the decision after it may use up the one try a draft has.
        if not await self._hold_confirmed():
            return False
        if await self._withheld(styled.text):
            log.info("send withheld: %s (tag=%s, %d chars)",
                     self._last_outcome, self._tag_id, len(styled.text))
            return False

        self._attempts += 1
        # Keep the text and its ranges together. The composer fixes the final wire offsets.
        outbound = await self._compose(styled)
        raw = {"tag_id": self._tag_id, "source": source,
               "doctrine_sha256": self._doctrine_sha256,
               **({} if self._intent is None else {"intent": self._intent}),
               **({} if record_metadata is None else dict(record_metadata))}
        row = NormalizedMessage(
            platform=self._target.platform, conversation_id=self._target.conversation_id,
            conversation_type=self._target.conversation_type, sender_id=self._nora_sender_id,
            sender_name=None, timestamp=int(time.time() * 1000),
            # Record the wire's readable mention text so the transcript can render it.
            body=outbound.text if record_text is None else record_text,
            raw=raw, media_blobs=media_blobs,
        )
        recorded = await self._persist_pending_row(
            row, fulfils=fulfils, attachments=attachments, wire_text=outbound.text,
        )
        if recorded is None:
            return False
        line, row_id = recorded

        adapter = self._bind_adapter(row_id)
        self.send_unresolved += 1
        act_refusal, told = None, SendResult(ok=False)  # all that is known, should anything raise
        try:
            async def send() -> SendResult:
                nonlocal told
                if self._hold_lapsed():
                    # A line's act stays open under its handle: the turn run again writes it.
                    return SendResult(ok=False, uncertain=line is not None,
                                      never_left=line is None)
                told = SendResult(ok=False, uncertain=True)
                told = await (line.record() if line else adapter.send(
                    target=self._target, text=outbound.text,
                    mentions=outbound.mentions, styles=outbound.styles,
                    preview=outbound.preview, attachments=attachments, quote=quote,
                ))
                return told

            if self._delivery_acts is None:
                result = await send()
            else:
                turn = self._audience not in NOTICE_AUDIENCES  # else no model stands behind it
                result = (await self._delivery_acts.run(
                    "platform.otp" if self._audience == ONE_TIME_CODE else "platform.reply",
                    self._target, self._tag_id.removeprefix("otp-"),
                    self._attempts - 1, send, from_pass=turn, fulfils=fulfils and turn,
                    author=None if turn else self._target.conversation_id,
                    identity_key=line.handle if line else None,
                )) or SendResult(ok=False)
        except asyncio.CancelledError:
            if line is None and not told.ok and not told.uncertain:  # nobody was asked
                await self._never_left(row_id)
            raise
        except ActRefused as refusal:
            act_refusal = str(refusal)
            result = SendResult(ok=False)
        except Exception as error:  # noqa: BLE001 — logged by _log_failure
            self._log_failure("send raised", error)
            # What the platform said stands, also where only the record of it failed.
            never = isinstance(error, NeverSentError) and not told.ok
            result = SendResult(ok=False) if never else told

        if line is None:
            await self._record_outcome(row_id, result, stopped=act_refusal == STOPPED)
        return self._finalize_delivery(
            result=result, act_refusal=act_refusal, line=line, row_id=row_id,
            source=source, text=text, outbound=outbound, attachments=attachments,
            carried_media=carried_media, fulfils=fulfils, record_metadata=record_metadata,
        )
