"""Guardrail enforcement (spec B). ReplyGuard is constructed fresh per tag, so counters
are per-invocation by construction rather than by bookkeeping.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from datetime import datetime
from typing import Any, Protocol

from pydantic import TypeAdapter
from strands.hooks import (
    AfterModelCallEvent,
    AfterToolCallEvent,
    BeforeModelCallEvent,
    BeforeToolCallEvent,
    HookProvider,
    HookRegistry,
)

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.entries.conversation import MESSAGE_MODE_BUDGETS
from nora.agent.toolkit.clock import utc_now
from nora.memory import begin_pass_tool, record_pass_tool

from ..doctrine.loader import Doctrine
from ..domain.actions import ActionOwner
from ..domain.audience import ONE_TIME_CODE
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
from ..memory import ActRefused
from ..obs.metrics import Metrics
from . import tool_choice
from .call_ledger import CallLedger
from .egress import LeakGuard, internal_span, scan_reply
from .links import LinkCarry
from .markdown import render_markdown
from .outbound import Outbound, OutboundComposer

log = logging.getLogger("nora.guards")

#: A send flag, validated as Strands validates the tool's own input.
_SEND_FLAG: TypeAdapter[bool | None] = TypeAdapter(bool | None)


def _flag(tool_input: Mapping[str, Any], key: str) -> bool:
    """A send flag read with pydantic's lax bool; unreadable is False."""
    try:
        return bool(_SEND_FLAG.validate_python(tool_input.get(key)))
    except ValueError:
        return False


def _message_budget_key(tool_input: Mapping[str, Any]) -> str:
    for argument in ("room", "media", "reaction"):
        if tool_input.get(argument) is not None:
            return f"message_send.{argument}"
    return "message_send"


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





