"""Build and deliver an unprompted turn from a typed occasion.

The occasion supplies the destination, authority and prompt header. The turn
assembles context, applies the room's guards and records its delivery outcome.
All composing and deterministic delivery paths share the delivery guard.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence, Set
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from nora.access import IdentityAccess
from nora.agent.before_sending import BeforeSending
from nora.agent.catalog.model import turn_occasion
from nora.agent.guards import ReplyGuard
from nora.agent.lineage import LineagePolicy
from nora.agent.prefill import engagement_floor, shown_room
from nora.agent.registry import ToolRegistry
from nora.agent.relay import failed_as
from nora.agent.reply_access import Pause, ReplyAccess, asked_by
from nora.agent.room import Room
from nora.agent.surface import ToolSurface
from nora.doctrine.loader import DoctrineStore
from nora.domain import audience as audience_names
from nora.domain.cognition_remind import INTENTS
from nora.domain.compute import ComputeJob, DocumentReadBack, job_sources
from nora.domain.decision_log import DecisionLogRecorder
from nora.domain.events import Event, EventFactory, as_message
from nora.domain.external_files import render_file_links
from nora.domain.framing import (
    ComputeBody,
    ComputeHeader,
    LostJobBody,
    LostJobHeader,
    ProactiveHeader,
    RelayHeader,
    RequestBody,
)
from nora.domain.lineage import Lineage
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.media import MediaBlob
from nora.domain.media_join import MediaJoin
from nora.domain.models import PersonRef, TagContext, TranscriptRow
from nora.domain.ports import (
    JobResult,
    JobStatus,
    LinkPreviewSource,
    OutboundAttachment,
    PlatformAdapter,
    RecordStore,
    RosterSource,
)
from nora.domain.quote_window import QuoteWindow
from nora.domain.reminders import Reminder
from nora.domain.self_presence import Presence
from nora.domain.shared_state import SharedView
from nora.domain.standing import DEFAULT_STANDING_STORE_TIMEOUT_SECONDS
from nora.domain.subagent import written_title
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, TagTrace
from nora.domain.tool_call_log import ToolCallLogStore
from nora.domain.turn_deadline import turn_deadline
from nora.domain.turn_record import TurnCapture, capture_turn
from nora.engagement.graph_context import EngagementGraph
from nora.engagement.self_presence import PresenceReader
from nora.engagement.stages import deliver, turn
from nora.engagement.stages.invoke import AgentRunner
from nora.memory import (
    note_looked_up,
    record_pass_failure,
    record_pass_silence,
    seed_pass_shown,
    settle_pass,
)
from nora.obs.determination import Determination, Verdict, log_determination, window_from
from nora.obs.logging import bind_tag_id, clear_tag_id
from nora.obs.metrics import Metrics
from nora.obs.tracing import TRACE_KIND, annotate, failed, span, trace_attributes
from nora.persons import Persons
from nora.policy import Policy

log = logging.getLogger("nora.app.fire")

# Keep heartbeat failures out of alerts whose denominator counts only tags.
AUDIENCE = audience_names.HEARTBEAT

# Terminal outcome strings; callers derive row terminal states from them.
SENT = "sent"
FAILED_POLICY = "failed_policy"
FAILED_TIMEOUT = "failed_timeout"
FAILED_ERROR = "failed_error"
SILENT = "silent"
WAITS = "waits"  # nobody could tell who may know a job's result: nothing left, and it may later

# Check pending and firing actions alongside recorded decisions before acting. Any of them
# unread withholds the act; the rest of the view only degrades the prompt.
_REQUIRED_ACTION_SOURCES = ("acts", "turns", "sends")

# Keep proactive decisions separate because a due intention can be declined.
PROACTIVE_AUDIENCE = audience_names.PROACTIVE


@dataclass
class _FireTurnState:
    """Mutable turn state read in `finally` even if setup fails before invocation."""

    handle: deliver.DeliveryHandle | None = None
    permit: ReplyAccess | None = None
    stop_reason: str | None = None
    completed: bool = False


@dataclass(frozen=True)
class _PreparedFireTurn:
    """Resolved doctrine, context, delivery handle, tool surface and prompt for one fire turn."""

    ctx: TagContext
    doctrine: Any
    handle: deliver.DeliveryHandle
    surface: ToolSurface
    pre_fill: list[dict[str, Any]]
    tag_message: str


def _missing_required_sources(shared: SharedView) -> set[str]:
    """Return required shared-state sources that were unread or missing."""
    unread = {name for name, state in shared.sources if state in ("unavailable", "partial")}
    present = {name for name, _ in shared.sources}
    missing = {name for name in _REQUIRED_ACTION_SOURCES if name not in present} | (
        unread & set(_REQUIRED_ACTION_SOURCES)
    )
    if shared.status == "unavailable" and not shared.sources:
        return set(_REQUIRED_ACTION_SOURCES)
    return missing


def proactive_occasion(rows: Sequence[Reminder], zone: ZoneInfo) -> Event:
    """Reconsider a due proactive intention in the current room before acting."""
    row = rows[0]
    # Only exact tell/ask intents count; any ask in the batch makes the batch an ask.
    intents = {
        r.payload.get("intent") for r in rows if isinstance(r.payload, Mapping)
    } & set(INTENTS)
    return Event(
        platform=row.platform, conversation_id=row.conversation_id,
        conversation_type=row.conversation_type, person_id=None,
        body=RequestBody(tuple(r.text for r in rows)).render(),
        header=lambda tagger, now: ProactiveHeader(tuple(rows), zone).render(),
        kind="proactive",
        intent="ask" if "ask" in intents else "tell" if intents else None,
    )


def compute_occasion(
    job: ComputeJob, result: JobResult, readback: DocumentReadBack | None = None,
    *, checkpoint: str = "", kept_files: tuple[str, ...] = (), kept: MediaBlob | None = None,
) -> Event:
    """Supply the task and result summary for composition. Only verified document
    readbacks grant links. Treat unread documents as missing. A clip result is attached,
    never sent as its provider link, which expires."""
    if readback is None:
        readback = DocumentReadBack(missing=tuple(result.document_ids))
    attachments: tuple[OutboundAttachment, ...] = ()
    if result.status is JobStatus.SUCCEEDED and result.media:
        media_type = result.media_type or "video/mp4"
        name = kept.sha256[:12] if kept is not None else str(job.id)[:12]
        ext = mimetypes.guess_extension(media_type) or ".bin"
        attachments = (OutboundAttachment(
            content=result.media, media_type=media_type, filename=f"nora-{name}{ext}",
        ),)
        result = replace(result, url=None)
    return Event(
        platform=job.platform, conversation_id=job.conversation_id,
        conversation_type=job.conversation_type, person_id=job.requester_person_id,
        body=ComputeBody(
            written_title(job.payload) or job.task, result, readback, checkpoint, kept_files,
        ).render(),
        header=lambda tagger, now: ComputeHeader(tagger).render(),
        kind="compute", commit_intentions=True,
        document_urls=tuple(d.url for d in readback.found if d.url),
        # Attach a result link only when its bytes are not attached instead.
        attached_urls=(
            (result.url,) if result.status is JobStatus.SUCCEEDED and result.url else ()
        ),
        attachments=attachments,
        media_blobs=(kept,) if attachments and kept is not None else (),
        sources=job_sources(job, result.sources),
    )


def relay_occasion(
    *, destination: Any, requester: PersonRef, text: str, from_platform: str,
    sources: tuple[Lineage, ...] = (),
) -> Event:
    """Carry a requested message to a different room under the destination's
    delivery guards. Never call `adapter.send` directly: that would bypass the
    leak scan, egress scan and record-first write."""
    return Event(
        platform=destination.platform, conversation_id=destination.primary_id,
        conversation_type="group", person_id=requester.person_id,
        body=text, speaker=requester.name,
        header=lambda tagger, now: RelayHeader(requester, from_platform).render(),
        kind="relay", commit_intentions=True, sources=sources,
    )


def lost_job_occasion(job: ComputeJob) -> Event:
    """Report lost delivery after restart without claiming that the unobservable job
    itself failed."""
    return Event(
        platform=job.platform, conversation_id=job.conversation_id,
        conversation_type=job.conversation_type, person_id=job.requester_person_id,
        body=LostJobBody(written_title(job.payload) or job.task).render(),
        header=lambda tagger, now: LostJobHeader(tagger).render(),
        kind="compute_lost", sources=job_sources(job, None),
    )


class FirePath:
    """Assemble and deliver one fire turn with an injected clock."""

    def __init__(
        self, *, persons: Persons, records: RecordStore, doctrine_store: DoctrineStore,
        metrics: Metrics, runner: AgentRunner, adapters: Mapping[str, PlatformAdapter],
        registry: ToolRegistry, canary: str, display_name: str, ai_peer: str,
        sending: BeforeSending,
        context_window: int, limits: dict[str, Any], timeout_seconds: float,
        clock: Callable[[], datetime], zone: ZoneInfo, defer_tools: bool = False,
        media_join: MediaJoin | None = None, quote_window: QuoteWindow | None = None,
        rosters: Mapping[str, RosterSource] | None = None, self_ids: Set[str] = frozenset(),
        preview_source: LinkPreviewSource | None = None, llm_state: Any = None,
        tool_call_log_store: ToolCallLogStore | None = None, reasoning_strip_store: Any = None,
        event_registry: Mapping[str, EventFactory] | None = None,
        standing_store_timeout_seconds: float = DEFAULT_STANDING_STORE_TIMEOUT_SECONDS,
        graph: EngagementGraph | None = None, policy: Policy | None = None,
        proactive_runner: AgentRunner | None = None, decisions: DecisionLogRecorder | None = None,
        presence: PresenceReader | None = None, lineage: LineagePolicy | None = None,
        tag_trace_store: Any = None,
        # Share unit state with tag turns so both paths see the same evidence.
        shared: Callable[..., Awaitable[SharedView]] | None = None,
        access: Any = None,  # `nora.access.IdentityAccess`; `None` → file `Persons` reads
        pause: Pause = asyncio.sleep,
    ) -> None:
        self._pause, self._sending = pause, sending
        self._tag_trace_store = tag_trace_store
        self._shared_reader = shared
        # Bound storage waits because the heartbeat holds the conversation slot throughout the turn.
        self._standing_store_timeout_seconds = standing_store_timeout_seconds
        # Apply the tag path's lineage policy so a different occasion cannot widen disclosure.
        self._policy, self._lineage = policy, lineage
        self._persons = persons
        self._access = access or IdentityAccess.for_files(persons, policy)
        self._graph = graph or EngagementGraph(self._access)
        self._records = records
        # Without a quote resolver, keep the plain transcript window.
        self._quote_window = quote_window
        # Join media on fire turns too so the same transcript renders consistently across occasions.
        self._media_join = media_join
        self._doctrine_store, self._metrics, self._runner = doctrine_store, metrics, runner
        # Platform -> adapter map so reminders fire into their originating platform.
        self._adapters = adapters
        # Dispatch row kinds through factories so only wired events produce an occasion.
        self._event_registry = dict(
            event_registry if event_registry is not None else {"proactive": proactive_occasion}
        )
        self._registry, self._canary = registry, canary
        self._display_name, self._ai_peer = display_name, ai_peer
        self._context_window, self._limits, self._defer_tools = context_window, limits, defer_tools
        # `[heartbeat] timeout_seconds`, NOT `[llm] timeout_seconds`.
        self._timeout_seconds, self._clock, self._zone = timeout_seconds, clock, zone
        # An unwired roster means membership is unavailable, never that the room is empty.
        self._rosters: Mapping[str, RosterSource] = rosters or {}
        self._profile_self_ids = self_ids
        self._preview_source, self._llm_state = preview_source, llm_state
        # Share tool recall with tag turns so earlier calls remain discoverable.
        self._tool_call_log_store = tool_call_log_store
        # Without a store, reasoning removal has no durable record.
        self._reasoning_strip_store = reasoning_strip_store
        self._proactive_runner, self._decisions = proactive_runner, decisions
        # Apply the same presence disclosure policy to every occasion.
        self._presence = presence

    async def build_context(self, occasion: Event) -> TagContext:
        """Read the room floor and the action state used by the proactive gate."""
        scope = Scope(ScopeKind.ROOM, room_scope_id(occasion.platform, occasion.conversation_id))
        ref = (await self._access.person_ref(occasion.person_id, scope=scope)
               if occasion.person_id is not None else None)
        transcript: tuple[TranscriptRow, ...] = ()
        if self._quote_window is not None:
            # Expand only for unresolved parents when no triggering row anchors the window.
            transcript = await self._quote_window.recent_for_window(
                conversation_id=occasion.conversation_id, context_window=self._context_window,
                platform=occasion.platform, stage="fire_context",
            )
        else:
            try:
                transcript = tuple(await self._records.recent(
                    conversation_id=occasion.conversation_id, limit=self._context_window,
                ))
            except Exception:
                # Preserve the turn with reduced context and count the missing read.
                log.exception("fire context read failed; continuing with an empty transcript")
                self._metrics.inc(
                    "nora_errors_total", stage="fire_context", platform=occasion.platform,
                )
        # Resolve transcript names consistently with tag turns.
        transcript = await self._access.name_transcript(
            transcript, platform=occasion.platform, scope=scope)
        if self._media_join is not None:
            transcript = await self._media_join.enrich(
                transcript, path="fire", chat=(occasion.platform, occasion.conversation_id))
        presence, members, shared = await asyncio.gather(
            self._read_presence(occasion),
            self._room_members(occasion),
            self._action_state(occasion),
        )
        return TagContext(
            tag_id=uuid.uuid4().hex, message=as_message(occasion, ref), tagger=ref,
            transcript=transcript, started_at=time.perf_counter(),
            presence=presence, room_members=members, shared=shared,
            lineage_room=(
                await self._lineage.read_room(
                    platform=occasion.platform, conversation_id=occasion.conversation_id,
                ) if self._lineage is not None else None
            ),
        )

    async def _action_state(self, occasion: Event) -> SharedView | None:
        if occasion.kind != "proactive" or self._shared_reader is None:
            return None
        unit = self._unit_for(occasion)
        now_ms = int(self._clock().timestamp() * 1000)
        if unit is not None:
            try:
                return await asyncio.wait_for(self._shared_reader(
                    unit=unit, room=(occasion.platform, occasion.conversation_id), now_ms=now_ms,
                ), timeout=self._standing_store_timeout_seconds)
            except Exception:
                log.exception("fire action-state read failed")
        return SharedView(unit=unit or "", status="unavailable", as_of_ms=now_ms)

    async def _room_members(self, occasion: Event) -> tuple[PersonRef, ...]:
        """Return configured room members without a live roster lookup."""
        if self._policy is None and self._access.is_file_backend:
            return ()
        return await self._access.room_refs(occasion.platform, occasion.conversation_id)

    async def _read_presence(self, occasion: Event) -> Presence | None:
        """Read room-scoped presence at turn time without propagating failures."""
        if self._presence is None:
            return None
        try:
            return await self._presence.read(
                platform=occasion.platform, conversation_id=occasion.conversation_id,
                direct=occasion.conversation_type == "dm",
            )
        except Exception:
            log.exception("fire presence read failed; continuing with the network alone")
            self._metrics.inc(
                "nora_errors_total", stage="fire_presence", platform=occasion.platform,
            )
            return None

    def _unit_for(self, occasion: Event) -> str | None:
        """Resolve the fire event's graph reading unit from destination policy."""
        try:
            convo = (
                self._policy.conversation(occasion.platform, occasion.conversation_id)
                if self._policy is not None
                else None
            )
        except Exception:
            log.exception(
                "fire policy scope unavailable for %s/%s",
                occasion.platform, occasion.conversation_id,
            )
            self._metrics.inc("nora_errors_total", stage="fire_unit", platform=occasion.platform)
            return None
        if convo is None:
            log.warning(
                "no policy conversation for fire scope %s/%s",
                occasion.platform, occasion.conversation_id,
            )
            self._metrics.inc("nora_errors_total", stage="fire_unit", platform=occasion.platform)
            return None
        return convo.unit

    async def run(self, rows: Sequence[Reminder]) -> str:
        """Render a legacy reminder batch with its registered event factory."""
        factory = self._event_registry.get(rows[0].kind)
        if factory is None:
            raise KeyError(
                f"no event factory registered for kind={rows[0].kind!r} "
                f"(reminder {rows[0].id}) — wired: {sorted(self._event_registry)}"
            )
        return await self.speak(factory(rows, self._zone))

    async def speak(
        self, occasion: Event, *, adapter: PlatformAdapter | None = None,
    ) -> str:
        """Run an occasion inside its caller's slot and return its reply outcome."""
        ctx = await self.build_context(occasion)
        # Bind tag_id into the logging contextvar so fire turns are greppable like tags.
        bind_tag_id(ctx.tag_id)
        # Withhold proactive acts whenever required current-state checks are unreadable.
        if occasion.kind == "proactive" and ctx.shared is not None:
            missing_required = _missing_required_sources(ctx.shared)
            if missing_required:
                log.warning(
                    "proactive turn withheld: required shared-state checks unreadable (%s) in %s",
                    sorted(missing_required), occasion.conversation_id,
                )
                self._metrics.inc(
                    "nora_errors_total", stage="shared_state", platform=occasion.platform,
                )
                return "failed_error"
        try:
            # Group all stage spans under a single root per occasion.
            with span(
                occasion.kind,
                **{TRACE_KIND: "generation", "nora.loop": "engagement",
                   "nora.pass_kind": occasion.kind, "nora.platform": occasion.platform,
                   "nora.conversation_id": occasion.conversation_id,
                   "nora.occasion": occasion.kind},
            ):
                outcome = await self._turn(occasion, ctx, adapter=adapter)
                annotate(**{"nora.outcome": outcome})
                if outcome.startswith("failed"):
                    failed(outcome)
                return outcome
        finally:
            clear_tag_id()

    def _adapter_for(self, platform: str) -> PlatformAdapter:
        """Fail rather than crossing platforms when the destination adapter is missing."""
        try:
            return self._adapters[platform]
        except KeyError:
            raise KeyError(
                f"no platform adapter is wired for {platform!r} — "
                f"wired: {sorted(self._adapters)}"
            ) from None

    async def _prepare_turn(
        self, *, occasion: Event, ctx: TagContext, adapter: PlatformAdapter | None,
        proactive: bool, audience: str, act_scope: ExitStack, state: _FireTurnState,
    ) -> _PreparedFireTurn:
        """Resolve adapter, mentions, pass scope, delivery handle, tool surface and prompt."""
        bound_adapter = adapter if adapter is not None else self._adapter_for(occasion.platform)
        identity = await bound_adapter.resolve_identity()
        self_ids = frozenset(getattr(identity, "aliases", ()))
        # Replace mention placeholders before the transcript reaches the model.
        ctx = await turn.rehydrate_mentions(
            ctx=ctx, display_name=self._display_name, access=self._access,
            self_ids=self_ids, metrics=self._metrics,
            content_checks=self._registry.content_checks,
        )
        doctrine = self._doctrine_store.get(applies_to=audience)
        acts = getattr(self._records, "delivery_acts", None)
        if acts is not None:
            runner = self._proactive_runner if proactive else self._runner
            if runner is not None:
                act_scope.enter_context(acts.pass_scope(
                    ctx, "proactive", getattr(runner, "model_id", ""), doctrine.sha256,
                ))
        log.info(
            "fire turn start (tag_id=%s kind=%s conversation_id=%s "
            "person_id=%s doctrine_sha256=%s)",
            ctx.tag_id, occasion.kind, occasion.conversation_id,
            occasion.person_id or "-", doctrine.sha256,
        )
        note_looked_up(*occasion.sources)
        room = Room(
            platform=occasion.platform, conversation_id=occasion.conversation_id,
            roster_source=self._rosters.get(occasion.platform), access=self._access,
            # Omit an invented requester so room tools report unavailable scope when unowned.
            tagger=ctx.tagger, self_ids=self_ids,
        )
        state.permit = asked_by(self._access, occasion, self._metrics, self._pause,
                                sending=self._sending, room=room)
        handle = deliver.build(
            store=self._records, adapter=bound_adapter,
            target=ctx.message.target(), doctrine=doctrine, canary=self._canary,
            send_permitted=state.permit.allowed,
            tag_id=ctx.tag_id, nora_sender_id=identity.primary,
            conversation_id=occasion.conversation_id, budgets=self._registry.budgets(),
            terminal=self._registry.terminal_tools(), metrics=self._metrics,
            param_names=self._registry.tool_param_names(), audience=audience,
            here=shown_room(ctx), intent=occasion.intent,
            cacheable_tools=self._registry.cacheable_tools(),
            tool_call_log_store=self._tool_call_log_store,
            reasoning_strip_store=self._reasoning_strip_store,
            composer=turn.outbound_composer(
                platform=occasion.platform, conversation_id=occasion.conversation_id,
                metrics=self._metrics, access=self._access, rosters=self._rosters,
                preview_source=self._preview_source,
                content_checks=self._registry.content_checks,
            ),
            content_checks=self._registry.content_checks,
        )
        state.handle = handle
        fire_convo = (
            self._policy.conversation(occasion.platform, occasion.conversation_id)
            if self._policy is not None
            else None
        )
        surface = self._registry.surface(
            defer=self._defer_tools, occasion=turn_occasion(voice=ctx.message.voice),
            engagement=True, commit_intentions=occasion.commit_intentions,
            store=self._records, conversation_id=occasion.conversation_id,
            conversation_type=occasion.conversation_type, persons=self._persons,
            deliverer=handle.deliverer, room=room,
            question=render_file_links(ctx.message.body), context_window=self._context_window,
            metrics=self._metrics, transcript=ctx.transcript, fire_turn=True,
            # A relayed turn carries another room's words and may not relay them onward.
            relay_turn=occasion.kind == "relay",
            location_trusted=fire_convo.location if fire_convo is not None else False,
            links=handle.links,
        )
        # Seed verified URLs and attachments after surface build so the carrier is already armed.
        for url in occasion.document_urls:
            handle.links.mint_document(url, published=False)
        for url in occasion.attached_urls:
            handle.links.attach(url)
        for attachment in occasion.attachments:
            handle.links.carry_media(attachment, occasion.media_blobs)
        now = self._clock().astimezone(self._zone)
        speaker = ctx.tagger.name if ctx.tagger is not None else occasion.speaker
        header = occasion.header(ctx.tagger, now)
        floor = engagement_floor(
            ctx, display_name=self._display_name, tagger_name=speaker,
            context_window=self._context_window, now=now, catalogue=surface.prompt_catalogue,
            proactive_event=True,
        )
        pre_fill, tag_message, shown = await self._graph.prompt(
            "proactive", ctx, floor=floor, unit=self._unit_for(occasion),
            display_name=self._display_name, now=now, header=header, room=room,
            show_nora_profile=bool(self._policy and self._policy.shows_self_in(
                occasion.platform, occasion.conversation_id,
            )),
        )
        seed_pass_shown(shown)
        return _PreparedFireTurn(
            ctx=ctx, doctrine=doctrine, handle=handle, surface=surface,
            pre_fill=pre_fill, tag_message=tag_message,
        )

    async def _finalize_turn(
        self, *, occasion: Event, ctx: TagContext, handle: deliver.DeliveryHandle,
        proactive: bool, failure: str | None, stop_reason: str | None, final_text: str,
        waits: bool = False,
    ) -> str:
        """Record pass failure, decline or delivery state and return the fire outcome."""
        await record_pass_failure(
            timed_out=failure == FAILED_TIMEOUT,
            veto=handle.deliverer.called and not handle.deliverer.attempted,
            or_else=(
                "llm_error" if failure is not None else
                None if handle.deliverer.delivered else
                stop_reason if stop_reason in deliver.BUDGET_STOP_REASONS else
                None if proactive else "no_send_call"
            ),
        )
        if not handle.deliverer.delivered:
            if waits:
                return WAITS
            if failure is not None:
                return failed_as(failure, occasion.kind, handle.deliverer)
            if proactive:
                # A fresh check can invalidate an earlier intention; declining it is healthy.
                if final_text.strip():
                    log.info(
                        "proactive turn declined holding %d chars of unrouted prose (tag=%s)",
                        len(final_text), ctx.tag_id,
                    )
                await self._determined(
                    occasion, ctx, verdict="silent",
                    texts=(final_text,) if final_text.strip() else (), stop_reason=stop_reason,
                )
                return SILENT
            return failed_as(FAILED_ERROR, occasion.kind, handle.deliverer)
        # Touch health state so fire-only activity does not look stale on `/health`.
        if self._llm_state is not None:
            self._llm_state.last_success_at = time.time()
        if proactive:
            self._metrics.inc("nora_proactive_spoke_total", platform=occasion.platform)
            await self._determined(
                occasion, ctx, verdict="spoke",
                texts=handle.deliverer.sent_texts, stop_reason=stop_reason,
            )
        return SENT

    async def _turn(
        self, occasion: Event, ctx: TagContext, *, adapter: PlatformAdapter | None = None,
    ) -> str:
        """Run the fire turn and let shutdown cancellation reach its caller."""
        # Keep cleanup state local because concurrent occasions share one FirePath.
        state = _FireTurnState()
        proactive = occasion.kind == "proactive"
        audience = PROACTIVE_AUDIENCE if proactive else AUDIENCE
        act_scope = ExitStack()
        try:
            if ctx.tagger is None and occasion.person_id is not None:
                # Recheck the named holder before firing. Unowned occasions may proceed.
                log.error(
                    "%s turn not fired: %s is no longer in identity.toml",
                    occasion.kind, occasion.person_id,
                )
                return FAILED_POLICY
            setup = await self._prepare_turn(
                occasion=occasion, ctx=ctx, adapter=adapter, proactive=proactive,
                audience=audience, act_scope=act_scope, state=state,
            )
            failure, stop_reason, final_text = await self._invoke(
                doctrine=setup.doctrine, tools=setup.surface.tools,
                limits=setup.surface.limits(self._limits), tool_hooks=setup.surface.hooks,
                pre_fill=setup.pre_fill, guard=setup.handle.guard,
                tool_call_log=setup.handle.tool_call_log,
                reasoning_watch=setup.handle.reasoning_watch, tag_message=setup.tag_message,
                ctx=setup.ctx, platform=occasion.platform, deliverer=setup.handle.deliverer,
                proactive=proactive, audience=audience,
            )
            state.stop_reason, state.completed = stop_reason, failure is None
            return await self._finalize_turn(
                occasion=occasion, ctx=setup.ctx, handle=setup.handle, proactive=proactive,
                failure=failure, stop_reason=stop_reason, final_text=final_text,
                waits=occasion.kind == "compute" and bool(state.permit and state.permit.waits),
            )
        except Exception:
            log.exception("fire turn failed (tag=%s); staying silent", ctx.tag_id)
            self._metrics.inc(
                "nora_silent_failures_total", reason="handler_error",
                platform=occasion.platform, audience=audience,
            )
            state.completed = False
            return failed_as(
                FAILED_ERROR, occasion.kind, state.handle and state.handle.deliverer,
            )
        finally:
            try:
                if (state.completed and state.handle is not None
                        and not state.handle.deliverer.delivered
                        and not state.handle.deliverer.called):
                    await record_pass_silence()
            except Exception:
                log.exception("fire silence item could not be written (tag=%s)", ctx.tag_id)
            finally:
                await settle_pass(None if state.completed else "error")
                act_scope.close()
            if state.stop_reason is not None:
                annotate(**{"nora.stop_reason": state.stop_reason})
            messages = state.handle.deliverer.delivered_count if state.handle is not None else 0
            turn.log_partial_reply(
                messages=messages, stop_reason=state.stop_reason, completed=state.completed,
                platform=occasion.platform, tag_id=ctx.tag_id, metrics=self._metrics,
                logger=log, kind=occasion.kind,
            )

    async def _record_invoke_outcome(
        self, *, failure: str | None, stop_reason: str | None, deliverer: Any,
        proactive: bool, platform: str, audience: str, ctx: TagContext,
        trace: TagTrace | None, captured: TurnCapture,
    ) -> None:
        """Count non-delivery outcomes and persist the fire turn trace under a bounded wait."""
        # A refused reply still called the tool; keep that distinct from an omitted call.
        if failure is None and not deliverer.delivered and not deliverer.called:
            if proactive and stop_reason not in deliver.BUDGET_STOP_REASONS:
                self._metrics.inc("nora_proactive_silence_total", platform=platform)
            else:
                reason = (
                    stop_reason if stop_reason in deliver.BUDGET_STOP_REASONS else "no_send_call"
                )
                log.warning("fire turn %s (tag=%s); nothing was sent", reason, ctx.tag_id)
                self._metrics.inc(
                    "nora_silent_failures_total", reason=reason,
                    platform=platform, audience=audience,
                )
        if self._tag_trace_store is None:
            return
        convo = (self._policy.conversation(platform, ctx.message.conversation_id)
                 if self._policy else None)
        outcome = ("timeout" if failure == FAILED_TIMEOUT else "llm_error") if failure else (
            TOOL_DELIVERY_OUTCOME if deliverer.delivered else "silent"
        )
        base_trace = trace or captured.trace or TagTrace(
            tag_id=ctx.tag_id, conversation_id=ctx.message.conversation_id,
            messages=(), transcript=ctx.transcript, outcome=outcome,
            created_at=int(self._clock().timestamp() * 1000),
        )
        await turn.save_tag_trace(
            store=self._tag_trace_store, trace=base_trace, platform=platform,
            conversation_id=ctx.message.conversation_id, unit=convo.unit if convo else None,
            sent_message_ids=deliverer.sent_message_ids,
            timeout_seconds=self._standing_store_timeout_seconds, logger=log,
            extra_fields={"outcome": outcome, "transcript": ctx.transcript, "occasion": "fire"},
        )

    async def _invoke(
        self, *, doctrine: Any, tools: list[Any], limits: dict[str, Any],
        tool_hooks: tuple[Any, ...], pre_fill: list[dict[str, Any]], guard: ReplyGuard,
        tool_call_log: Any = None, reasoning_watch: Any = None, tag_message: str,
        ctx: TagContext, platform: str, deliverer: Any, proactive: bool = False,
        audience: str = AUDIENCE,
    ) -> tuple[str | None, str | None, str]:
        """Apply the heartbeat timeout and return failure, stop reason and prose."""
        started = time.perf_counter()
        stop_reason: str | None = None
        final_text = ""
        failure: str | None = None
        # Use automatic tool choice for optional speech so silence remains possible.
        runner = self._runner
        if proactive:
            if self._proactive_runner is None:
                raise RuntimeError(
                    "a proactive occasion arrived but no proactive_runner is "
                    "composed — a home room in policy.toml requires the "
                    "composition root to build one"
                )
            runner = self._proactive_runner
        trace = None
        captured = TurnCapture()
        try:
            # Publish heartbeat timeout so tools do not spend the whole turn on one read.
            with turn_deadline(self._timeout_seconds), capture_turn() as captured:
                stop_reason, final_text, trace = await asyncio.wait_for(
                    runner.invoke(
                        doctrine=doctrine, tools=tools, pre_fill=pre_fill, guard=guard,
                        tool_call_log=tool_call_log, reasoning_watch=reasoning_watch,
                        tool_hooks=tool_hooks, tag_message=tag_message, limits=limits, ctx=ctx,
                        trace_attributes=trace_attributes(ctx, doctrine),
                    ),
                    timeout=self._timeout_seconds,
                )
        except TimeoutError:
            log.error("fire turn invocation_timeout (tag=%s)", ctx.tag_id)
            self._metrics.inc(
                "nora_silent_failures_total", reason="invocation_timeout",
                platform=platform, audience=audience,
            )
            failure = FAILED_TIMEOUT
        except Exception:
            log.exception("fire turn llm_error (tag=%s); staying silent", ctx.tag_id)
            self._metrics.inc(
                "nora_silent_failures_total", reason="llm_error",
                platform=platform, audience=audience,
            )
            failure = FAILED_ERROR
        finally:
            self._metrics.observe(
                "nora_llm_latency_seconds", time.perf_counter() - started, audience=audience,
            )
        # Flush partial reasoning records after cleanup so cancelled tasks do not drop them.
        if reasoning_watch is not None:
            await reasoning_watch.flush()
        if stop_reason is not None:
            self._metrics.inc(
                "nora_llm_stop_reason_total", reason=stop_reason, audience=audience,
            )
        # A proactive turn may deliberately end without sending.
        if not proactive and failure is None:
            await turn.recover_unrouted_reply(
                deliverer=deliverer, guard=guard, stop_reason=stop_reason,
                final_text=final_text, platform=platform, tag_id=ctx.tag_id,
                metrics=self._metrics,
                unanswered=not (deliverer.delivered or deliverer.send_unresolved), logger=log,
                fire=True,
            )
        await self._record_invoke_outcome(
            failure=failure, stop_reason=stop_reason, deliverer=deliverer,
            proactive=proactive, platform=platform, audience=audience, ctx=ctx,
            trace=trace, captured=captured,
        )
        return failure, stop_reason, final_text

    async def _determined(
        self, occasion: Event, ctx: TagContext, *, verdict: Verdict,
        texts: Sequence[str], stop_reason: str | None,
    ) -> None:
        d = Determination(
            occasion=occasion.kind, platform=occasion.platform,
            conversation_id=occasion.conversation_id, verdict=verdict,
            texts=tuple(texts), stop_reason=stop_reason, window=window_from(ctx.transcript),
        )
        log_determination(log, d)
        if self._decisions is not None:
            await self._decisions.record(
                writer="proactive_act", platform=occasion.platform,
                conversation_id=occasion.conversation_id,
                verdict=d.verdict, reason=d.disposition,
            )
