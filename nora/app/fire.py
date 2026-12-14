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
from dataclasses import replace
from datetime import datetime
from typing import Any

from nora.access import IdentityAccess
from nora.agent.catalog.model import turn_occasion
from nora.agent.guards import ReplyGuard
from nora.agent.lineage import (
    LineagePolicy,
)
from nora.agent.outbound import OutboundComposer
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.toolkit.results import send_message_text
from nora.app.fire_engagement import AmbientEngagement
from nora.doctrine.loader import DoctrineStore
from nora.domain import audience as audience_names
from nora.domain.blocks import RowStyle, render_rows
from nora.domain.cognition_remind import INTENTS
from nora.domain.compute import ComputeJob, DocumentReadBack
from nora.domain.computer_context import ComputerView
from nora.domain.decision_log import (
    DecisionLogRecorder,
    DecisionWriter,
)
from nora.domain.documents_context import DocumentsView
from nora.domain.events import Event, EventFactory
from nora.domain.external_files import render_file_links
from nora.domain.framing import (
    ComputeBody,
    ComputeHeader,
    LostJobBody,
    LostJobHeader,
    ParticipationHeader,
    ProactiveHeader,
    RelayHeader,
    RequestBody,
)
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.media import MediaBlob
from nora.domain.media_join import MediaJoin
from nora.domain.models import (
    ConversationTarget,
    NormalizedMessage,
    PersonRef,
    TagContext,
    TranscriptRow,
)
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
from nora.domain.standing import (
    DEFAULT_STANDING_STORE_TIMEOUT_SECONDS,
)
from nora.domain.subagent import written_title
from nora.domain.tool_call_log import ToolCallLogStore
from nora.domain.turn_deadline import turn_deadline
from nora.domain.turn_record import (
    TurnCapture,
    capture_turn,
)
from nora.engagement.computer_context import ComputerContextReader
from nora.engagement.documents_context import DocumentsContextReader
from nora.engagement.graph_context import EngagementGraph
from nora.engagement.mentions import MentionRenderer
from nora.engagement.self_presence import PresenceReader
from nora.engagement.stages import deliver
from nora.engagement.stages.invoke import AgentRunner
from nora.memory import (
    active_act_authority,
    record_pass_silence,
)
from nora.obs.determination import (
    WINDOW_BODY_CHARS,
    Determination,
    Verdict,
    log_determination,
    render_mirror,
    window_from,
)
from nora.obs.logging import bind_tag_id, clear_tag_id
from nora.obs.metrics import Metrics
from nora.obs.tracing import TRACE_KIND, annotate, span, trace_attributes
from nora.persons import Persons
from nora.policy import Policy

log = logging.getLogger("nora.app.fire")

# Keep heartbeat failures out of alerts whose denominator counts only tags.
AUDIENCE = audience_names.HEARTBEAT

# The four outcomes. The heartbeat derives the ROW's terminal state from the
# string (`_state_for`: only `sent` is DONE), so these are not log text —
# spelling one differently records a delivery that never happened.
SENT = "sent"
FAILED_POLICY = "failed_policy"
FAILED_TIMEOUT = "failed_timeout"

FAILED_ERROR = "failed_error"

# Participation can decline the floor. Separate its doctrine and failure budget from
# required deliveries.
PARTICIPATION_AUDIENCE = audience_names.PARTICIPATION
# Chosen silence is a healthy outcome: counted as participation silence, never a silent failure.
SILENT = "silent"

# Check pending and firing actions alongside recorded decisions before acting. Any of them
# unread withholds the act; the rest of the view only degrades the prompt.
_REQUIRED_ACTION_SOURCES = ("acts", "turns", "sends")

# Keep proactive decisions separate because a due intention can be declined.
PROACTIVE_AUDIENCE = audience_names.PROACTIVE

# Only undecided occasions need prior decisions. Shadow sends use a separate audience
# so operator traffic cannot count as live speech.
SHADOW_AUDIENCE = audience_names.SHADOW


def proactive_occasion(rows: Sequence[Reminder]) -> Event:
    """Reconsider a due proactive intention in the current room before acting."""
    row = rows[0]
    # The brief's intent. Older rows hold free text here, so only exactly tell/ask
    # counts; a batch that asks anything is an ask, since one answer is then expected.
    intents = {
        r.payload.get("intent") for r in rows if isinstance(r.payload, Mapping)
    } & set(INTENTS)
    return Event(
        platform=row.platform,
        conversation_id=row.conversation_id,
        conversation_type=row.conversation_type,
        person_id=None,
        body=RequestBody(tuple(r.text for r in rows)).render(),
        header=lambda tagger, now: ProactiveHeader(tuple(rows)).render(),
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
        platform=job.platform,
        conversation_id=job.conversation_id,
        conversation_type=job.conversation_type,
        person_id=job.requester_person_id,
        body=ComputeBody(
            written_title(job.payload) or job.task, result, readback, checkpoint, kept_files,
        ).render(),
        header=lambda tagger, now: ComputeHeader(tagger).render(),
        kind="compute",
        commit_intentions=True,
        document_urls=tuple(d.url for d in readback.found if d.url),
        # A finished job's own result link rides with the message, attached by code, only when
        # its bytes are not attached instead (a video clip that could not be fetched): the body
        # tells her it is there and not to write it out.
        attached_urls=(
            (result.url,) if result.status is JobStatus.SUCCEEDED and result.url else ()
        ),
        attachments=attachments,
        media_blobs=(kept,) if attachments and kept is not None else (),
    )


