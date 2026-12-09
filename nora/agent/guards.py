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

#: `send_reply`'s `more`, validated as Strands validates the tool's own input.
_MORE: TypeAdapter[bool | None] = TypeAdapter(bool | None)


def _flag(tool_input: Mapping[str, Any], key: str) -> bool:
    """A `send_reply` flag read the way the tool reads it (pydantic's lax
    bool); unreadable is False."""
    try:
        return bool(_MORE.validate_python(tool_input.get(key)))
    except ValueError:
        return False


class DeliveredObserver(Protocol):
    """Told once a reply has actually reached the group (DEC-83).
    A delivery-lifecycle port so `Deliverer` (in `nora.agent`) never imports the reaction stage in
    `nora.engagement`, which the layered import contract forbids in that direction."""

    async def prepare_reaction(self) -> None: ...

    def finish_reaction(self, *, ok: bool) -> None: ...

    def settle(self) -> None: ...


class _NoDeliveredObserver:
    """The default.
    Constructed PER `Deliverer` rather than shared as a module-level instance:
    `tests/architecture/test_no_module_level_mutable_singletons.py` refuses one, even for a
    stateless object, so nobody has to re-audit statelessness on later edits."""

    async def prepare_reaction(self) -> None:
        return None

    def finish_reaction(self, *, ok: bool) -> None:
        return None

    def settle(self) -> None:
        return None





