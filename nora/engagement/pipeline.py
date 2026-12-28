"""Run admission through delivery under one trace per tag. Admission acquires the
room slot. Only an admitted direct turn may release and dispatch it in cleanup,
or a rejected tag could release another turn's slot. Durable workers own their
claims separately. Count handler faults even on cancellation so interrupted
turns cannot disappear from failure metrics."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from contextlib import ExitStack
from datetime import datetime
from typing import Any

from nora.access import IdentityAccess
from nora.agent import step_watch
from nora.agent.clock import local_now
from nora.agent.intent_router import route_intent
from nora.agent.outbound import OutboundComposer
from nora.agent.prefill import engagement_floor, shown_room
from nora.agent.registry import ToolRegistry
from nora.agent.reply_access import Pause, ReplyAccess
from nora.agent.room import Room, trigger_message_ids
from nora.agent.surface import turn_reach
from nora.agent.toolkit.results import send_message_text
from nora.domain import audience as audience_names
from nora.domain.blocks import ContextBlock
from nora.domain.decision_log import DecisionLogRecorder
from nora.domain.external_files import render_file_links
from nora.domain.framing import TAG_HEADER
from nora.domain.lineage import PORTAL
from nora.domain.models import NormalizedMessage, TagContext
from nora.domain.ports import (
    EngagementRequest,
    LinkPreviewSource,
    RecordStore,
    RosterSource,
)
from nora.domain.room_hold import HoldLost
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, VALID_OUTCOMES, TagTrace
from nora.domain.tool_call_log import ToolCallLogStore
from nora.memory import record_pass_failure, record_pass_silence, seed_pass_shown, settle_pass
from nora.obs.logging import bind_tag_id, clear_tag_id
from nora.obs.tracing import (
    TRACE_KIND,
    TraceCarrier,
    annotate,
    attached,
    capture_context,
    failed,
    span,
)
from nora.persons import Persons, sanitize_unmapped
from nora.policy import Policy
from nora.tag import Debounce

from .graph_context import EngagementGraph
from .mentions import MentionRenderer
from .portal_records import PortalRoomRecords, note_prompt
from .run_again import RunAgain
from .slots import ConversationSlots, Key
from .stages import admission, command, deliver, indicate, invoke
from .stages.admission import Admission
from .stages.indicate import Indicator
from .stages.invoke import AgentRunner

log = logging.getLogger("nora.engagement.pipeline")

# A budget cutoff can leave a direct request unanswered. Use a generic acknowledgement
# only when no usable reply can be recovered.
_EXHAUSTED_FALLBACK = "唔好意思，我一時搞唔掂，遲啲再問我啦 😅"  # noqa: RUF001 — Cantonese fullwidth punctuation is intended

# A mark that a platform cannot show would be kept as an act of hers that failed.
_WITHOUT_REACTIONS = frozenset({PORTAL, "telegram"})

# Retained traces cover a subset of turns but must use the same outcome labels.
_ENGAGEMENT_METRIC_OUTCOMES: frozenset[str] = (
    VALID_OUTCOMES - {TOOL_DELIVERY_OUTCOME}
) | {"message_send", "unattributed"}


def _turn_failure_reason(
    *, delivered: bool, real_outcome: str, stop_reason: str | None,
) -> str | None:
    if delivered:
        return None
    if real_outcome == "vetoed":
        return "veto"
    if stop_reason in deliver.BUDGET_STOP_REASONS:
        return stop_reason
    return "no_send_call"


async def _settle_turn_pass(
    *, failure_reason: str | None, handle: deliver.DeliveryHandle | None,
    act_scope: ExitStack, tag_id: str, put_off: bool,
) -> None:
    ended_as = None
    try:
        if put_off:  # the run that takes its place has the outcome
            ended_as = "cancelled" if failure_reason == "cancelled" else "access_unread"
        elif failure_reason is not None:
            await record_pass_failure(reason=failure_reason)
        elif handle is not None and not handle.deliverer.called:
            await record_pass_silence()
    except (Exception, asyncio.CancelledError):
        log.exception("engagement outcome write failed (tag=%s)", tag_id)
    finally:
        try:
            await settle_pass(ended_as)
        finally:
            act_scope.close()


def _outcome_label(trace: TagTrace | None) -> str:
    """Derive one outcome for both span and counter."""
    label = trace.outcome if trace is not None else "unattributed"
    if label == TOOL_DELIVERY_OUTCOME:
        return "message_send"
    if label not in _ENGAGEMENT_METRIC_OUTCOMES:
        raise ValueError(
            f"nora_engagement_outcomes_total outcome must be one of "
            f"{sorted(_ENGAGEMENT_METRIC_OUTCOMES)}, got {label!r}"
        )
    return label


def _room_attributes(message: NormalizedMessage) -> dict[str, str]:
    """A direct room's address names its person: a `dm` turn's spans carry no room."""
    if message.conversation_type == "dm":
        return {}
    return {"nora.conversation_id": message.conversation_id}


def _turn_ids(message: NormalizedMessage, ctx: TagContext) -> tuple[str | None, ...]:
    """The room, sender and person a turn's start names in its log line; none for a `dm`."""
    if message.conversation_type == "dm":
        return ("-", "-", "-")
    return (message.conversation_id, message.sender_id,
            ctx.tagger.person_id if ctx.tagger else None)