class Deliverer:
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
        # Hold cooldown replies after guards and before audit so a deliberate hold still counts as a
        # send call.
        self._send_permitted = send_permitted
        # Retain only guarded text so the shadow can show what a held send would have delivered.
        self._held_texts: list[str] = []
        self._attempts = 0
        # Count entries separately because guard refusals never reach the platform attempt latch.
        self._send_calls = 0
        self._delivered_count = 0
        self._reaction_delivered = False
        self.send_unresolved = 0  # wire-admitted sends with no recorded outcome
        # Every message actually SENT this turn, recorded with a fire turn's
        # determination. Populated only on a successful send, so a
        # refused/failed message is never recorded.
        self._sent_texts: list[str] = []
        # A false result alone cannot distinguish guard refusal from a failed platform send.
        self._last_outcome = ""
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
        """Every message the participation cooldown HELD this turn (the
        shadow-mode seam), in order. Read-only like `sent_texts`; empty on every
        path that has no cooldown."""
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

    async def _compose(self, styled: Styled) -> Outbound:
        """Preserve styled text if optional mention lookup fails."""
        if self._composer is None:
            return Outbound(styled)
        try:
            return await self._composer.compose(styled)
        except Exception:                  # decoration is never fatal
            log.exception("compose raised (tag=%s); sending plain text", self._tag_id)
            return Outbound(styled)

    async def react(self, *, emoji: str, row: TranscriptRow, quote: OutboundQuote) -> bool:
        """An authored reaction is a reply, recorded beside its target, never as text."""
        self._send_calls += 1
        if self.exhausted:
            self._metrics.inc("nora_guard_vetoes_total", rule="R-2")
            self._last_outcome = "cap_spent"
            return False
        if not emoji.strip():
            self._metrics.inc("nora_silent_failures_total", reason="empty_reply",
                              platform=self._target.platform, audience=self._audience)
            self._last_outcome = "empty_reply"
            return False
        if self._leak.check(emoji):
            self._metrics.inc("nora_leak_blocks_total")
            self._metrics.inc("nora_silent_failures_total", reason="doctrine_leak",
                              platform=self._target.platform, audience=self._audience)
            self._last_outcome = "doctrine_leak"
            return False
        kind = internal_span(emoji) or scan_reply(emoji, content_checks=self._content_checks)
        if kind:
            self._metrics.inc("nora_egress_blocks_total", kind=kind)
            self._metrics.inc("nora_silent_failures_total", reason="egress_block",
                              platform=self._target.platform, audience=self._audience)
            self._last_outcome = "egress_block"
            return False
        if not (await self._send_permitted() if callable(self._send_permitted)
                else self._send_permitted):
            self._held_texts.append(emoji)
            self._last_outcome = "cooldown_held"
            return False
        self._attempts += 1
        ok = False
        supported = True
        try:
            await self._on_delivered.prepare_reaction()
            async def react():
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
        except Exception:
            log.exception("reaction failed (tag=%s)", self._tag_id)
        finally:
            self._on_delivered.finish_reaction(ok=ok)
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

    async def deliver(
        self, text: str, *, source: str = "tool",
        attachments: tuple[OutboundAttachment, ...] = (),
        record_text: str | None = None,
        record_metadata: Mapping[str, Any] | None = None,
        media_blobs: tuple[MediaBlob, ...] = (),
        quote: OutboundQuote | None = None,
    ) -> bool:
        self._send_calls += 1
        if self.exhausted:
            log.warning(
                "delivery refused: %d message(s) already spent of %d (tag=%s)",
                self._attempts, self._message_cap, self._tag_id,
            )
            self._metrics.inc("nora_guard_vetoes_total", rule="R-2")
            self._last_outcome = "cap_spent"
            return False

        drafted = text

        if (not text or not text.strip()) and not attachments:
            log.warning("delivery refused: empty reply (tag=%s)", self._tag_id)
            self._metrics.inc(
                "nora_silent_failures_total", reason="empty_reply",
                platform=self._target.platform, audience=self._audience,
            )
            self._last_outcome = "empty_reply"
            return False

        # Restore links after rejecting empty drafts so links alone cannot trigger a send. Do this
        # before the single render and egress scans so guards check what leaves.
        if record_text is not None:
            # Recorded GIF captions must match the links the room saw.
            record_text = self._links.scrub(record_text)
        stripped_before, documents_before = self._links.stripped, self._links.documents_added
        # A message the turn ends on may carry the not-saved note after a catalog
        # read alone; a `reply_send` may be a progress message, so it does not
        # (`LinkCarry.apply`).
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
                return False

        # Attach carried media after the empty check so it cannot rescue a blank draft.
        carried_media, carried_blobs = self._links.pending_media
        if carried_media:
            attachments = (*attachments, *carried_media)
            media_blobs = (*media_blobs, *carried_blobs)

        # Render once so guards, audit and transport share the text and its style offsets.
        styled = render_markdown(text)

        # Check both forms because removing Markdown delimiters can reveal or obscure a doctrine
        # match.
        reason = self._leak.check(styled.text) or self._leak.check(drafted)
        if reason:
            log.error("doctrine_leak_blocked: %s (tag=%s)", reason, self._tag_id)
            self._metrics.inc("nora_leak_blocks_total")
            self._metrics.inc(
                "nora_silent_failures_total", reason="doctrine_leak",
                platform=self._target.platform, audience=self._audience,
            )
            self._last_outcome = "doctrine_leak"
            return False

        # Markdown can uncover a span or destroy an identifier boundary.
        kind = (
            internal_span(styled.text) or internal_span(drafted)
            or scan_reply(styled.text, content_checks=self._content_checks)
            or scan_reply(drafted, content_checks=self._content_checks)
        )
        if kind:
            log.error("egress_blocked: %s (tag=%s)", kind, self._tag_id)
            self._metrics.inc("nora_egress_blocks_total", kind=kind)
            self._metrics.inc(
                "nora_silent_failures_total", reason="egress_block",
                platform=self._target.platform, audience=self._audience,
            )
            self._last_outcome = "egress_block"
            return False

        # Apply the last-inch send decision before auditing or reaching the wire.
        if not (await self._send_permitted() if callable(self._send_permitted)
                else self._send_permitted):
            log.info(
                "send held by the participation cooldown (tag=%s, %d chars)",
                self._tag_id, len(styled.text),
            )
            # Retained for the shadow mirror ("what she WOULD have said") after
            # every guard above has passed on the text.
            self._held_texts.append(styled.text)
            self._last_outcome = "cooldown_held"
            return False

        self._attempts += 1
        # Keep the text and its ranges together. The composer fixes the final wire offsets.
        outbound = await self._compose(styled)
        row = NormalizedMessage(
            platform=self._target.platform,
            conversation_id=self._target.conversation_id,
            conversation_type=self._target.conversation_type,
            sender_id=self._nora_sender_id,
            sender_name=None,
            timestamp=int(time.time() * 1000),
            # Record the wire's readable mention text so the transcript can render it.
            body=outbound.text if record_text is None else record_text,
            raw={"tag_id": self._tag_id, "source": source,
                 "doctrine_sha256": self._doctrine_sha256,
                 **({} if self._intent is None else {"intent": self._intent}),
                 **({} if record_metadata is None else dict(record_metadata))},
            media_blobs=media_blobs,
        )
        try:                                                   # record-first
            row_id = await self._store.append(
                message=row, is_nora=True, delivery_status=DeliveryStatus.PENDING,
            )
        except Exception:
            log.exception("audit_write_failed (tag=%s); staying silent", self._tag_id)
            self._metrics.inc(
                "nora_silent_failures_total", reason="audit_write_failed",
                platform=self._target.platform, audience=self._audience,
            )
            self._last_outcome = "audit_write_failed"
            return False

        # Bind bridge sends only after the pending audit row exists because it authorizes live
        # invocation. Never replace an existing work or challenge owner.
        adapter = self._adapter
        bind_owner = getattr(adapter, "bind_owner", None)
        if bind_owner is not None and getattr(adapter, "action_owner", None) is None:
            adapter = bind_owner(ActionOwner(kind="live_invocation", id=str(row_id)))
        self.send_unresolved += 1
        act_refusal = None
        try:
            async def send() -> SendResult:
                return await adapter.send(
                    target=self._target, text=outbound.text,
                    mentions=outbound.mentions, styles=outbound.styles,
                    preview=outbound.preview, attachments=attachments, quote=quote,
                )

            if self._delivery_acts is None:
                result = await send()
            else:
                otp = self._audience == ONE_TIME_CODE
                result = (await self._delivery_acts.run(
                    "platform.otp" if otp else "platform.reply",
                    self._target, self._tag_id.removeprefix("otp-") if otp else self._tag_id,
                    self._attempts - 1, send, from_pass=not otp,
                    author=self._target.conversation_id if otp else None,
                )) or SendResult(ok=False)
        except ActRefused as refusal:
            act_refusal = str(refusal)
            result = SendResult(ok=False)
        except Exception:
            log.exception("send raised (tag=%s)", self._tag_id)
            result = SendResult(ok=False)

        try:
            await self._store.set_delivery_outcome(
                row_id=row_id,
                status=(DeliveryStatus.SENT if result.ok
                        else DeliveryStatus.UNCERTAIN
                        if getattr(result, "uncertain", False)
                        else DeliveryStatus.FAILED),
                ts=result.timestamp,          # the platform's stamp, not ours
                # Save a handle for edits, reactions and quotes only on confirmed sends because
                # failures and uncertain sends cannot establish an ID.
                platform_message_id=(
                    result.platform_message_id if result.ok else None),
                platform_message_ids=(
                    tuple(result.platform_message_ids)
                    if result.ok else None),
            )
        except Exception:
            log.exception("delivery_status update failed (tag=%s)", self._tag_id)

        if result.ok:
            self._sent_message_ids.append(row_id)
            self._delivered_count += 1
            # Fallback counts as visible delivery but cannot establish model-authored success.
            if source != "fallback" and (not attachments or outbound.text.strip()):
                self._sent_texts.append(outbound.text)
            self._metrics.inc("nora_replies_total", status="sent", platform=self._target.platform)
            # Signal delivery immediately because draining the loop can take another model round.
            # Fallback is settled too: it was delivered, and a lingering indicator would misreport.
            self._on_delivered.settle()
        elif getattr(result, "uncertain", False):
            # Not a proven non-send: its own status and reason, never folded
            # into `failed` — and still a possible silent failure, so the
            # counter keeps it visible under the honest reason.
            self._metrics.inc("nora_replies_total", status="uncertain",
                              platform=self._target.platform)
            self._metrics.inc(
                "nora_silent_failures_total", reason="send_uncertain",
                platform=self._target.platform, audience=self._audience,
            )
        else:
            self._metrics.inc("nora_replies_total", status="failed", platform=self._target.platform)
            self._metrics.inc(
                "nora_silent_failures_total", reason="send_failed",
                platform=self._target.platform, audience=self._audience,
            )
        if result.ok:
            # Consume sent document links so later messages do not repeat them.
            self._links.mark_sent(text)
            if carried_media:
                self._links.media_sent()
                self._metrics.inc("nora_reply_links_carried_total", outcome="media_attached")
        # Resolve uncertain sends explicitly because leaving the audit pending keeps bridge
        # authority alive.
        self._last_outcome = act_refusal or (
            "sent" if result.ok else "send_uncertain"
            if getattr(result, "uncertain", False) else "send_failed"
        )
        self.send_unresolved -= 1
        return result.ok