class Deliverer:
    """Bounded delivery: audit-first, then send.
    The ONLY caller of adapter.send()."""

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
        # Told when a reply actually reaches the group (DEC-83). Defaults to a
        # no-op so `Deliverer` never branches on None at the call site.
        self._on_delivered = on_delivered or _NoDeliveredObserver()
        # What decoration rides with the text (`nora.agent.outbound`).
        # `deliver.build` takes it with no default, so the production callers still have to
        # decide.
        self._composer = composer
        # DEC-89: the links `place_info` minted this turn, shared with the tools
        # (`nora.agent.links.LinkCarry`).
        # Defaults to a fresh empty carrier, which appends nothing.
        self._links = links if links is not None else LinkCarry()
        # The participation occasion's SEND cooldown, enforced at the last inch: `False` means
        # "evaluate, but if she concludes 'speak', hold the message".
        # Defaults True (the tag path and the heartbeat have no cooldown); only
        # `FirePath.speak(occasion, send_permitted=...)` passes False.
        self._send_permitted = send_permitted
        # The held-text seam: a message the cooldown held is retained here, so the shadow mirror
        # can answer "what she WOULD have said" for a held send.
        # Appended only after every guard has measured the text, exposed read-only, and never
        # fed anywhere: the room never heard it.
        self._held_texts: list[str] = []
        self._attempts = 0
        # Every `deliver()` ENTRY, whether or not it survived the guards.
        # Distinct from `_attempts`, which counts the ones that reached the platform: R-2's
        # latch counts attempts (an empty reply does not consume a message,
        # `test_an_empty_reply_does_not_consume_the_latch`), while `check_outcome` asks whether
        # the model called `send_reply` AT ALL.
        self._send_calls = 0
        self._delivered_count = 0
        self._reaction_delivered = False
        self.send_unresolved = 0  # wire-admitted sends with no recorded outcome
        # Every message actually SENT this turn, recorded with a fire turn's determination.
        # Populated only on a successful send, so a refused/failed message is never recorded.
        self._sent_texts: list[str] = []
        # WHY the last `deliver` answered as it did.
        # `deliver` returns a bool, which cannot tell a guard refusal from a send that reached
        # the wire and failed there; both are False.
        self._last_outcome = ""
    @property
    def last_outcome(self) -> str:
        """How the last `deliver` ended: `"sent"`, or the reason it did not.
        `""` before the first call."""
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
        """How many sends the cooldown or the shadow gate HELD this turn.
        The four model-facing send tools read this across one `deliver` call to tell a HOLD from a
        REFUSAL: `deliver` answers `False` to both, and a model that cannot tell them apart rewrites
        and calls again, costing a model call per retry and leaving near-identical drafts on
        `held_texts`."""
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
        `delivered` is derived from this counter, so the two cannot disagree."""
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
        """Did the model call `send_reply` at all, however it went?
        `attempted` asks whether a message reached the platform; this asks whether she TRIED."""
        return self._send_calls > 0

    @property
    def exhausted(self) -> bool:
        """No message left: R-2's latch, generalised to `message_cap`.
        `ReplyGuard` asks this rather than `attempted`: with the cap at 1 the two are the same
        predicate, and above 1 `attempted` would refuse the second message."""
        return self._attempts >= self._message_cap

    async def _compose(self, styled: Styled) -> Outbound:
        """`styled` as an `Outbound`: decorated if a composer is wired, bare if not.
        The `except` is not redundant with `compose`'s own never-raise contract."""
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
        if self.exhausted:                                     # R-2
            log.warning(
                "delivery refused: %d message(s) already spent of %d (tag=%s)",
                self._attempts, self._message_cap, self._tag_id,
            )
            self._metrics.inc("nora_guard_vetoes_total", rule="R-2")
            self._last_outcome = "cap_spent"
            return False

        # Render Markdown once so the guards, audit and transport share its text and ranges.
        drafted = text

        if (not text or not text.strip()) and not attachments:  # R-4
            log.warning("delivery refused: empty reply (tag=%s)", self._tag_id)
            self._metrics.inc(
                "nora_silent_failures_total", reason="empty_reply",
                platform=self._target.platform, audience=self._audience,
            )
            self._last_outcome = "empty_reply"
            return False

        # DEC-89: put back the links this reply EARNED and dropped.
        # The position is pinned by three constraints: - AFTER R-4, so a link can never rescue
        # an empty reply into a sent one (R-4 reads the DRAFT: the authored reply must be
        # non-empty). - BEFORE the render, so `render_markdown` is called ONCE
        # (`test_the_composer_is_handed_the_rendered_value`); a second call is a second model of
        # one message. - BEFORE R-6/R-18, so those guards measure the bytes that actually LEAVE.
        if record_text is not None:
            # R-100: the recorded copy of a GIF caption never keeps a link the
            # room did not see.
            record_text = self._links.scrub(record_text)
        stripped_before, documents_before = self._links.stripped, self._links.documents_added
        # A message the turn ends on may carry the not-saved note after a catalog read alone; a
        # `send_reply` may be a progress message, so it does not (`LinkCarry.apply`).
        text, carried = self._links.apply(text, final=source != "tool")
        documents = self._links.documents_added - documents_before
        if carried - documents > 0:
            self._metrics.inc("nora_reply_links_carried_total", outcome="appended")
        if documents:
            self._metrics.inc("nora_reply_links_carried_total", outcome="document_added")
        if self._links.stripped > stripped_before:
            # R-100: a link to one of our documents that no tool handed her this
            # turn.
            self._metrics.inc("nora_reply_links_carried_total", outcome="stripped")
            if not text.strip() and not attachments:
                # R-4 again, on what is left: a reply that was only a made-up link
                # is now empty, and a blank message must not go out.
                log.warning("delivery refused: empty after removing a made-up link (tag=%s)",
                            self._tag_id)
                self._metrics.inc(
                    "nora_silent_failures_total", reason="empty_reply",
                    platform=self._target.platform, audience=self._audience,
                )
                self._last_outcome = "empty_reply"
                return False

        # Media code carries for this turn (a finished video clip) rides on the message, after
        # R-4 for the links' reason: it never makes an empty reply sendable.
        # Merged with the message's own attachments, so whichever message is sent first carries
        # it.
        carried_media, carried_blobs = self._links.pending_media
        if carried_media:
            attachments = (*attachments, *carried_media)
            media_blobs = (*media_blobs, *carried_blobs)

        # DEC-82: the one interpretation of this reply.
        # `render_markdown` removes the emphasis delimiters and produces the offsets into what
        # is left, so the text and its ranges are never separated.
        styled = render_markdown(text)

        # R-6 against BOTH forms, because the Markdown rewrite cuts both ways.
        # Converting emphasis to a style does not weaken this: `styled.text` is the string the
        # guard measures, and the ranges ride in a parallel field.
        reason = self._leak.check(styled.text) or self._leak.check(drafted)  # R-6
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

        # Durable-owner binding for bridge adapters: the committed pending audit row above IS
        # the live_invocation authority — its id is bound HERE, the only place the row exists
        # yet (bind_owner before `deliver.build` would bind an id that does not exist).
        # An adapter already carrying a work/otp_challenge owner is never rebound; an adapter
        # without bind_owner is not a bridge adapter at all.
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
                # The platform's own handle for the message — what a later inbound
                # reaction/edit/quote names it by (`find_edited`'s `platform_message_id` match).
                # Only on a CONFIRMED send: a failed or uncertain one never minted the id it
                # would claim.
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
            # The never-silent fallback (`source="fallback"`) is delivered to the group, so the
            # turn counts as non-silent (`delivered`), but it is a canned apology, not Nora's
            # authored words, so it stays out of `sent_texts` and is never recorded as what she
            # said.
            if source != "fallback" and (not attachments or outbound.text.strip()):
                self._sent_texts.append(outbound.text)
            self._metrics.inc("nora_replies_total", status="sent", platform=self._target.platform)
            # DEC-83: the group can see the reply now, so mark the turn done now rather than
            # when the agent loop drains, a whole extra model round trip later.
            # Told to a collaborator, not a callback (the `__init__`-only seam rule); the
            # default is a no-op.
            self._on_delivered.settle()
        elif getattr(result, "uncertain", False):
            # Not a proven non-send: its own status and reason, never folded into `failed` — and
            # still a possible silent failure, so the counter keeps it visible under the honest
            # reason.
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
            # R-100: a document link that went out in this message is not added
            # to the next one.
            self._links.mark_sent(text)
            if carried_media:
                self._links.media_sent()
                self._metrics.inc("nora_reply_links_carried_total", outcome="media_attached")
        # The row still RESOLVES on an uncertain send — as `uncertain`, not `failed` (a pending
        # row would keep the live_invocation owner valid and invite a blind second send; calling
        # it failed misreports an outcome nobody disproved).
        # The durable truth is the action row's, and the outcome name keeps the in-process view
        # equally honest.
        self._last_outcome = act_refusal or (
            "sent" if result.ok else "send_uncertain"
            if getattr(result, "uncertain", False) else "send_failed"
        )
        self.send_unresolved -= 1
        return result.ok