def relay_occasion(
    *, destination: Any, requester: PersonRef, text: str, from_platform: str,
) -> Event:
    """Carry a requested message to a different room under the destination's
    delivery guards. Never call `adapter.send` directly: that would bypass the
    leak scan, egress scan and audit-first write."""
    return Event(
        platform=destination.platform,
        conversation_id=destination.primary_id,
        conversation_type="group",
        person_id=requester.person_id,
        body=text,
        speaker=requester.name,
        header=lambda tagger, now: RelayHeader(requester, from_platform).render(),
        kind="relay",
        commit_intentions=True,
    )


def lost_job_occasion(job: ComputeJob) -> Event:
    """Report lost delivery after restart without claiming that the unobservable job
    itself failed."""
    return Event(
        platform=job.platform,
        conversation_id=job.conversation_id,
        conversation_type=job.conversation_type,
        person_id=job.requester_person_id,
        body=LostJobBody(written_title(job.payload) or job.task).render(),
        header=lambda tagger, now: LostJobHeader(tagger).render(),
        kind="compute_lost",
    )


def participation_occasion(
    *, platform: str, conversation_id: str, conversation_type: str = "group",
) -> Event:
    """Offer the floor in a quiet room without inventing a requester or stored
    event."""
    return Event(
        platform=platform,
        conversation_id=conversation_id,
        conversation_type=conversation_type,
        person_id=None,
        body="",
        header=lambda tagger, now: ParticipationHeader().render(),
        kind="participation",
    )


#: The window in a participation review message: `- Grant: …`, clipped.
_MIRROR_STYLE = RowStyle(handle="bullet")


def _mirror_window(d: Determination) -> str:
    """Render here to keep observability independent of engagement types."""
    if not d.window:
        return ""
    return render_rows(
        d.window, style=_MIRROR_STYLE,
        speaker=lambda r: r.sender_name or "",
        body=lambda r: (r.body or "")[:WINDOW_BODY_CHARS],
        # Clipped before rendering; under markup=True escaping could expand 120 `&` to 600 chars.
        markup=False,
    )