def _list_tool_names(names: Any) -> str:
    """Sort names for deterministic unknown-tool guidance."""
    ordered = sorted(names)
    if len(ordered) <= 1:
        return ", ".join(ordered)
    return ", ".join(ordered[:-1]) + " or " + ordered[-1]


def _unknown_argument_result(
    tool_name: str, *, unknown: frozenset[str], accepted: frozenset[str],
) -> str:
    """Return argument vetoes in the same status and note format as tool results."""
    what_it_takes = (
        f"It accepts {_list_tool_names(accepted)}." if accepted
        else "It takes no arguments."
    )
    note = (
        f"{tool_name} does not declare {_list_tool_names(unknown)}. "
        f"{what_it_takes} Call it again with only the arguments it accepts."
    )
    # Not `unavailable`: that means "could not check" and stays true for the whole turn, so a
    # malformed call would read as a broken tool; this call, as written, could not run.
    return json.dumps({"status": "bad_arguments", "note": note})


def unknown_arguments_veto(
    tool_name: str, tool_input: dict, param_names: Mapping[str, frozenset[str]] | None,
) -> str | None:
    """Reject undeclared arguments only for known signatures. Missing metadata, including plugin and
    MCP tools, cannot justify a veto."""
    if param_names is None:
        return None
    accepted = param_names.get(tool_name)
    if accepted is None:
        return None
    # Exempt: an invented conversation_id is counted and never vetoed, on the tag path and here.
    unknown = frozenset(tool_input or {}) - accepted - {"conversation_id"}
    if not unknown:
        return None
    return _unknown_argument_result(tool_name, unknown=unknown, accepted=accepted)