def _list_tool_names(names: Any) -> str:
    """`"now, load_transcript or send_reply"`, sorted so the R-7 unknown-tool
    message is deterministic."""
    ordered = sorted(names)
    if len(ordered) <= 1:
        return ", ".join(ordered)
    return ", ".join(ordered[:-1]) + " or " + ordered[-1]


def _unknown_argument_result(
    tool_name: str, *, unknown: frozenset[str], accepted: frozenset[str],
) -> str:
    """
    R-99's veto text, in Nora's own status-result shape (R-27): a JSON object carrying
    `status`/`note`, the same two keys every dict-returning tool's own bad-input answer carries
    (see `instagram_read`'s "Give exactly one of person, handle or link" in `nora.agent.tools`).
    `unavailable` means "I could not check" and, per `conduct.md`, stays true of the whole turn
    afterwards; this veto's text also reaches the debrief/Standing fold unfiltered
    (`nora.engagement.debrief_render._block`'s `toolResult` branch), so a malformed call
    misreported as a broken tool could fold a false "I can't check that" into her
    self-knowledge.
"""
    what_it_takes = (
        f"It accepts {_list_tool_names(accepted)}." if accepted
        else "It takes no arguments."
    )
    note = (
        f"{tool_name} does not declare {_list_tool_names(unknown)}. "
        f"{what_it_takes} Call it again with only the arguments it accepts."
    )
    return json.dumps({"status": "bad_arguments", "note": note})