class EngagementPipeline:
    def __init__(
        self,
        *,
        access: Any,
        adapters: Mapping[str, Any],
        record_store: RecordStore,
        persons: Persons,
        doctrine_store: Any,
        context_assembler: Any,
        graph: EngagementGraph | None = None,
        runner: AgentRunner,
        tool_registry: ToolRegistry,
        policy: Policy,
        debounce: Debounce,
        canary: str,
        display_name: str,
        ai_peer: str,
        context_window: int,
        timeout_seconds: float,
        limits: dict[str, Any],
        defer_tools: bool = False,
        metrics: Any,
        spawn: Callable[[Coroutine[Any, Any, None]], Any],
        slots: ConversationSlots,
        llm_state: Any = None,
        reactions: bool = True,
        rosters: Mapping[str, RosterSource] | None = None,
        preview_source: LinkPreviewSource | None = None,
        tool_call_log_store: ToolCallLogStore | None = None,
        reasoning_strip_store: Any = None,
        tag_trace_store: Any = None,
        decisions: DecisionLogRecorder | None = None,
        clock: Callable[[], datetime] | None = None,
        room_commands: Any = None,
        portal_lines: Any = None,
        pause: Pause = asyncio.sleep,
    ) -> None:
        # Replies must leave on the originating platform.
        self._adapters = adapters
        self._pause = pause
        self._record_store, self._persons = record_store, persons
        self._portal_lines = portal_lines
        self._access = access or IdentityAccess.for_files(persons, policy)
        self._doctrine_store, self._context = doctrine_store, context_assembler
        self._runner, self._tool_registry = runner, tool_registry
        # Admission to the room does not imply access to every MCP server.
        self._policy = policy
        self._debounce, self._canary = debounce, canary
        self._display_name = display_name
        # Nora's own id (`[agent].name`).
        self._ai_peer = ai_peer
        self._context_window = context_window
        self._clock = clock
        self._graph = graph or EngagementGraph(self._access)
        self._timeout_seconds, self._limits = timeout_seconds, limits
        self._defer_tools = defer_tools
        self._metrics = metrics
        self._spawn = spawn
        self._reactions = reactions
        self._llm_state = llm_state
        # Record tag outcomes for other deciders. Direct address needs no prior
        # decision lookup.
        self._decisions = decisions
        # Resolve membership on the originating platform. Offline or missing
        # directories mean unavailable membership, never an empty room.
        self._rosters: Mapping[str, RosterSource] = rosters or {}
        # Optional outbound preview fetcher; absent when previews are disabled or offline.
        self._preview_source = preview_source
        # Tool logging stays inert without a recall store.
        self._tool_call_log_store = tool_call_log_store
        # Without persistence, ReasoningStripWatch still counts its Prometheus metrics.
        self._reasoning_strip_store = reasoning_strip_store
        # Production retention is unconditional; absent offline stores skip writes in finally.
        self._tag_trace_store = tag_trace_store
        # Fire and tag turns share the room slot. Release and drain on every exit.
        self._slots = slots
        # Opaque area collaborator; absent where room management is not wired.
        self._room_commands = room_commands

    async def called_pass_prompt(
        self, ctx: TagContext, *, floor: Sequence[ContextBlock],
        display_name: str, now: datetime, header: str,
        row_id: int | None = None, room: Room | None = None,
    ) -> tuple[list[dict[str, Any]], str, frozenset[str]]:
        """Render the called pass from assembled context identically for live and
        replay callers."""
        msg = ctx.message
        if msg.platform == PORTAL:
            note_prompt(ctx)
        convo = self._policy.conversation(msg.platform, msg.conversation_id)
        return await self._graph.prompt(
            "called", ctx, floor=floor, unit=convo.unit if convo else None,
            display_name=display_name, now=now, header=header,
            row_id=row_id, room=room,
        )

    def _adapter_for(self, platform: str) -> Any:
        """Fail on missing wiring to prevent delivery through another platform."""
        try:
            return self._adapters[platform]
        except KeyError:
            raise KeyError(
                f"no platform adapter is wired for {platform!r} — "
                f"wired: {sorted(self._adapters)}"
            ) from None

    def _tool_store(self, msg: NormalizedMessage) -> Any:
        """The store a turn's tools read: a portal room's by owner, any other as recorded."""
        if msg.platform != PORTAL:
            return self._record_store
        return PortalRoomRecords(
            self._record_store, self._portal_lines, self._access, msg.conversation_id)

    async def run(self, request: EngagementRequest) -> None:
        """Admit, queue or drop the tag using the adapter's memoized identity."""
        message = request.message
        identity = await self._adapter_for(message.platform).resolve_identity()
        key = (message.platform, message.conversation_id)
        # Keep all work for this tag under one trace root.
        with span(
            "engagement",
            **{TRACE_KIND: "generation", "nora.loop": "engagement",
               "nora.pass_kind": "tag",
               "nora.tag_id": request.tag_id, "nora.platform": message.platform,
               **_room_attributes(message)},
        ):
            with span("engagement.admission"):
                verdict = admission.run(
                    message=message, identity=identity, debounce=self._debounce,
                    slots=self._slots, metrics=self._metrics, slot_key=key,
                )
            annotate(**{"nora.admission": verdict.name})
            if verdict is Admission.REJECTED or verdict is Admission.QUEUE_FULL:
                return
            # At admission, so a queued tag shows it was seen; never on a dropped tag.
            indicator = self._begin_indicator(request)
            if verdict is Admission.QUEUED:
                # Do not yield between admission and enqueue or another tag can consume
                # the checked capacity and break FIFO order. Capture the trace now: the
                # factory runs from the previous turn's finally, in another tag's context.
                carrier = capture_context()
                self._slots.enqueue(
                    key, lambda: self._run_queued(request, indicator, carrier, slot_key=key),
                )
                return
            # Reuse the resolved identity so room tools exclude the same account that
            # admission recognized.
            await self._run_admitted(request, identity, indicator, slot_key=key)

    async def run_durable(
        self, request: EngagementRequest, *, bound_adapter: Any = None,
        persisted_admission: dict[str, Any] | None = None,
        admission_sink: Callable[[str], Awaitable[None]] | None = None,
        event_id: str = "", slot_key: Key | None = None,
        again: bool = False, note: Callable[[bool], Awaitable[bool]] | None = None,
    ) -> str:
        """The durable claim owns the slot. Admission is kept before any effect, so that a retry
        cannot debounce itself, and `note` before the first that may last: False prevents it.
        The turn is in the trace of the message that asked for it, under the queue's attempt."""
        message = request.message
        adapter = bound_adapter or self._adapter_for(message.platform)
        identity = await adapter.resolve_identity()
        with span(
            "engagement",
            **{TRACE_KIND: "generation", "nora.loop": "engagement",
               "nora.pass_kind": "tag",
               "nora.tag_id": request.tag_id, "nora.platform": message.platform,
               **_room_attributes(message), "nora.bridge.event_id": event_id},
        ):
            if persisted_admission is None:
                with span("engagement.admission"):
                    verdict = admission.run(
                        message=message, identity=identity,
                        debounce=self._debounce, slots=self._slots,
                        metrics=self._metrics, slot_key=slot_key, note=False,
                    )
                annotate(**{"nora.admission": verdict.name})
                if admission_sink is not None:
                    await admission_sink(verdict.name)
                if verdict is not Admission.REJECTED:
                    # Only now, because a try that stored no verdict is tried again at once and
                    # is no repeat. The slot keeps another tag of the room out until here.
                    self._debounce.note((message.platform, message.conversation_id))
            else:
                verdict = Admission[persisted_admission["verdict"]]
                annotate(**{"nora.admission": f"{verdict.name} (persisted)"})
            if verdict is Admission.REJECTED:
                return "rejected"
            if verdict is Admission.QUEUE_FULL:
                return "queue_full"
            indicator = self._begin_indicator(request, adapter=adapter, again=again)
            # Under the DB slot the caller already holds the room: QUEUED and
            # RUN_NOW both run now — a bridge work row left "queued" has no
            # dispatcher to free it.
            disposition: dict[str, str] = {}
            await self._run_admitted(request, identity, indicator, adapter=adapter, note=note,
                                     disposition=disposition, slot_key=slot_key)
            await indicate.quiet(indicator)
            return disposition.get("value", "handler_error")

    async def take_mark_back(self, request: EngagementRequest, adapter: Any) -> None:
        """Take back the progress mark of a turn that waited and may not run again."""
        await indicate.take_back(self._begin_indicator(request, adapter=adapter, again=True))

    async def end_mark(self, request: EngagementRequest, adapter: Any, **what: bool) -> None:
        """Close the mark of a turn that ends without an answer, by the queue that ends it."""
        acts = getattr(self._record_store, "delivery_acts", None)
        await indicate.end(adapter, request, self._metrics, acts, **what)

    def _begin_indicator(self, request: EngagementRequest, adapter: Any = None,
                         again: bool = False) -> Indicator | None:
        """Start progress feedback only when reactions are enabled, on a platform that has them."""
        if not self._reactions or request.message.platform in _WITHOUT_REACTIONS:
            return None
        return indicate.begin(
            adapter=adapter or self._adapter_for(request.message.platform),
            message=request.message, tag_id=request.tag_id,
            metrics=self._metrics, spawn=self._spawn,
            delivery_acts=getattr(self._record_store, "delivery_acts", None), again=again,
        )

    async def _run_queued(
        self, request: EngagementRequest, indicator: Indicator | None,
        carrier: TraceCarrier | None = None, *, slot_key: Key | None = None,
    ) -> None:
        """Assemble context after dequeue so prior replies are visible."""
        with attached(carrier):
            identity = await self._adapter_for(
                request.message.platform).resolve_identity()
            await self._run_admitted(request, identity, indicator, slot_key=slot_key)

    async def _run_admitted(
        self, request: EngagementRequest, identity: Any, indicator: Indicator | None,
        adapter: Any = None, disposition: dict[str, str] | None = None,
        *, slot_key: Key | None = None, note: Callable[[bool], Awaitable[bool]] | None = None,
    ) -> None:
        """A durable turn runs under its worker's hold; a direct one takes, runs and releases."""
        if disposition is not None:
            await self._run_occasion(request, identity, indicator, adapter, disposition, note)
            return
        msg = request.message
        key = slot_key if slot_key is not None else (msg.platform, msg.conversation_id)
        hold = await self._slots.take(key, within=self._timeout_seconds)
        if hold is None:
            log.warning("tag dropped: the room stayed held elsewhere (tag=%s)", request.tag_id)
            self._metrics.inc("nora_tags_dropped_total", reason="room_held")
            indicate.resolve(indicator=indicator, delivered=False, spawn=self._spawn)
            return
        try:
            await hold.run(self._run_occasion(request, identity, indicator, adapter, None))
        except HoldLost:
            log.warning("tag stopped: the room's hold was lost (tag=%s)", request.tag_id)
        finally:
            # Save the trace before this: the next tag's context build reads this turn's state.
            await self._slots.release_and_dispatch(key)

    async def _run_occasion(
        self, request: EngagementRequest, identity: Any, indicator: Indicator | None,
        adapter: Any, disposition: dict[str, str] | None,
        note: Callable[[bool], Awaitable[bool]] | None = None,
    ) -> None:
        """Give each admitted turn its own span, including turns drained from the queue."""
        with span(
            "engagement.turn",
            **{"nora.tag_id": request.tag_id,
               "nora.platform": request.message.platform,
               "nora.occasion": request.occasion, **_room_attributes(request.message)},
        ):
            if request.occasion == "room_command":
                if note is not None and not await note(False):  # it acts at once, by no tool
                    return
                await self._run_room_command(request, identity, indicator,
                                             adapter=adapter, disposition=disposition)
            else:
                again = RunAgain(
                    ReplyAccess.of_sender(self._access, request.message, self._metrics,
                                          pause=self._pause),
                    durable=disposition is not None,
                    keeps_lines=request.message.platform == PORTAL, note=note)
                await self._run_turn(request, identity, indicator, adapter=adapter,
                                     disposition=disposition, again=again,
                                     steps=(again.calls, *step_watch.begin(adapter, self._spawn)))
                if disposition is not None:
                    disposition["value"] = await again.settle(
                        disposition.get("value", "handler_error"))
                if again.permit.refused and not again.waits:
                    await indicate.take_back(indicator)

    async def _run_room_command(
        self, request: EngagementRequest, identity: Any, indicator: Indicator | None,
        adapter: Any = None, disposition: dict[str, str] | None = None,
    ) -> None:
        """The `!!!member` occasion — its body is `stages/command.py`."""
        await command.run(
            request=request, identity=identity, indicator=indicator,
            adapter=adapter, disposition=disposition,
            commands=self._room_commands, policy=self._policy,
            record_store=self._record_store, adapter_for=self._adapter_for,
            doctrine_store=self._doctrine_store, canary=self._canary,
            tool_registry=self._tool_registry, metrics=self._metrics,
            access=self._access, rosters=self._rosters,
            preview_source=self._preview_source, spawn=self._spawn,
            reasoning_strip_store=self._reasoning_strip_store,
            tool_call_log_store=self._tool_call_log_store)

    async def _run_turn(
        self, request: EngagementRequest, identity: Any, indicator: Indicator | None,
        adapter: Any = None, disposition: dict[str, str] | None = None, *,
        again: RunAgain, steps: tuple[Any, ...] = (),
    ) -> None:
        msg = request.message
        started = time.perf_counter()
        llm_elapsed = 0.0
        delivered = False
        # The finally block reads these even if setup fails before the model.
        # `completed` distinguishes a normal end from an unhandled fault.
        stop_reason: str | None = None
        completed = False
        failure_reason: str | None = None
        # Bind before assembly so cleanup can count deliveries even on an early exception.
        handle: deliver.DeliveryHandle | None = None
        # Save a trace when invocation returns one, even on refusal or failure.
        trace: TagTrace | None = None
        ctx: TagContext | None = None
        bind_tag_id(request.tag_id)
        # `run` places the indicator at admission, including while a tag waits in the queue.
        act_scope = ExitStack()
        try:
            ctx = await self._context.assemble(request=request)
            # Resolve mention placeholders before rendering or the model sees only
            # replacement characters.
            ctx = await MentionRenderer(
                display_name=self._display_name, access=self._access,
                self_ids=frozenset(getattr(identity, "aliases", ())),
                metrics=self._metrics,
                content_checks=self._tool_registry.content_checks).rehydrate(ctx)
            doctrine = self._doctrine_store.get(applies_to="tag")
            acts = getattr(self._record_store, "delivery_acts", None)
            if acts is not None:
                act_scope.enter_context(acts.pass_scope(
                    ctx, "called", getattr(self._runner, "model_id", ""), doctrine.sha256,
                ))
            log.info(
                "tag start (tag_id=%s conversation_id=%s sender_id=%s person_id=%s "
                "doctrine_sha256=%s doctrine_versions=%s)",
                request.tag_id, *_turn_ids(msg, ctx), doctrine.sha256, doctrine.versions(),
            )

            # The guard and tool surface use the same allowlist to keep MCP names private.
            convo = self._policy.conversation(msg.platform, msg.conversation_id)
            allowed_mcp, grant, occasion = turn_reach(msg, convo)
            # Default to withholding location data unless this conversation is trusted.
            location_trusted = convo.location if convo is not None else False
            handle = deliver.build(
                store=self._record_store, adapter=adapter or self._adapter_for(msg.platform),
                target=msg.target(), send_permitted=again.allowed,
                doctrine=doctrine, canary=self._canary, tag_id=request.tag_id,
                # Use this platform's resolved primary ID to identify Nora on outbound records.
                nora_sender_id=identity.primary,
                conversation_id=msg.conversation_id,
                budgets=self._tool_registry.budgets(allowed_mcp=allowed_mcp),
                terminal=self._tool_registry.terminal_tools(), metrics=self._metrics,
                param_names=self._tool_registry.param_names_in(msg.platform),
                audience=audience_names.TAG, here=shown_room(ctx),
                cacheable_tools=self._tool_registry.cacheable_tools(),
                tool_call_log_store=self._tool_call_log_store,
                reasoning_strip_store=self._reasoning_strip_store,
                # Share the room's roster source so outbound mentions and lookups agree.
                composer=OutboundComposer(
                    platform=msg.platform, conversation_id=msg.conversation_id,
                    metrics=self._metrics, access=self._access,
                    roster_source=self._rosters.get(msg.platform),
                    preview_source=self._preview_source,
                    content_checks=self._tool_registry.content_checks,
                ),
                # Abstain outside narrow matches rather than steering an unrelated request.
                forced_first_tool=route_intent(msg.body),
                # Settle progress on delivery because the final model call may finish much later.
                on_delivered=indicate.DeliverySettler(
                    indicator=indicator, spawn=self._spawn,
                ),
                content_checks=self._tool_registry.content_checks,
            )
            again.handle = handle
            # Share a lazy roster across tools so unused membership reads cost no platform call.
            room = Room(
                platform=msg.platform, conversation_id=msg.conversation_id,
                roster_source=self._rosters.get(msg.platform), access=self._access,
                tagger=ctx.tagger, self_ids=frozenset(getattr(identity, "aliases", ())),
                trigger_message_ids=trigger_message_ids(
                    ctx.transcript, sender_id=msg.sender_id, timestamp=msg.timestamp,
                ),
            )
            registry = self._tool_registry if grant is None else self._tool_registry.for_talk()
            surface = registry.surface(
                # `[llm] defer_tools`.
                defer=self._defer_tools,
                occasion=occasion, grant=grant,
                store=self._tool_store(msg), conversation_id=msg.conversation_id,
                conversation_type=msg.conversation_type,
                persons=self._access.persons_view(),
                deliverer=handle.deliverer,
                room=room, question=render_file_links(msg.body), message=msg,
                context_window=self._context_window, metrics=self._metrics,
                transcript=ctx.transcript, engagement=True,
                allowed_mcp=allowed_mcp, location_trusted=location_trusted,
                # Share the link carrier so delivery can restore links earned by this
                # turn's tools.
                links=handle.links)
            tagger_name = (ctx.tagger.name if ctx.tagger is not None
                           else msg.sender_name or sanitize_unmapped(msg.sender_id))
            now = (self._clock or local_now)().astimezone()
            floor = engagement_floor(
                ctx, display_name=self._display_name, tagger_name=tagger_name, now=now,
                context_window=self._context_window, catalogue=surface.prompt_catalogue,
            )
            pre_fill, tag_message, shown = await self.called_pass_prompt(
                ctx, floor=floor, display_name=self._display_name, now=now,
                header=TAG_HEADER, row_id=request.message_row_id, room=room,
            )
            seed_pass_shown(shown)

            # Invocation cannot know final delivery. Replace its provisional outcome
            # after delivery checks.
            with span(
                "engagement.invoke",
                **{"nora.tag_id": request.tag_id,
                   "nora.doctrine_sha256": doctrine.sha256},
            ):
                ok, llm_elapsed, stop_reason, final_text, trace = await invoke.run(
                    runner=self._runner, doctrine=doctrine, tools=surface.tools, pre_fill=pre_fill,
                    guard=handle.guard, tool_call_log=handle.tool_call_log,
                    reasoning_watch=handle.reasoning_watch,
                    tool_hooks=(*surface.hooks, *steps),
                    tag_message=tag_message, limits=surface.limits(self._limits), ctx=ctx,
                    timeout_seconds=self._timeout_seconds, metrics=self._metrics,
                    # This pipeline IS the tag path; the NAME stays explicit at
                    # the call site, and as `nora.domain.audience.TAG` rather
                    # than a literal, because `reasoning_strip_log.path` reads it.
                    audience=audience_names.TAG,
                    answer_owed=request.occasion == "tag",
                )
                # Attribute the stop reason to invocation because the turn can still recover.
                annotate(**{"nora.invoke_ok": ok, "nora.stop_reason": stop_reason or ""})
            said = await deliver.send_unsent_words(handle)
            if not ok and not (said and not deliver.nothing_answered(handle)):
                # A failed invocation may already have delivered replies. Preserve
                # partial delivery and avoid duplicate sends. No canned fallback: it would
                # forge a partial reply. A max_tokens salvage delivers her own words.
                salvable = (
                    stop_reason == "max_tokens"
                    and deliver.nothing_answered(handle)
                    and final_text.strip()
                )
                if salvable:
                    if await handle.deliverer.deliver(final_text, source="salvaged"):
                        self._metrics.inc("nora_salvaged_replies_total", platform=msg.platform)
                        log.warning(
                            "salvaged a partial reply cut off at max_tokens "
                            "(tag=%s, %d chars)", request.tag_id, len(final_text),
                        )
                        # Let the common outcome check observe recovery through the
                        # deliverer's actual state.
                    else:
                        # A delivery veto must leave the room silent.
                        failure_reason = "veto"
                        if disposition is not None:
                            disposition["value"] = "vetoed"
                        return
                else:
                    failure_reason = stop_reason or (
                        trace.outcome if trace is not None and trace.outcome else "llm_error"
                    )
                    if disposition is not None:
                        disposition["value"] = "llm_error"
                    return

            # Recover an outstanding answer before counting the outcome. A budget
            # cutoff can interrupt work after a heads-up, while a deliberate silent end
            # must remain silent.
            cut_off_before_reply = (
                stop_reason in deliver.BUDGET_STOP_REASONS
                and deliver.nothing_answered(handle)
            )
            # Track the delivery path separately because successful delivery alone
            # cannot identify recovered text.
            recovered_delivered = False
            if cut_off_before_reply:
                # Prefer usable model prose to the generic cutoff acknowledgement. A draft is
                # her own sentence; source="fallback" stays out of sent_texts: nobody wrote it.
                drafted = final_text.strip()
                if drafted and await handle.deliverer.deliver(
                    drafted, source="drafted"
                ):
                    self._metrics.inc(
                        "nora_budget_drafts_delivered_total", reason=stop_reason,
                    )
                    log.warning(
                        "delivered a draft from an exhausted loop "
                        "(tag=%s, reason=%s, %d chars)",
                        request.tag_id, stop_reason, len(drafted),
                    )
                else:
                    failure_reason = stop_reason or "cut_off"
                    if (not handle.deliverer.delivered and deliver.nothing_answered(handle)
                            and await handle.deliverer.deliver(
                                _EXHAUSTED_FALLBACK, source="fallback")):
                        self._metrics.inc(
                            "nora_loop_exhausted_fallbacks_total", reason=stop_reason,
                        )

            # Some providers accept required tool choice but return only prose. Recover
            # a completed answer only when still owed and eligible for delivery.
            elif (
                stop_reason == "end_turn"
                # A cancelled call carries the guard's veto text. Never deliver it as
                # authored prose.
                and not handle.guard.cancelled_model_call
                and deliver.nothing_answered(handle)
                and final_text.strip()
                and await send_message_text(handle.deliverer, final_text, source="recovered")
            ):
                recovered_delivered = True
                self._metrics.inc("nora_recovered_replies_total", platform=msg.platform)
                log.warning(
                    "recovered a reply the model wrote WITHOUT calling message_send "
                    "(tag=%s, %d chars, after_heads_up=%s) — without a heads-up "
                    "the route is not honouring tool_choice=required",
                    request.tag_id, len(final_text),
                    bool(getattr(handle.guard, "reply_still_owed", False)),
                )

            # Preserve the stop reason to distinguish exhausted budgets from
            # intentional silence.
            delivered = deliver.check_outcome(
                deliverer=handle.deliverer, tag_id=request.tag_id, platform=msg.platform,
                stop_reason=stop_reason, llm_state=self._llm_state, metrics=self._metrics,
                # Literal at the call site, like `invoke.run`'s above: this
                # pipeline IS the tag path (the A8 filter reads this label).
                audience="tag",
            )
            # Keep recovered prose distinct from ordinary tool delivery.
            real_outcome = (
                ("recovered" if recovered_delivered else TOOL_DELIVERY_OUTCOME)
                if delivered
                else ("vetoed" if handle.deliverer.called else "silent")
            )
            trace = dataclasses.replace(trace, outcome=real_outcome)
            # Record even silent decisions once the outcome is final and before
            # returning. Awaited, never spawned: a spawned write would not be ordered
            # before the next turn's read.
            if self._decisions is not None:
                await self._decisions.record(
                    writer="tag", platform=msg.platform,
                    conversation_id=msg.conversation_id,
                    # Keep deliberate silence distinct from both delivery and failure.
                    verdict=(
                        "replied" if delivered
                        else "silent" if real_outcome == "silent"
                        else "failed"
                    ),
                    reason=_outcome_label(trace),
                )
            if disposition is not None:
                disposition["value"] = _outcome_label(trace)
            if not delivered:
                failure_reason = failure_reason or _turn_failure_reason(
                    delivered=False, real_outcome=real_outcome, stop_reason=stop_reason,
                )
                return                       # `finally` still resolves the indicator

            completed = True
        except BaseException as exc:
            again.cut_off = cancelled = isinstance(exc, asyncio.CancelledError)
            failure_reason = "cancelled" if cancelled else "handler_error"
            if disposition is not None:
                disposition["value"] = "handler_error"
            log.exception("tag pipeline failed (tag=%s); staying silent", request.tag_id)
            self._metrics.inc(
                "nora_silent_failures_total", reason="handler_error",
                platform=msg.platform, audience="tag",
            )
            if self._decisions is not None:
                await self._decisions.record(
                    writer="tag", platform=msg.platform, conversation_id=msg.conversation_id,
                    verdict="failed", reason="handler_error",
                )
            trace = None
        finally:
            again.end(disposition, llm_elapsed / self._timeout_seconds)
            await _settle_turn_pass(
                failure_reason=failure_reason, handle=handle, put_off=again.put_off,
                act_scope=act_scope, tag_id=request.tag_id,
            )
            if not again.permit.refused and (delivered or disposition is None):
                indicate.resolve(indicator=indicator, delivered=delivered, spawn=self._spawn)
            total = time.perf_counter() - started
            if trace is not None and self._tag_trace_store is not None:
                source = msg.platform + ":" + msg.conversation_id
                trace = dataclasses.replace(
                    trace, platform=msg.platform, unit=convo.unit if convo else None,
                    bound_rooms=(source,),
                    sent_message_ids=handle.deliverer.sent_message_ids if handle else (),
                )
                self._metrics.inc(
                    "nora_tagtrace_writes_total", outcome=_outcome_label(trace))
                # Bounded so a slow or down store cannot strand the queue.
                try:
                    await asyncio.wait_for(
                        self._tag_trace_store.save(trace), timeout=10,
                    )
                except Exception:
                    log.exception(
                        "tag trace save failed (tag=%s)", request.tag_id,
                    )
            self._metrics.observe("nora_tag_latency_seconds", total)
            self._metrics.observe("nora_overhead_seconds", max(0.0, total - llm_elapsed))
            # One observation per ADMITTED tag, silent turns included as 0 —
            # see `nora.obs.metric_specs`. The `reply_send` budget caps it, so
            # while that budget is 1 the series is flat by construction.
            messages = handle.deliverer.delivered_count if handle is not None else 0
            self._metrics.observe("nora_messages_per_tag", float(messages))
            # Record disposition on the span because aggregate counters cannot identify
            # an individual turn.
            outcome_label = _outcome_label(trace)
            self._metrics.inc(
                "nora_engagement_outcomes_total", outcome=outcome_label, audience="tag",
            )
            annotate(**{
                "nora.outcome": outcome_label,
                "nora.delivered": delivered,
                "nora.stop_reason": stop_reason or "",
                "nora.messages": messages,
                "nora.latency_seconds": total,
                "nora.llm_seconds": llm_elapsed,
            })
            if failure_reason not in (None, "no_send_call") and not again.put_off:
                failed(failure_reason)
            # A partial send settles the indicator but still needs its own outcome
            # signal.
            if messages:
                reason = deliver.truncation_reason(
                    stop_reason=stop_reason, completed=completed,
                )
                if reason is not None:
                    log.warning(
                        "partial_reply: %d message(s) sent, then %s (tag=%s)",
                        messages, reason, request.tag_id,
                    )
                    self._metrics.inc(
                        "nora_partial_replies_total", reason=reason, platform=msg.platform,
                    )
            clear_tag_id()