def _unwrap_tool_status(result: Any) -> str | None:
    """Read the semantic status inside Strands' result envelope."""
    try:
        content = result["content"]
        payload = json.loads(content[0]["text"])
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        return None
    return payload.get("status") if isinstance(payload, dict) else None


class ToolCallLog(HookProvider):
    """Cache successful recallable tools and retain every in-pass call."""

    def __init__(
        self, *, conversation_id: str, conversation_type: str, tag_id: str,
        cacheable: frozenset[str], store: Any, metrics: Metrics,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._conversation_id = conversation_id
        self._conversation_type = conversation_type
        self._tag_id = tag_id
        self._cacheable = cacheable
        self._store = store
        self._metrics = metrics
        self._clock = clock

    def _before_pass_tool(self, event: BeforeToolCallEvent) -> None:
        begin_pass_tool(dict(event.tool_use))

    async def _record_pass_tool(self, event: AfterToolCallEvent) -> None:
        try:
            result = event.result
            status = (
                "cancelled" if getattr(event, "cancel_message", None) is not None else
                _unwrap_tool_status(result) or result["status"]
            )
            await record_pass_tool(dict(event.tool_use), status, result.get("content", ()))
        except Exception:
            log.exception("Pass tool evidence write failed")

    async def _after_tool_async(self, event: Any) -> None:
        try:
            if getattr(event, "cancel_message", None) is not None:
                return
            name = (getattr(event, "tool_use", None) or {}).get("name", "")
            if name not in self._cacheable:
                return
            if _unwrap_tool_status(event.result) != "ok":
                return
            if self._store is None:
                return
            tool_input = (getattr(event, "tool_use", None) or {}).get("input") or {}
            # Only public name lookups are safe to replay without a new disclosure.
            if name == "place_read" and (
                tool_input.get("lat") is not None or tool_input.get("lng") is not None
            ):
                return
            # Cache the semantic payload rather than the SDK envelope.
            try:
                tool_result = json.loads(event.result["content"][0]["text"])
            except (KeyError, IndexError, TypeError, json.JSONDecodeError):
                return
            from uuid import uuid4

            from nora.domain.tool_call_log import ToolCallLogEntry

            entry = ToolCallLogEntry(
                id=uuid4(), conversation_id=self._conversation_id,
                conversation_type=self._conversation_type, tag_id=self._tag_id,
                tool_name=name, tool_input=tool_input, tool_result=tool_result,
                created_at=self._clock(),
            )
            await self._store.append(entry)
            self._metrics.inc("nora_tool_call_log_writes_total", tool=name, outcome="ok")
        except Exception:
            # Decoration on a turn that has already completed correctly without
            # it: a log write must never cost the reply that already went out.
            log.exception("ToolCallLog write failed; ignoring")
            self._metrics.inc(
                "nora_tool_call_log_writes_total",
                tool=name if "name" in locals() else "unknown",
                outcome="failed",
            )

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self._before_pass_tool)
        registry.add_callback(AfterToolCallEvent, self._record_pass_tool)
        registry.add_callback(AfterToolCallEvent, self._after_tool_async)