def unknown_arguments_veto(
    tool_name: str, tool_input: dict, param_names: Mapping[str, frozenset[str]] | None,
) -> str | None:
    """R-99's whole check, shared by `ReplyGuard.evaluate` (the tag/participation path) and
    `DreamGuard.evaluate` (`nora.agent.dream_guard`, a Dreamer pass) so both use one implementation
    of the exemption and the message shape.
    `param_names` absent (`None`, the rule off) or missing this tool's own entry (a plugin tool like
    `skills`, or an MCP tool folded in only through `allowed_mcp`; neither is built by
    `build_tool_specs`, so `ToolRegistry.tool_param_names()` has no signature for them) both mean
    "cannot verify", never "reject everything": a guard with no schema data must not invent a veto
    it cannot ground (R-27's fail-closed direction applied to the check itself)."""
    if param_names is None:
        return None
    accepted = param_names.get(tool_name)
    if accepted is None:
        return None
    unknown = frozenset(tool_input or {}) - accepted - {"conversation_id"}
    if not unknown:
        return None
    return _unknown_argument_result(tool_name, unknown=unknown, accepted=accepted)


def _unwrap_tool_status(result: Any) -> str | None:
    """
    The tool's OWN status (`ok`/`refused`/`unavailable`/...), unwrapped from Strands'
    success/error envelope. Every native tool returns a plain dict with no `content` key, so
    `DecoratedFunctionTool._wrap_tool_result` takes its else branch: `content` becomes
    `[{"text": json.dumps(the_tools_own_dict)}]`.
"""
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
    """Model-facing veto logic (R-2/R-3/R-4/R-7).
    Constructed fresh per tag."""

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
        # R-97's set, or None.
        # `None` is the rule OFF and the default, because the rule is false of the tag path:
        # there she was called, and "I looked and there is nothing" is an answer she owes the
        # person who asked.
        self._lookups = frozenset(lookups) if lookups is not None else None
        # R-97's two counters: lookups that RAN this turn, and how many answered `ok`.
        # Two numbers, because the rule turns on the difference between "she never looked"
        # (speak from what is already in front of her) and "she looked and everything came back
        # empty" (nothing to say).
        self._lookups_made = 0
        self._lookups_found = 0
        # Completed calls and admitted-but-unfinished ones, in one object
        # (`nora.agent.call_ledger`): DEC-33's reservation, held here so `DreamGuard` enforces
        # the identical ceiling with the identical code.
        self._ledger = CallLedger(self._budgets)
        # Set by `_after_tool` when a terminal verb has actually RUN, not when
        # one was merely attempted. See `_before_model`.
        self._spoke = False
        self._turn_is_over = False
        # A heads-up that still owes its answer: the last landed `send_reply`
        # carried `heads_up=true`. Read by `reply_still_owed`.
        self._heads_up_owed = False
        # Did THIS guard cancel a model call?
        # Public because `nora.engagement.pipeline` and `nora.app.fire` read it to refuse
        # DEC-93's recovery: the text such a turn ends with is this class's veto string, not
        # anything the model authored.
        self.cancelled_model_call = False
        # Routing (`nora.agent.intent_router`): a tool to FORCE via `tool_choice` on the turn's
        # FIRST model call, or None to abstain.
        # The counter lets `_before_model` force on call 1 and release the pin on call 2; a pin
        # left in place would make her call it every pass and never `send_reply`.
        self._forced_first_tool = forced_first_tool
        # Model calls that COMPLETED, not attempts.
        # `BeforeModelCallEvent` fires inside the retry loop
        # (`strands/event_loop/event_loop.py::_handle_model_execution`: the `while True:`
        # invokes it at the top of every pass, and both the exception path and the
        # hook-requested path `continue` back to it), so counting there would let a
        # throttle-retry of the first call release the `forced_first_tool` pin before any
        # successful call had used it.
        self._model_calls = 0
        # A real (not cancelled) model call is admitted and not yet counted.
        # Distinguishes the retry pass, which must not advance the counter, from a fresh call,
        # and keeps a call this guard cancelled out of the count: Strands fires
        # `AfterModelCallEvent` with a synthesised stop response for a cancelled call,
        # indistinguishable from a real answer at that event alone.
        self._model_call_in_flight = False
        # R-99: each tool's accepted parameter names, keyed by tool name, derived from the
        # callable's own signature (`ToolRegistry.tool_param_names()`), like
        # `terminal`/`budgets`.
        # `None` means the rule is OFF (as for `lookups`), not "everything is unknown".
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

        # R-99: an argument the tool's OWN signature does not declare must not run silently.
        # Strands' generated pydantic model ignores any key it does not declare
        # (`FunctionToolMetadata.validate_input`, built by `_create_input_model` with no
        # `model_config`; pydantic v2's default is `extra="ignore"`), so `media_fetch(file=...)`
        # arrived empty.
        bad_arguments = unknown_arguments_veto(tool_name, tool_input, self._param_names)
        if bad_arguments is not None:
            return self._veto("R-99", bad_arguments)

        # R-3: scope is held by construction (DEC-21) and, since DEC-24, not even expressible:
        # no tool declares a conversation parameter, so `load_transcript` reads the closure
        # value and `send_reply` calls `deliverer.deliver(text)` against a target its
        # `Deliverer` bound at construction.
        # This is not dead code (R-17: a counter that can never increment is indistinguishable
        # from a deleted one).
        target = (tool_input or {}).get("conversation_id")
        if target is not None and target != self._conversation_id:
            log.warning(
                "tool scope mismatch on %s: model supplied conversation_id=%r (not a "
                "parameter of any tool); the bound %r is used regardless",
                tool_name, target, self._conversation_id,
            )
            self._metrics.inc("nora_tool_scope_violations_total", tool=tool_name)

        # R-7's per-tool budget, and for `send_reply` the message cap.
        # THIS CHECK RUNS BEFORE R-2's latch below, and that ordering is half of DEC-32.
        if self._ledger.at_ceiling(tool_name):
            if tool_name == "send_reply":
                # Labelled R-2 although the BUDGET is what refused it: the model-facing sentence
                # is the same either way, and the rule an operator cares about is "one reply per
                # tag".
                # This counter cannot tell the two branches apart, so anyone changing the cap
                # must read them together.
                return self._veto(
                    "R-2", "You already sent your reply. Do not call send_reply "
                           "again. If you still need something, use one of the "
                           "other tools; otherwise finish your turn.",
                )
            # The number the model is TOLD is finished plus in-flight, not `counts` alone:
            # vetoing the fifth call of a parallel batch while saying "you already called it 0
            # time(s)" contradicts itself and reads as a reason to retry.
            spent = self._ledger.spent(tool_name)
            if tool_name == "skills":
                # The one budgeted tool whose repeat call returns DIFFERENT content, because the
                # argument selects which body loads.
                # Every other budgeted tool is rationed on the premise that a second call
                # returns the identical answer, which is what makes "have that context, answer
                # from what you already have" true for them.
                return self._veto(
                    "R-7", f"You already called {spent} skill(s) this turn, and "
                           "that is the limit. Any skill that did not come back is "
                           "not in front of you: answer from the ones that did, "
                           "and say you cannot check the rest rather than "
                           "describing what they say.",
                )
            spec = NATIVE_TOOLS.get(tool_name)
            if spec is not None and not spec.read_only:
                # A write tool's earlier calls may all have failed, so "you have that context"
                # is false and "answer" invites a claim it did not earn.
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

        if tool_name == "send_reply":
            text = (tool_input or {}).get("text") or ""
            if not text.strip():
                return self._veto("R-4", "Your reply text is empty. "
                                         "Send real text or end your turn.")
            # R-2's latch, the authoritative bounded-delivery mechanism (spec S4), asked of the
            # DELIVERER rather than recomputed here.
            # `exhausted`, not `attempted` (DEC-42): `attempted` would refuse the second
            # `send_reply` by the latch instead of the budget, leaving multi-message dead after
            # the budget was raised.
            if self._deliverer is not None and self._deliverer.exhausted:
                return self._veto(
                    "R-2", "You already sent your reply. Do not call send_reply "
                           "again. If you still need something, use one of the "
                           "other tools; otherwise finish your turn.",
                )
            # R-97: a turn nobody asked for does not take the floor to report an absence.
            # In tagged mode "I don't know" is an obligation, because she was called; in
            # participation nobody called her, and announcing the absence is participation
            # speech without grounding.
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

    def _terminal_budget_spent(self) -> bool:
        """True once NO terminal verb can be called again this turn.
        With `send_reply`'s budget at 1 it is the same predicate as "a terminal verb has run", so
        raising the budget stops it firing after the first message without any other edit."""
        return bool(self._terminal) and all(
            self.counts.get(name, 0) >= self._budgets.get(name, 0) for name in self._terminal
        )

    @property
    def answer_still_owed(self) -> bool:
        return not (self._deliverer and self._deliverer.delivered) or self.reply_still_owed

    @property
    def reply_still_owed(self) -> bool:
        """
        Her last landed `send_reply` was a heads-up (`heads_up=true`): the answer she
        announced has not reached the room. `nora.engagement.pipeline` reads it to let
        DEC-93's recovery, the salvage and the cut-off fallback run although something WAS
        delivered; otherwise a delivered heads-up would disable all three, and an answer she
        then wrote as prose would be dropped while the turn read as `replied`.
    """
        return self._heads_up_owed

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
        """True when a `send_reply` that LANDED said it was the last (DEC-42).
        After her first message the relaxed loop makes one more full model call so she can send a
        second, and that call almost always ends with nothing while re-sending the whole input."""
        if name not in {"send_reply", "reaction_send"}:
            return False
        # Read `more` the way the TOOL does: Strands validates the input with pydantic's lax
        # bool, so "true", "True", 1 and "yes" are all True to the tool, and an `is True` here
        # would end a turn the tool saw as continuing.
        # An unreadable value means the call itself failed validation, so it never carries a
        # `sent` word below.
        if not isinstance(tool_input, dict):
            return False
        for key in ("more", "heads_up"):
            try:
                if _MORE.validate_python(tool_input.get(key)):
                    return False
            except ValueError:
                return False
        return ReplyGuard._landed(result)

    def _before_model(self, event: BeforeModelCallEvent) -> None:
        """Relax `tool_choice` once she has spoken; end the turn at the cap.
        `tool_choice="required"` (see `nora.agent.factory`) is what makes this model call
        `send_reply` at all, but it applies to EVERY turn, so once the reply has gone the model is
        still forced to call something and the loop cannot terminate; it would run until the
        invocation timeout, costing time and resolving the indicator wrongly (the timeout path exits
        before `delivered` is set, so a succeeded turn would show the group a failure)."""
        if self._turn_is_over:
            event.cancel = "Reply already sent — the turn is finished."
            # DEC-93: this turn's last "assistant text" is now the guard's, not hers.
            # Strands synthesises `message={"content":[{"text": cancel_text}]}` with
            # `stop_reason="end_turn"` for a cancelled model call
            # (`strands/event_loop/event_loop.py`), indistinguishable from the model having
            # written prose, and this string passes R-6 and R-18, so nothing downstream would
            # stop it reaching the group.
            self.cancelled_model_call = True
            return
        model = getattr(getattr(event, "agent", None), "model", None)
        # A real call from here on. Set before the `_spoke` return so a relaxed
        # call is counted like any other.
        self._model_call_in_flight = True
        # Which call this is, counting from 1: completed calls plus this one.
        # A retry pass re-enters here with `_model_calls` unchanged, so it re-computes the same
        # index and re-applies the same pin.
        call_index = self._model_calls + 1
        if self._spoke:
            tool_choice.relax(model)
            return
        # Not spoken yet.
        # Routing: force the routed tool on the FIRST model call, then release the pin on the
        # next so the loop is free to reach `send_reply` (still `required`, never `auto`: before
        # she has spoken, `auto` sends prose, R-5's silent shape).
        if self._forced_first_tool is not None:
            if call_index == 1:
                tool_choice.force(model, self._forced_first_tool)
            elif call_index == 2:
                tool_choice.require(model)

    def _after_model(self, event: AfterModelCallEvent) -> None:
        """Count the model call that just COMPLETED.
        `exception is None` is the whole discriminator, and it is exact: the retry strategy
        (`strands/event_loop/_retry.py`) sets `event.retry` only after
        `is_retryable(event.exception)`, so a pass that raised produced no answer, and the next
        `BeforeModelCallEvent` is a re-attempt of the same call."""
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
            # ADMITTED.
            # Held against the ceiling from here until `_after_tool` releases it, so the rest of
            # a parallel batch is measured against this call too.
            self.reserve(name, ref=str(tool_use.get("toolUseId") or ""))
        except Exception:
            log.exception("ReplyGuard._before_tool raised; allowing the call")

    def _after_tool(self, event) -> None:
        """
        Two early returns, and two kinds of per-call state with opposite correct placements:
        - "this call FINISHED": the in-flight reservation. True on every path, including the
        ones that raised or were vetoed, so it belongs ABOVE both returns. - "this call
        SUCCEEDED": `record` and the terminal latch.
    """
        try:
            # The reservation comes back first, on every path, because it is not budget: it is
            # "this call is still running".
            # Releasing it after the early return below would leak: a tool call that RAISED
            # would hold its reservation for the rest of the tag, `spent` would stay one too
            # high, and R-7 would refuse a later call the model was entitled to.
            tool_use = getattr(event, "tool_use", None) or {}
            name = tool_use.get("name", "")
            # Keyed on the SDK's `toolUseId`, so this drops THIS call's reservation and not
            # whichever one happens to be outstanding.
            # A vetoed call reaches this hook too and never reserved: a name-keyed release would
            # let it decrement a SIBLING's reservation in the same parallel batch, reopening the
            # ceiling by one (the trace `call_ledger` exists to prevent).
            self.release(name, ref=str(tool_use.get("toolUseId") or ""))
            if getattr(event, "exception", None) is not None:
                return                       # a failed call does not consume budget
            # A cancelled call did not run, so it consumes no budget and cannot have ended the
            # turn.
            # Strands fires this hook for a call `_before_tool` vetoed too (`cancel_tool`
            # produces an error `ToolResult` and `exception=None`,
            # `strands.tools.executors._executor`), so `cancel_message` is the only field that
            # separates the two.
            if getattr(event, "cancel_message", None) is not None:
                return
            self.record(name)
            # R-97's two counters, below both early returns: they mean "this lookup RAN", true
            # on one path only.
            # A call that raised, or that this guard cancelled, went looking nowhere.
            if self._lookups is not None and name in self._lookups:
                self._lookups_made += 1
                if _unwrap_tool_status(getattr(event, "result", None)) == "ok":
                    self._lookups_found += 1
            if name in self._terminal and self._landed(getattr(event, "result", None)):
                self._heads_up_owed = name == "send_reply" and _flag(
                    tool_use.get("input") or {}, "heads_up")
            if name in self._terminal:
                # She has spoken: `_before_model` relaxes `tool_choice` from here on, and ends
                # the turn once every terminal verb's budget is spent.
                # Two flags because they answer two questions, "may she stop?" and "must she?";
                # at a `send_reply` budget of 1 they flip together, and collapsing them would
                # cap her at one message.
                self._spoke = True
                self._turn_is_over = (
                    (name != "reaction_send"
                     and self.counts.get(name, 0) >= self._budgets.get(name, 0))
                    or self._reply_closes_turn(
                        name, (tool_use.get("input") or {}),
                        getattr(event, "result", None),
                    )
                )
        except Exception:
            log.exception("ReplyGuard._after_tool raised; ignoring")