class FirePath:
    """Assemble and deliver one fire turn with an injected clock."""

    def __init__(
        self,
        *,
        persons: Persons,
        records: RecordStore,
        doctrine_store: DoctrineStore,
        metrics: Metrics,
        runner: AgentRunner,
        adapters: Mapping[str, PlatformAdapter],
        registry: ToolRegistry,
        canary: str,
        display_name: str,
        ai_peer: str,
        context_window: int,
        limits: dict[str, Any],
        timeout_seconds: float,
        clock: Callable[[], datetime],
        defer_tools: bool = False,
        media_join: MediaJoin | None = None,
        quote_window: QuoteWindow | None = None,
        rosters: Mapping[str, RosterSource] | None = None,
        self_ids: Set[str] = frozenset(),
        preview_source: LinkPreviewSource | None = None,
        llm_state: Any = None,
        tool_call_log_store: ToolCallLogStore | None = None,
        reasoning_strip_store: Any = None,
        event_registry: Mapping[str, EventFactory] | None = None,
        standing_store_timeout_seconds: float = DEFAULT_STANDING_STORE_TIMEOUT_SECONDS,
        ambient: AmbientEngagement | None = None,
        policy: Policy | None = None,
        participation_runner: AgentRunner | None = None,
        proactive_runner: AgentRunner | None = None,
        shadow_channel: str | None = None,
        shadow_platform: str = "discord",
        decisions: DecisionLogRecorder | None = None,
        presence: PresenceReader | None = None,
        lineage: LineagePolicy | None = None,
        # `<computer>`: the SAME reader the tag
        # path's assembler holds. `None` while `[computer]` is off.
        computer: ComputerContextReader | None = None,
        # `<documents>`: the SAME reader the tag path's assembler
        # holds. `None` while `[documents]` is off.
        documents: DocumentsContextReader | None = None,
        tag_trace_store: Any = None,
        # Share unit state with tag turns so both paths see the same evidence.
        shared: Callable[..., Awaitable[SharedView]] | None = None,
        access: Any = None,  # `nora.access.IdentityAccess`; `None` → file `Persons` reads
    ) -> None:
        self._tag_trace_store = tag_trace_store
        self._shared_reader = shared
        self._computer = computer
        self._documents = documents
        # Bound storage waits because the heartbeat holds the conversation slot throughout the turn.
        self._standing_store_timeout_seconds = standing_store_timeout_seconds
        # Apply the tag path's lineage policy so a different occasion cannot widen disclosure.
        self._policy = policy
        self._lineage = lineage
        self._persons = persons
        self._access = access or IdentityAccess.for_files(persons, policy)
        self._ambient = ambient or AmbientEngagement(EngagementGraph(self._access))
        self._records = records
        # Without a quote resolver, keep the plain transcript window.
        self._quote_window = quote_window
        # Join media on fire turns too so the same transcript renders consistently across occasions.
        self._media_join = media_join
        self._doctrine_store = doctrine_store
        self._metrics = metrics
        self._runner = runner
        # Platform -> adapter, for the reason `EngagementPipeline` holds the
        # same map: fire-path eligibility is NOT platform-specific, so a
        # reminder set in a Discord channel fires into that channel.
        self._adapters = adapters
        # Dispatch row kinds through factories so only explicitly wired events can
        # produce an occasion.
        self._event_registry = dict(
            event_registry if event_registry is not None else {"proactive": proactive_occasion}
        )
        self._registry = registry
        self._canary = canary
        self._display_name = display_name
        self._ai_peer = ai_peer
        self._context_window = context_window
        self._limits = limits
        self._defer_tools = defer_tools
        # `[heartbeat] timeout_seconds`, NOT `[llm] timeout_seconds`. A fire
        # turn has nobody waiting on it, so the tag path's 60s — chosen because
        # a human is staring at a group chat — is the wrong bound here.
        self._timeout_seconds = timeout_seconds
        self._clock = clock
        # An unwired roster means membership is unavailable, never that the room is empty.
        self._rosters: Mapping[str, RosterSource] = rosters or {}
        self._profile_self_ids = self_ids
        # The link-preview fetcher, `None` unless `[preview].enabled` — see the
        # engagement pipeline's identical field for why this one defaults while
        # `deliver.build`'s `composer` does not.
        self._preview_source = preview_source
        self._llm_state = llm_state
        # Share tool recall with tag turns so earlier calls remain discoverable.
        self._tool_call_log_store = tool_call_log_store
        # Without a store, reasoning removal has no durable record.
        self._reasoning_strip_store = reasoning_strip_store
        # Participation needs automatic tool choice so declining the floor remains possible.
        self._participation_runner = participation_runner
        # Proactive acts may also decline a stale intention.
        self._proactive_runner = proactive_runner
        # A configured mirror holds participation sends out of the live room.
        self._shadow_channel = shadow_channel
        self._shadow_platform = shadow_platform
        # Gate decisions and participation drafts can require different operator channels.
        self._decisions = decisions
        # Apply the same presence disclosure policy to every occasion.
        self._presence = presence

    async def build_context(self, occasion: Event) -> TagContext:
        """Read the room floor and the action state used by the proactive gate."""
        # Resolve the occasion's room view; an absent requester remains None.
        scope = Scope(ScopeKind.ROOM, room_scope_id(occasion.platform, occasion.conversation_id))
        ref = (await self._access.person_ref(occasion.person_id, scope=scope)
               if occasion.person_id is not None else None)

        transcript: tuple[TranscriptRow, ...] = ()
        if self._quote_window is not None:
            # Without a triggering row, any visible quote can require a wider window.
            # Expand only for unresolved parents.
            transcript = await self._quote_window.recent_for_window(
                conversation_id=occasion.conversation_id,
                context_window=self._context_window,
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
            transcript = await self._media_join.enrich(transcript, path="fire")

        if occasion.kind == "participation":
            return await self._ambient.floor(
                TagContext(
                    tag_id=uuid.uuid4().hex, message=_synthetic_message(occasion, ref), tagger=ref,
                    transcript=transcript, started_at=time.perf_counter(),
                ),
                presence=self._read_presence(occasion), computer=self._read_computer(occasion),
                documents=self._read_documents(occasion), members=self._room_members(occasion),
            )

        presence, members, shared = await asyncio.gather(
            self._read_presence(occasion),
            self._room_members(occasion),
            self._action_state(occasion),
        )
        return TagContext(
            tag_id=uuid.uuid4().hex, message=_synthetic_message(occasion, ref), tagger=ref,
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
                    unit=unit, room=(occasion.platform, occasion.conversation_id),
                    now_ms=now_ms,
                ), timeout=self._standing_store_timeout_seconds)
            except Exception:
                log.exception("fire action-state read failed")
        return SharedView(unit=unit or "", status="unavailable", as_of_ms=now_ms)

    async def _room_members(self, occasion: Event) -> tuple[PersonRef, ...]:
        """Return configured room members without a live roster lookup."""
        if self._policy is None and self._access.is_file_backend:
            return ()
        return await self._access.room_refs(
            occasion.platform, occasion.conversation_id)

    async def _read_computer(self, occasion: Event) -> ComputerView | None:
        """Read current computer state when the room has access."""
        if self._computer is None:
            return None
        return await self._computer.read(
            platform=occasion.platform, conversation_id=occasion.conversation_id,
            conversation_type=occasion.conversation_type,
        )

    async def _read_documents(self, occasion: Event) -> DocumentsView | None:
        """Omit the document block on missing, empty or failed reads."""
        if self._documents is None:
            return None
        return await self._documents.read(
            platform=occasion.platform, conversation_id=occasion.conversation_id,
            person_id=occasion.person_id,
        )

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
            self._metrics.inc(
                "nora_errors_total", stage="fire_unit",
                platform=occasion.platform,
            )
            return None
        if convo is None:
            log.warning(
                "no policy conversation for fire scope %s/%s",
                occasion.platform, occasion.conversation_id,
            )
            self._metrics.inc(
                "nora_errors_total", stage="fire_unit",
                platform=occasion.platform,
            )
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
        return await self.speak(factory(rows))

    async def speak(
        self, occasion: Event, *, send_permitted: bool = True,
        adapter: PlatformAdapter | None = None,
    ) -> str:
        """Run an occasion inside its caller's slot and return its reply outcome."""
        if occasion.kind == "participation":
            await self._ambient.retry(
                self._unit_for(occasion), occasion.platform, occasion.conversation_id,
            )
        ctx = await self.build_context(occasion)
        # Every log line for the rest of this turn — across every stage it calls
        # into — carries the tag id without naming it (nora.obs.logging's
        # contextvar bridge), so a fire turn is greppable exactly like a tag.
        bind_tag_id(ctx.tag_id)
        # A claimed row proves only that an act is due. Withhold it if current evidence
        # cannot establish need.
        if occasion.kind == "proactive" and ctx.shared is not None:
            failed = {
                name for name, state in ctx.shared.sources
                if state in ("unavailable", "partial")
            }
            missing_required = (
                {name for name in _REQUIRED_ACTION_SOURCES
                 if name not in {n for n, _ in ctx.shared.sources}}
                | (failed & set(_REQUIRED_ACTION_SOURCES))
            )
            if ctx.shared.status == "unavailable" and not ctx.shared.sources:
                missing_required = set(_REQUIRED_ACTION_SOURCES)
            if missing_required:
                log.warning(
                    "proactive turn withheld: required shared-state checks "
                    "unreadable (%s) in %s",
                    sorted(missing_required), occasion.conversation_id,
                )
                self._metrics.inc(
                    "nora_errors_total", stage="shared_state",
                    platform=occasion.platform,
                )
                return "failed_error"
        # Block delivery at the send boundary so only the operator mirror can receive a
        # shadow draft.
        if occasion.kind == "participation" and self._shadow_channel is not None:
            send_permitted = False
        try:
            # Group all stage spans under a single root per occasion.
            with span(
                occasion.kind,
                **{TRACE_KIND: "generation",
                   "nora.platform": occasion.platform,
                   "nora.conversation_id": occasion.conversation_id,
                   "nora.occasion": occasion.kind,
                   # Meaningful only for participation, and False elsewhere rather than absent — an
                   # attribute that appears on some roots and not others cannot be filtered on.
                   "nora.shadow": (
                       occasion.kind == "participation"
                       and self._shadow_channel is not None
                   ),
                },
            ):
                outcome = await self._turn(
                    occasion, ctx, send_permitted=send_permitted,
                    adapter=adapter,
                )
                annotate(**{"nora.outcome": outcome})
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

    async def _turn(
        self, occasion: Event, ctx: TagContext, *, send_permitted: bool = True,
        adapter: PlatformAdapter | None = None,
    ) -> str:
        """Run the fire turn and let shutdown cancellation reach its caller."""
        # Keep cleanup state local because concurrent occasions share one FirePath.
        handle = None
        stop_reason: str | None = None
        completed = False
        # Quiet participation and proactive turns are successful outcomes.
        participation = occasion.kind == "participation"
        proactive = occasion.kind == "proactive"
        audience = (
            PARTICIPATION_AUDIENCE if participation
            else PROACTIVE_AUDIENCE if proactive
            else AUDIENCE
        )
        act_scope = ExitStack()
        try:
            tagger = ctx.tagger
            if tagger is None and occasion.person_id is not None:
                # Recheck the named holder before firing. Unowned occasions may proceed.
                log.error(
                    "%s turn not fired: %s is no longer in identity.toml",
                    occasion.kind, occasion.person_id,
                )
                return FAILED_POLICY

            # A durable caller hands its owner-bound adapter in: the occasion's
            # sends then fence under that work's identity, exactly like
            # `run_durable`'s `bound_adapter`. Absent, the registry's is used.
            bound_adapter = (
                adapter if adapter is not None
                else self._adapter_for(occasion.platform)
            )
            identity = await bound_adapter.resolve_identity()
            self_ids = frozenset(getattr(identity, "aliases", ()))
            # Replace mention placeholders with names before the transcript reaches the
            # model: here, not at ingest (the audit stores what arrived) and not in the
            # prefill (which may not import nora.platform).
            ctx = await MentionRenderer(
                display_name=self._display_name, access=self._access,
                self_ids=self_ids, metrics=self._metrics,
                content_checks=self._registry.content_checks,
            ).rehydrate(ctx)

            doctrine = self._doctrine_store.get(applies_to=audience)
            acts = getattr(self._records, "delivery_acts", None)
            if acts is not None:
                runner = (
                    self._participation_runner if participation else
                    self._proactive_runner if proactive else self._runner
                )
                if runner is not None:
                    act_scope.enter_context(acts.pass_scope(
                        ctx, "ambient" if participation else "proactive",
                        getattr(runner, "model_id", ""), doctrine.sha256,
                    ))
            log.info(
                "fire turn start (tag_id=%s kind=%s conversation_id=%s "
                "person_id=%s doctrine_sha256=%s)",
                ctx.tag_id, occasion.kind, occasion.conversation_id,
                occasion.person_id or "-", doctrine.sha256,
            )

            handle = deliver.build(
                store=self._records, adapter=bound_adapter,
                target=ctx.message.target(),
                doctrine=doctrine, canary=self._canary, tag_id=ctx.tag_id,
                # Resolve the sender on the target platform before auditing her own message.
                nora_sender_id=identity.primary,
                conversation_id=occasion.conversation_id,
                # `allowed_mcp` left at its default (empty) on purpose: a fire
                # turn is an occasion nobody asked for, so it gets no MCP tool,
                # and the `surface()` call below likewise never passes one.
                budgets=self._registry.budgets(),
                terminal=self._registry.terminal_tools(), metrics=self._metrics,
                param_names=self._registry.tool_param_names(),
                audience=audience,
                intent=occasion.intent,
                cacheable_tools=self._registry.cacheable_tools(),
                tool_call_log_store=self._tool_call_log_store,
                reasoning_strip_store=self._reasoning_strip_store,
                # Only unsolicited participation observes a send cooldown.
                send_permitted=send_permitted,
                # Apply the false-speak guard only to participation. Requested
                # deliveries can owe an explicit unavailable answer.
                lookups=(
                    self._registry.lookup_tools() if participation else None
                ),
                # Route fire messages through the same outbound decoration as direct replies.
                composer=OutboundComposer(
                    platform=occasion.platform, conversation_id=occasion.conversation_id,
                    metrics=self._metrics, access=self._access,
                    roster_source=self._rosters.get(occasion.platform),
                    preview_source=self._preview_source,
                    content_checks=self._registry.content_checks,
                ),
                content_checks=self._registry.content_checks,
            )
            room = Room(
                platform=occasion.platform, conversation_id=occasion.conversation_id,
                roster_source=self._rosters.get(occasion.platform), access=self._access,
                # Omit an invented requester so room tools report unavailable scope
                # when nobody asked.
                tagger=tagger, self_ids=self_ids,
            )
            # Shadow-held participation stays strict because the draft goes
            # to the review channel, outside the room the location check reads.
            fire_convo = (
                self._policy.conversation(occasion.platform, occasion.conversation_id)
                if self._policy is not None
                and not (occasion.kind == "participation" and self._shadow_channel is not None)
                else None
            )
            surface = self._registry.surface(
                # `[llm] defer_tools`.
                defer=self._defer_tools,
                occasion=turn_occasion(voice=ctx.message.voice),
                engagement=True,
                commit_intentions=participation or occasion.commit_intentions,
                store=self._records, conversation_id=occasion.conversation_id,
                conversation_type=occasion.conversation_type, persons=self._persons,
                deliverer=handle.deliverer, room=room,
                question=render_file_links(ctx.message.body),
                context_window=self._context_window,
                metrics=self._metrics,
                # The shown window; verbatim attribution reads recorded history through the graph.
                transcript=ctx.transcript,
                # The one thing that tells a tool this turn was not a tag.
                fire_turn=True,
                # A relayed message carries another room's words: its turn may not relay them
                # onward (8765_44837).
                relay_turn=occasion.kind == "relay",
                location_trusted=fire_convo.location if fire_convo is not None else False,
                # Share earned links with the deliverer so it can restore omitted references.
                links=handle.links,
            )
            # Seed the carrier only with verified document URLs supplied to this turn,
            # after the surface is built: building the tools arms the carrier.
            for url in occasion.document_urls:
                handle.links.mint_document(url, published=False)
            for url in occasion.attached_urls:
                handle.links.attach(url)
            for attachment in occasion.attachments:
                handle.links.carry_media(attachment, occasion.media_blobs)
            now = self._clock().astimezone()
            speaker = tagger.name if tagger is not None else occasion.speaker
            header = occasion.header(tagger, now)
            pre_fill, tag_message = await self._ambient.prompt(
                ctx, unit=self._unit_for(occasion), display_name=self._display_name,
                speaker=speaker, context_window=self._context_window,
                now=now, catalogue=surface.prompt_catalogue, header=header, room=room,
                proactive_event=not participation,
                show_nora_profile=participation or bool(self._policy and self._policy.shows_self_in(
                    occasion.platform, occasion.conversation_id,
                )),
            )

            failure, stop_reason, final_text = await self._invoke(
                doctrine=doctrine, tools=surface.tools, limits=surface.limits(self._limits),
                tool_hooks=surface.hooks,
                pre_fill=pre_fill,
                guard=handle.guard, tool_call_log=handle.tool_call_log,
                reasoning_watch=handle.reasoning_watch,
                tag_message=tag_message, ctx=ctx,
                platform=occasion.platform, deliverer=handle.deliverer,
                participation=participation, proactive=proactive,
                audience=audience,
            )
            # Capture invocation completion now because a timeout after delivery still
            # counts as sent but can truncate the reply.
            completed = failure is None
            if not handle.deliverer.delivered:
                if failure is not None:
                    return failure
                if participation:
                    # Distinguish a genuine decline from a drafted message held at
                    # delivery. The length goes to INFO without putting group speech in
                    # the log; the prose itself is DEBUG.
                    if final_text.strip():
                        log.info(
                            "participation turn declined the floor holding %d "
                            "chars of unrouted prose (tag=%s)",
                            len(final_text), ctx.tag_id,
                        )
                        log.debug(
                            "unrouted participation prose (tag=%s): %s",
                            ctx.tag_id, final_text,
                        )
                    # A completed participation turn may intentionally leave the room silent.
                    await self._determined(
                        occasion, ctx, doctrine, verdict="silent",
                        texts=handle.deliverer.held_texts or (
                            (final_text,) if final_text.strip() else ()
                        ),
                        held=bool(handle.deliverer.held_texts),
                        stop_reason=stop_reason,
                    )
                    return SILENT
                if proactive:
                    # A fresh check can invalidate an earlier intention. Declining it
                    # is healthy.
                    if final_text.strip():
                        log.info(
                            "proactive turn declined holding %d chars of "
                            "unrouted prose (tag=%s)", len(final_text), ctx.tag_id,
                        )
                    # Proactive decisions have no cooldown or mirror but still belong
                    # in the log.
                    await self._determined(
                        occasion, ctx, doctrine, verdict="silent",
                        texts=(final_text,) if final_text.strip() else (),
                        held=False, stop_reason=stop_reason,
                    )
                    return SILENT
                return FAILED_ERROR

            # A delivered reply implies a successful invocation; without this touch, a
            # process whose only recent speech was a reminder reports a stale LLM on /health.
            if self._llm_state is not None:
                self._llm_state.last_success_at = time.time()
            if proactive:
                self._metrics.inc(
                    "nora_proactive_spoke_total", platform=occasion.platform,
                )
                await self._determined(
                    occasion, ctx, doctrine, verdict="spoke",
                    texts=handle.deliverer.sent_texts, held=False,
                    stop_reason=stop_reason,
                )
            if participation:
                self._metrics.inc(
                    "nora_participation_spoke_total", platform=occasion.platform,
                )
                await self._determined(
                    occasion, ctx, doctrine, verdict="spoke",
                    texts=handle.deliverer.sent_texts, held=False,
                    stop_reason=stop_reason,
                )
            return SENT
        except Exception:
            log.exception("fire turn failed (tag=%s); staying silent", ctx.tag_id)
            self._metrics.inc(
                "nora_silent_failures_total", reason="handler_error",
                platform=occasion.platform, audience=audience,
            )
            # Whatever the invocation reported, this turn did NOT reach its end —
            # which is what makes `pipeline_error` reachable for a fault raised
            # after some messages had already gone out.
            completed = False
            return FAILED_ERROR
        finally:
            try:
                if ((participation or completed) and handle is not None
                        and not handle.deliverer.delivered
                        and (participation or not handle.deliverer.called)):
                    await record_pass_silence()
            except Exception:
                log.exception("fire silence item could not be written (tag=%s)", ctx.tag_id)
            finally:
                authority = active_act_authority()
                act_scope.close()
            if participation:
                await self._ambient.close(authority, ctx)
            if stop_reason is not None:
                annotate(**{"nora.stop_reason": stop_reason})
            messages = handle.deliverer.delivered_count if handle is not None else 0
            if messages:
                reason = deliver.truncation_reason(
                    stop_reason=stop_reason, completed=completed,
                )
                if reason is not None:
                    log.warning(
                        "partial_reply: %d %s message(s) sent, then %s "
                        "(tag=%s)", messages, occasion.kind, reason, ctx.tag_id,
                    )
                    self._metrics.inc(
                        "nora_partial_replies_total", reason=reason,
                        platform=occasion.platform,
                    )

    async def _invoke(
        self,
        *,
        doctrine: Any,
        tools: list[Any],
        limits: dict[str, Any],
        tool_hooks: tuple[Any, ...],
        pre_fill: list[dict[str, Any]],
        guard: ReplyGuard,
        tool_call_log: Any = None,
        reasoning_watch: Any = None,
        tag_message: str,
        ctx: TagContext,
        platform: str,
        deliverer: Any,
        participation: bool = False,
        proactive: bool = False,
        audience: str = AUDIENCE,
    ) -> tuple[str | None, str | None, str]:
        """Apply the heartbeat timeout and return failure, stop reason and prose."""
        started = time.perf_counter()
        stop_reason: str | None = None
        # Optional prose is kept for the calling room's recovery path.
        final_text = ""
        failure: str | None = None
        # Use automatic tool choice for optional speech so silence remains possible.
        runner = self._runner
        if participation:
            if self._participation_runner is None:
                raise RuntimeError(
                    "a participation occasion arrived but no participation_runner "
                    "is composed — [participation] enabled = true requires the "
                    "composition root to build one"
                )
            runner = self._participation_runner
        if proactive:
            # Same shape, same reason, its own parameter: a proactive act turn must be able to end
            # in silence, and the tag runner's `required` pin would demand a send.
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
            # `[heartbeat].timeout_seconds`, published to the turn's tools:
            # the vision describer was built from the `[llm]` loop and would
            # otherwise spend a heartbeat's whole budget on one read.
            with turn_deadline(self._timeout_seconds), capture_turn() as captured:
                stop_reason, final_text, trace = await asyncio.wait_for(
                    runner.invoke(
                        doctrine=doctrine, tools=tools, pre_fill=pre_fill, guard=guard,
                        tool_call_log=tool_call_log, reasoning_watch=reasoning_watch,
                        tool_hooks=tool_hooks,
                        tag_message=tag_message, limits=limits, ctx=ctx,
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
            # Attribute timeout and latency to the audience whose budget governed the
            # turn.
            self._metrics.observe(
                "nora_llm_latency_seconds", time.perf_counter() - started,
                audience=audience,
            )
        # Flush partial reasoning records after cleanup, before recovery. Awaiting
        # inside cancelled cleanup risks losing the record. Bound the wait while
        # holding the slot.
        if reasoning_watch is not None:
            await reasoning_watch.flush()
        if stop_reason is not None:
            self._metrics.inc(
                "nora_llm_stop_reason_total", reason=stop_reason, audience=audience,
            )
        # Recover eligible completed prose before counting a missing send. Never on
        # participation: prose under auto tool choice is the model declining the floor.
        if (
            not participation
            # NEVER on the proactive occasion either, for the same reason:
            # prose under `tool_choice="auto"` IS the decline.
            and not proactive
            and failure is None
            and stop_reason == "end_turn"
            # Cancelled calls contain guard text. Recovering it would expose the veto
            # and falsely mark delivery.
            and not guard.cancelled_model_call
            and not deliverer.delivered
            and final_text.strip()
            and await send_message_text(deliverer, final_text, source="recovered")
        ):
            self._metrics.inc("nora_recovered_replies_total", platform=platform)
            log.warning(
                "fire turn recovered a reply written WITHOUT message_send "
                "(tag=%s, %d chars)", ctx.tag_id, len(final_text),
            )

        # A refused reply still called the tool. Keep that distinct from an omitted
        # call.
        if failure is None and not deliverer.delivered and not deliverer.called:
            if participation and stop_reason not in deliver.BUDGET_STOP_REASONS:
                # Count a voluntary decline only after a completed invocation.
                self._metrics.inc(
                    "nora_participation_silence_total", platform=platform,
                )
            elif proactive and stop_reason not in deliver.BUDGET_STOP_REASONS:
                # The same healthy default for the proactive act turn: she read
                # the room again and declined her own earlier intention. Its
                # own series, same budget-cut exclusion.
                self._metrics.inc(
                    "nora_proactive_silence_total", platform=platform,
                )
            else:
                # Distinguish missing send calls from budget exhaustion for required
                # deliveries.
                reason = (
                    stop_reason if stop_reason in deliver.BUDGET_STOP_REASONS else "no_send_call"
                )
                log.warning("fire turn %s (tag=%s); nothing was sent", reason, ctx.tag_id)
                self._metrics.inc(
                    "nora_silent_failures_total", reason=reason,
                    platform=platform, audience=audience,
                )
        if self._tag_trace_store is not None:
            from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, TagTrace
            convo = (self._policy.conversation(platform, ctx.message.conversation_id)
                     if self._policy else None)
            outcome = ("timeout" if failure == FAILED_TIMEOUT else "llm_error") if failure else (
                TOOL_DELIVERY_OUTCOME if deliverer.delivered else "silent"
            )
            trace = trace or captured.trace or TagTrace(
                tag_id=ctx.tag_id, conversation_id=ctx.message.conversation_id,
                messages=(), transcript=ctx.transcript, outcome=outcome,
                created_at=int(self._clock().timestamp() * 1000),
            )
            trace = replace(
                trace, outcome=outcome, transcript=ctx.transcript, platform=platform,
                occasion="participation" if participation else "fire",
                unit=convo.unit if convo else None,
                bound_rooms=(platform + ":" + ctx.message.conversation_id,),
                sent_message_ids=deliverer.sent_message_ids,
            )
            try:
                await asyncio.wait_for(
                    self._tag_trace_store.save(trace), self._standing_store_timeout_seconds,
                )
            except Exception:
                log.exception("fire turn trace could not be retained")
        return failure, stop_reason, final_text

    async def _determined(
        self, occasion: Event, ctx: TagContext, doctrine: Any, *,
        verdict: Verdict, texts: Sequence[str], held: bool,
        stop_reason: str | None,
    ) -> None:
        """Log all determinations and mirror only configured participation decisions."""
        d = Determination(
            occasion=occasion.kind,
            platform=occasion.platform,
            conversation_id=occasion.conversation_id,
            verdict=verdict,
            texts=tuple(texts),
            held=held,
            shadow_hold=(
                occasion.kind == "participation" and self._shadow_channel is not None
            ),
            stop_reason=stop_reason,
            window=window_from(ctx.transcript),
        )
        log_determination(log, d)
        await self._log_decision(occasion, d)
        if occasion.kind == "participation":
            await self._mirror(occasion, ctx, doctrine, d)

    async def _log_decision(self, occasion: Event, d: Determination) -> None:
        """Share each determination with other deciders independently of mirror delivery."""
        if self._decisions is None:
            return
        writer: DecisionWriter | None = (
            "participation" if occasion.kind == "participation"
            else "proactive_act" if occasion.kind == "proactive"
            else None
        )
        if writer is None:
            return
        # The disposition label, never her words, so the row can reach a gate call without egress.
        await self._decisions.record(
            writer=writer, platform=occasion.platform,
            conversation_id=occasion.conversation_id,
            verdict=d.verdict, reason=d.disposition,
        )

    async def _mirror(
        self, occasion: Event, ctx: TagContext, doctrine: Any,
        d: Determination,
    ) -> None:
        """Send participation decisions, including silence, only to the operator channel."""
        if self._shadow_channel is None:
            return
        try:
            adapter = self._adapters.get(self._shadow_platform)
            if adapter is None:
                raise KeyError(
                    f"no platform adapter is wired for the shadow platform "
                    f"{self._shadow_platform!r} — wired: {sorted(self._adapters)}"
                )
            identity = await adapter.resolve_identity()
            handle = deliver.build(
                store=self._records, adapter=adapter,
                target=ConversationTarget(
                    platform=self._shadow_platform,
                    conversation_id=self._shadow_channel,
                    # The mirror channel is operator-facing; `group` keeps the
                    # audit row's conversation_type honest without a platform
                    # round-trip to classify it.
                    conversation_type="group",
                ),
                doctrine=doctrine, canary=self._canary, tag_id=ctx.tag_id,
                nora_sender_id=identity.primary,
                conversation_id=self._shadow_channel,
                budgets=self._registry.budgets(),
                terminal=self._registry.terminal_tools(), metrics=self._metrics,
                param_names=self._registry.tool_param_names(),
                audience=SHADOW_AUDIENCE,
                # Plain operator-facing text: no roster, no mention composer —
                # `None` is `deliver.build`'s documented inert value, and the
                # keyword has no default there precisely so this is a decision.
                composer=None,
                cacheable_tools=self._registry.cacheable_tools(),
                tool_call_log_store=self._tool_call_log_store,
                reasoning_strip_store=self._reasoning_strip_store,
                # The mirror is not subject to the room's participation
                # cooldown — it is how a cooldown-HELD message is reviewed at
                # all, so holding the mirror too would hide exactly that case.
                send_permitted=True,
                content_checks=self._registry.content_checks,
            )
            # A configured mirror implies that live delivery was held.
            mirrored = await handle.deliverer.deliver(
                render_mirror(d, window=_mirror_window(d)), source="shadow",
            )
            if not mirrored:
                # A guard can refuse delivery without raising. Count that refusal as a
                # mirror failure.
                log.error(
                    "participation shadow mirror not delivered: %s (tag=%s)",
                    handle.deliverer.last_outcome or "unknown", ctx.tag_id,
                )
                self._metrics.inc(
                    "nora_errors_total", stage="participation_shadow",
                    platform=occasion.platform,
                )
        except Exception:
            log.exception("participation shadow mirror failed (tag=%s)", ctx.tag_id)
            self._metrics.inc(
                "nora_errors_total", stage="participation_shadow",
                platform=occasion.platform,
            )

def _synthetic_message(
    occasion: Event, ref: PersonRef | None,
) -> NormalizedMessage:
    """Falsy sender_id and timestamp block reactions. Keep voice false for deferred text."""
    return NormalizedMessage(
        platform=occasion.platform,
        conversation_id=occasion.conversation_id,
        conversation_type=occasion.conversation_type,
        sender_id="",
        sender_name=ref.name if ref is not None else occasion.speaker,
        # 0, not None, because the field is int.
        timestamp=0,
        body=occasion.body,
        raw={},
    )