class ReplyGuard(HookProvider):
    """Keep veto state per tag and separate pure decisions from SDK hooks. `terminal` has no
    default: under required tool choice a guard that ends no turn could never stop the loop."""

    def __init__(
        self, *, conversation_id: str, budgets: Mapping[str, int],
        terminal: Collection[str], deliverer=None, metrics: Metrics,
        forced_first_tool: str | None = None,
        lookups: Collection[str] | None = None,
        param_names: Mapping[str, frozenset[str]] | None = None,
    ) -> None:
        self._conversation_id = conversation_id
        self._budgets = dict(budgets)
        self._terminal = frozenset(terminal)
        self._deliverer = deliverer
        self._metrics = metrics
        # None disables this rule on tags because a direct question merits an answer even when a
        # lookup fails. An empty set enables a rule that cannot fire.
        self._lookups = frozenset(lookups) if lookups is not None else None
        # Distinguish no lookup from lookups that ran but found no evidence.
        self._lookups_made = 0
        self._lookups_found = 0
        # Share reservation semantics with Dreamer so parallel calls count immediately.
        self._ledger = CallLedger({
            **self._budgets,
            **(MESSAGE_MODE_BUDGETS if "message_send" in self._budgets else {}),
        })
        self.recovering_reply = False
        # Set by `_after_tool` when a terminal verb has actually RUN, not when
        # one was merely attempted. See `_before_model`.
        self._spoke = False
        self._turn_is_over = False
        # A landed local heads-up leaves its answer outstanding for prose recovery.
        self._followup_owed = False
        # Recovery must ignore synthetic assistant text emitted by a guard cancellation.
        self.cancelled_model_call = False
        # None abstains. Release the forced tool after the first model call so later calls can
        # answer.
        self._forced_first_tool = forced_first_tool
        # Count completions because the SDK fires the before hook on every retry.
        self._model_calls = 0
        # An admitted, uncancelled call not yet counted: a retry must not advance the count, and a
        # cancelled call's synthesized response must not count as an answer.
        self._model_call_in_flight = False
        # Use callable signatures for accepted input names. None disables the check instead of
        # marking every parameter unknown.
        self._param_names: Mapping[str, frozenset[str]] | None = param_names

    def _veto(self, rule: str, message: str) -> str:
        self._metrics.inc("nora_guard_vetoes_total", rule=rule)
        log.warning("guard veto %s: %s", rule, message)
        return message

    @property
    def counts(self) -> dict[str, int]:
        """Calls that COMPLETED this tag, per tool. The ledger's own dict, read
        by the guard test files."""
        return self._ledger.counts

    def record(self, tool_name: str) -> None:
        self._ledger.record(tool_name)

    def reserve(self, tool_name: str, *, ref: str = "") -> None:
        """Mark a call ADMITTED BUT NOT YET FINISHED, so it counts against the
        ceiling while it runs (see `nora.agent.call_ledger`)."""
        self._ledger.reserve(tool_name, ref=ref)

    def release(self, tool_name: str, *, ref: str = "") -> None:
        """Drop a reservation, whatever the call's outcome."""
        self._ledger.release(tool_name, ref=ref)

    def evaluate(self, tool_name: str, tool_input: dict) -> str | None:
        if tool_name not in self._budgets:
            return self._veto(
                "R-7", f"The tool {tool_name!r} does not exist. "
                       f"Use {_list_tool_names(self._budgets)}.",
            )

        # Reject extra arguments before Strands silently drops them during validation.
        bad_arguments = unknown_arguments_veto(tool_name, tool_input, self._param_names)
        if bad_arguments is not None:
            return self._veto("R-99", bad_arguments)

        # Check raw input before Strands drops undeclared arguments. Count only supplied
        # conversation IDs because valid calls omit the bound ID. Workers cannot redirect transcript
        # reads.
        target = (tool_input or {}).get("conversation_id")
        if target is not None and target != self._conversation_id:
            log.warning(
                "tool scope mismatch on %s: model supplied conversation_id=%r (not a "
                "parameter of any tool); the bound %r is used regardless",
                tool_name, target, self._conversation_id,
            )
            self._metrics.inc("nora_tool_scope_violations_total", tool=tool_name)

        send = tool_name == "message_send"
        message_mode = _message_budget_key(tool_input or {}) if send else tool_name
        if self.recovering_reply and (
            not send or message_mode != "message_send"
            or (tool_input or {}).get("reply_to") is not None
            or (tool_input or {}).get("caption") is not None
            or _flag(tool_input or {}, "more") or _flag(tool_input or {}, "heads_up")
        ):
            return self._veto("R-3", "Send the recovered text here without other arguments.")

        # Count finished and in-flight calls before checking the delivery latch.
        # Relays and attachments have their own allowances, so they cannot
        # exhaust the text budget of the calling room.
        if self._ledger.at_ceiling(message_mode):
            if message_mode == "message_send":
                # Keep both ceilings under the delivery label because the refusal looks identical.
                # Review both when changing the cap.
                return self._veto(
                    "R-2", "You already sent your reply. Do not call message_send "
                           "again. If you still need something, use one of the "
                           "other tools; otherwise finish your turn.",
                )
            # Quote reservations too so a parallel veto never suggests the model has calls left.
            spent = self._ledger.spent(message_mode)
            if tool_name == "skills":
                # Each skill name loads different content, so a generic reuse warning would promise
                # unavailable context.
                return self._veto(
                    "R-7", f"You already called {spent} skill(s) this turn, and "
                           "that is the limit. Any skill that did not come back is "
                           "not in front of you: answer from the ones that did, "
                           "and say you cannot check the rest rather than "
                           "describing what they say.",
                )
            spec = NATIVE_TOOLS.get(tool_name)
            if spec is not None and not spec.read_only:
                # A write tool's earlier calls may all have failed, so "you have
                # that context" is false and "answer" invites a claim it did not
                # earn.
                return self._veto(
                    "R-7", f"You already called {tool_name} {spent} time(s), which is the "
                           "limit, and no more will run. Only a call that returned ok did "
                           "anything: say what was not done, and do not say it was.",
                )
            return self._veto(
                "R-7", f"You already called {tool_name} "
                       f"{spent} time(s) and have that context. "
                       "Answer from what you already have.",
            )

        if message_mode == "message_send":
            text = (tool_input or {}).get("text")
            if (isinstance(text, str) and not text.strip()
                    and (tool_input or {}).get("caption") is None):
                return self._veto("R-4", "Your reply text is empty. "
                                         "Send real text or end your turn.")
            # Consult the deliverer's attempt latch because only it knows what reached the platform.
            if self._deliverer is not None and self._deliverer.exhausted:
                return self._veto(
                    "R-2", "You already sent your reply. Do not call message_send "
                           "again. If you still need something, use one of the "
                           "other tools; otherwise finish your turn.",
                )
            # Veto empty or unavailable lookup reports in unsolicited turns because they lack
            # grounding. Direct questions still deserve an answer.
            if (self._lookups is not None and self._lookups_made > 0
                    and self._lookups_found == 0):
                return self._veto(
                    "R-97",
                    f"You looked {self._lookups_made} time(s) this turn and "
                    "every one came back empty, so you hold nothing this room "
                    "does not. Nobody called you here — taking the floor to "
                    "report that you found nothing is not something the room "
                    "can use. Either look somewhere that would actually have "
                    "it, or say nothing and end your turn: silence is the "
                    "complete answer here.",
                )

        return None

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self._before_tool)
        registry.add_callback(AfterToolCallEvent, self._after_tool)
        registry.add_callback(BeforeModelCallEvent, self._before_model)
        registry.add_callback(AfterModelCallEvent, self._after_model)

    @property
    def answer_still_owed(self) -> bool:
        return not (self._deliverer and self._deliverer.delivered) or self.reply_still_owed

    @property
    def reply_still_owed(self) -> bool:
        """A landed local heads-up still owes the answer it announced."""
        return self._followup_owed

    @staticmethod
    def _landed(result: Any) -> bool:
        try:
            text = result["content"][0]["text"]
        except (KeyError, IndexError, TypeError):
            return False
        if not isinstance(text, str):
            return False
        if text.strip() in ("sent", "held_for_review"):
            return True
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            return False
        return isinstance(payload, dict) and payload.get("status") in {"ok", "held_for_review"}

    @staticmethod
    def _reply_closes_turn(name: str, tool_input: Any, result: Any) -> bool:
        """True when a landed local `message_send` carried no `more` or `heads_up`."""
        if name != "message_send" or not isinstance(tool_input, dict):
            return False
        if tool_input.get("room") is not None:
            return False
        if _flag(tool_input, "more") or _flag(tool_input, "heads_up"):
            return False
        return ReplyGuard._landed(result)

    def _before_model(self, event: BeforeModelCallEvent) -> None:
        """Cancel at the cap before relaxing tool choice so skipped calls never mutate the model."""
        if self._turn_is_over:
            event.cancel = "Reply already sent — the turn is finished."
            # Mark cancellation so recovery cannot deliver the SDK's synthetic assistant text.
            self.cancelled_model_call = True
            return
        model = getattr(getattr(event, "agent", None), "model", None)
        # A real call from here on. Set before the `_spoke` return so a relaxed
        # call is counted like any other.
        self._model_call_in_flight = True
        # Which call this is, counting from 1: completed calls plus this one. A
        # retry pass re-enters here with `_model_calls` unchanged, so it
        # re-computes the same index and re-applies the same pin.
        call_index = self._model_calls + 1
        if self.recovering_reply:
            return
        if self._spoke:
            tool_choice.relax(model)
            return
        # Release the first-call pin only before speech. Keep tools required because prose alone
        # cannot deliver. After speech, leave the relaxed choice alone.
        if self._forced_first_tool is not None:
            if call_index == 1:
                tool_choice.force(model, self._forced_first_tool)
            elif call_index == 2:
                tool_choice.require(model)

    def _after_model(self, event: AfterModelCallEvent) -> None:
        """Count answers since retries repeat before hooks and later hooks may set retry."""
        try:
            if not self._model_call_in_flight:
                return                      # a call this guard cancelled
            if getattr(event, "exception", None) is not None:
                return                      # attempt failed; a retry re-uses the index
            self._model_calls += 1
            self._model_call_in_flight = False
        except Exception:
            log.exception("ReplyGuard._after_model raised; ignoring")

    def _before_tool(self, event) -> None:
        try:
            tool_use = getattr(event, "tool_use", None) or {}
            name = tool_use.get("name", "")
            tool_input = tool_use.get("input") or {}
            if not name:
                return
            message = self.evaluate(name, tool_input)
            if message:
                event.cancel_tool = message
                return
            # Reserve before parallel siblings check the budget.
            key = _message_budget_key(tool_input) if name == "message_send" else name
            self.reserve(key, ref=str(tool_use.get("toolUseId") or ""))
        except Exception:
            log.exception("ReplyGuard._before_tool raised; allowing the call")

    def _after_tool(self, event) -> None:
        """Release on every exit, then charge only calls that actually ran."""
        try:
            # Release first because failed calls also stop running and must leave capacity for later
            # calls.
            tool_use = getattr(event, "tool_use", None) or {}
            name = tool_use.get("name", "")
            # Use toolUseId because a vetoed sibling also fires this hook without a reservation.
            tool_input = tool_use.get("input") or {}
            key = _message_budget_key(tool_input) if name == "message_send" else name
            self.release(key, ref=str(tool_use.get("toolUseId") or ""))
            if getattr(event, "exception", None) is not None:
                return                       # a failed call does not consume budget
            # Only cancel_message distinguishes a veto with no exception. Do not spend the terminal
            # budget or the model could lose its only chance to correct the reply.
            if getattr(event, "cancel_message", None) is not None:
                return
            self.record(key)
            # Only completed lookups count, and successful evidence lasts through the turn.
            local_transcript = name == "transcript_read" and (
                tool_use.get("input") or {}
            ).get("room") is None
            if self._lookups is not None and name in self._lookups and not local_transcript:
                self._lookups_made += 1
                if _unwrap_tool_status(getattr(event, "result", None)) == "ok":
                    self._lookups_found += 1
            if name not in self._terminal:
                return
            if name == "message_send":
                if tool_input.get("room") is not None:
                    return
                result = getattr(event, "result", None)
                if self._landed(result):
                    self._spoke = True
                    self._followup_owed = _flag(tool_input, "heads_up")
                    self._turn_is_over |= self._reply_closes_turn(name, tool_input, result)
                if (key == name and not _flag(tool_input, "more")
                        and not _flag(tool_input, "heads_up")):
                    self._turn_is_over |= self.counts[name] >= self._budgets[name]
            else:
                self._spoke = True
                self._turn_is_over |= self.counts.get(name, 0) >= self._budgets.get(name, 0)
        except Exception:
            log.exception("ReplyGuard._after_tool raised; ignoring")
