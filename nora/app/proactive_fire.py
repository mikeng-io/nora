"""Run the due-intention occasion through the fire path's guarded delivery."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Literal, Protocol, cast

from nora.access import IdentityAccess
from nora.agent.before_sending import Answer, BeforeSending
from nora.agent.delivery_acts import note_context
from nora.agent.prefill import engagement_floor, shown_room
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.surface import ToolSurface, call_request_tools
from nora.app.proactive_poller import ClaimStore
from nora.doctrine.loader import Doctrine, DoctrineStore
from nora.domain.actions import ActionOwner
from nora.domain.audience import PROACTIVE
from nora.domain.blocks import ContextBlock
from nora.domain.documents import DocumentAuthority
from nora.domain.identity import PlatformIdentity
from nora.domain.lineage import PORTAL, room_key
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.media_join import MediaJoin
from nora.domain.models import ConversationTarget, NormalizedMessage, TagContext
from nora.domain.ports import LinkPreviewSource, PlatformAdapter, RecordStore, RosterSource
from nora.domain.quote_window import QuoteWindow
from nora.engagement.documents_context import DocumentsContextReader
from nora.engagement.portal_records import PortalRoomRecords, note_prompt
from nora.engagement.self_presence import PresenceReader
from nora.engagement.stages import deliver, invoke, turn
from nora.memory import (
    ACTED_INSTEAD,
    RECHECK_UNAVAILABLE,
    STOPPED,
    WITNESS_GONE,
    ActAuthority,
    ActEnvelope,
    ActRefused,
    PassContext,
    PassScope,
    ProactiveClaim,
    ProactiveInput,
    ReadingRoom,
    Unfinished,
    act_pass,
    note_pass_end,
    pass_social_act,
    record_pass_failure,
    record_pass_lost_tools,
    record_pass_silence,
    seed_pass_shown,
)
from nora.obs.logging import bind_tag_id, clear_tag_id
from nora.obs.metrics import Metrics
from nora.obs.tracing import TRACE_KIND, annotate, current_trace_id, failed, root_span
from nora.persons import Persons
from nora.platform.portal import PortalSurface
from nora.policy import Policy

log = logging.getLogger(__name__)

#: How long something due in a private chat waits for its person to be allowed one.
_PRIVATE_WAIT = timedelta(days=1)


class RecheckResult(Protocol):
    @property
    def status(self) -> Literal["deliver", "withhold", "hold", "unavailable"]: ...

    @property
    def reason(self) -> str | None: ...


class DeliveryRecheck(Protocol):
    async def recheck(
        self, intention_id: str, destination: str, now: datetime, *, occurrence: str | None = None,
    ) -> RecheckResult: ...

    async def owes_words(self, unit: str, intention_id: str, now: datetime) -> bool: ...

    async def private_chat_allowed(self, person: str) -> bool: ...


class _PassView(Protocol):
    @property
    def status(self) -> str: ...

    @property
    def intention_visible(self) -> bool: ...

    @property
    def witness_gone(self) -> bool: ...

    @property
    def shown(self) -> frozenset[str]: ...

    def render(self) -> str: ...


class FireAssembler(Protocol):
    async def assemble(
        self, pass_name: Literal["proactive"], data: ProactiveInput,
        floor: Sequence[ContextBlock], scope: PassScope, now: datetime,
    ) -> _PassView: ...


@dataclass(frozen=True, slots=True)
class FireRoom:
    access: IdentityAccess
    records: RecordStore
    persons: Persons
    quote_window: QuoteWindow
    presence: PresenceReader | None
    policy: Policy
    adapters: Mapping[str, PlatformAdapter]
    rosters: Mapping[str, RosterSource]
    previews: LinkPreviewSource | None
    documents: DocumentsContextReader | None = None
    portal_lines: Any = None  # reads a portal room's lines by who owns them
    media_join: MediaJoin | None = None  # says what was in a portal room's pictures

    def records_of(self, target: ConversationTarget) -> RecordStore:
        """The store a pass reads and writes: a portal room's lines are read by their owner."""
        return cast(RecordStore, PortalRoomRecords(
            self.records, self.portal_lines, self.access, target.conversation_id,
        )) if target.platform == PORTAL else self.records


@dataclass(frozen=True, slots=True)
class FireAgent:
    runner: invoke.AgentRunner
    registry: ToolRegistry
    doctrine: DoctrineStore
    canary: str
    display_name: str
    context_window: int
    limits: dict[str, Any]
    defer_tools: bool
    timeout_seconds: float
    metrics: Metrics
    revisions: Callable[[], Mapping[str, str | None]]
    tool_call_log: Any
    reasoning_strip: Any
    timeout: Callable[[float], Any] = asyncio.timeout
    wait_for: Callable[..., Any] = asyncio.wait_for


@dataclass(slots=True)
class _Ending:
    """What a turn leaves to its settlement, however it ends."""

    lost: int = 0  # tool records lost whose marker the pass could not store
    held: bool = False  # held back: this room may not be shown it now


class _ReplyAdmission:
    def __init__(
        self, recheck: DeliveryRecheck, acts: ActEnvelope, authority: ActAuthority,
        target: ConversationTarget, clock: Callable[[], datetime], occurrence: str,
        still_open: Callable[[], Awaitable[Answer]],
    ) -> None:
        self._recheck = recheck
        self._acts = acts
        self._authority = authority
        self._destination = room_key(target.platform, target.conversation_id)
        self._clock = clock
        self._occurrence = occurrence
        self._still_open = still_open
        self.withheld = False
        self.held = False  # withheld because the room changed: the occurrence waits
        self._stopped = False

    async def allowed(self) -> bool:
        """Whether a send may go now; raises `ActRefused` when a person stopped its matter, or
        when an act of her own was all it asked for."""
        if self._stopped:
            raise ActRefused(STOPPED)
        if self.withheld:
            return False
        intention = self._authority.intention
        if intention is None:
            raise ValueError("a due reply requires intention authority")
        if pass_social_act():
            owed = await self._owes_words(intention)
            if owed is None:
                await self._acts.record_silence(
                    self._authority, reason=RECHECK_UNAVAILABLE, recheck_reason="read_failed",
                )
                self.withheld = True
                return False
            if not owed:
                raise ActRefused(ACTED_INSTEAD)
        result = await self._recheck.recheck(
            intention, self._destination, self._clock(), occurrence=self._occurrence,
        )
        if result.status == "deliver":
            if await self._still_open() == "open":
                return True
            log.info("Proactive send held back: its room changed while it was written")
            self.withheld = self.held = True
            return False
        if result.status == "hold":
            self.withheld = self.held = True
            return False
        if result.status == "unavailable":
            await self._acts.record_silence(
                self._authority, reason=RECHECK_UNAVAILABLE, recheck_reason=result.reason,
            )
        else:
            await self._acts.record_silence(self._authority, reason=result.reason or result.status)
        self.withheld = True
        self._stopped = result.reason == STOPPED
        if self._stopped:
            raise ActRefused(STOPPED)
        return False

    async def _owes_words(self, intention: str) -> bool | None:
        """None while it cannot be told, so that the occurrence is tried again."""
        try:
            return await self._recheck.owes_words(
                self._authority.unit or "", intention, self._clock())
        except Exception as error:  # noqa: BLE001 - unknown is not "nobody"
            log.error("Whom a due intention owes words is unreadable (%s)", type(error).__name__)
            return None


class ProactiveFire:
    def __init__(
        self, room: FireRoom, agent: FireAgent, assembler: FireAssembler, claims: ClaimStore,
        acts: ActEnvelope, recheck: DeliveryRecheck,
        clock: Callable[[], datetime], sending: BeforeSending,
    ) -> None:
        self._room = room
        self._agent = agent
        self._assembler = assembler
        self._claims = claims
        self._acts = acts
        self._recheck = recheck
        self._clock = clock
        self._sending = sending

    async def run(self, claim: ProactiveClaim, target: ConversationTarget | None) -> None:
        agent = self._agent
        unfinished: Unfinished = "failed"
        if target is None:
            try:
                unit_authority = self._authority(claim, None, "")
                await self._acts.record_silence(unit_authority, reason="no_destination")
            except asyncio.CancelledError:
                unfinished = "stopped"
                raise
            finally:
                await self._claims.settle(claim, self._clock(), unfinished=unfinished)
            return
        bind_tag_id(claim.pass_id)
        try:
            with root_span("proactive", links=(), parent=None, **{
                TRACE_KIND: "generation", "nora.loop": "engagement",
                "nora.pass_kind": "proactive", "nora.pass_id": claim.pass_id,
                "nora.unit": claim.due.unit, "nora.tag_id": claim.pass_id,
                "nora.platform": target.platform, "nora.conversation_id": target.conversation_id,
            }):
                authority = self._authority(claim, target, "")
                ending = _Ending()
                try:
                    async with agent.timeout(agent.timeout_seconds):
                        if target.platform == PORTAL and (
                                shut := await self._private_chat_shut(target.conversation_id)):
                            ending.held = self._clock() - claim.due.eligible_at <= _PRIVATE_WAIT
                            if not ending.held:
                                await self._acts.record_silence(authority, reason=shut)
                            return
                        doctrine = agent.doctrine.get(applies_to=PROACTIVE)
                        authority = self._authority(claim, target, doctrine.sha256)
                        adapter: Any = self._room.adapters[target.platform]
                        if isinstance(adapter, PortalSurface):  # her line is this pass's own
                            adapter = adapter.bind_owner(ActionOwner("due", claim.pass_id))
                        identity = await adapter.resolve_identity()
                        ctx = await self._context(claim, target, identity.aliases)
                        await self._turn(
                            claim, ctx, authority, doctrine, adapter, identity, ending,
                        )
                except TimeoutError:
                    await self._acts.record_failure(authority, "timeout")
                    raise
                except asyncio.CancelledError:
                    unfinished = "stopped"  # The process ended the turn, as a crash would.
                    raise
                finally:
                    if ending.held and unfinished == "failed":
                        unfinished = "held"
                    unmarked = await self._mark_lost(authority, ending.lost)
                    settled = await agent.wait_for(
                        self._claims.settle(
                            claim, self._clock(), lost=unmarked, room=authority.room,
                            unfinished=unfinished,
                        ),
                        timeout=agent.timeout_seconds,
                    )
                    held = unfinished == "held" and settled == "released"
                    annotate(**{"nora.outcome": "held" if held else settled or "unavailable"})
                    if not held and settled != "closed":
                        failed(settled or "unavailable")
                    if settled == "parked":
                        agent.metrics.inc("nora_proactive_stimulus_parked_total")
        finally:
            clear_tag_id()

    async def _private_chat_shut(self, person: str) -> str | None:
        """Why nothing may be said in this private chat now; None when it may."""
        try:
            allowed = await self._recheck.private_chat_allowed(person)
        except Exception as error:  # noqa: BLE001 - an outage is waited out, and fails nothing
            log.warning("whether a private chat is allowed is unread (%s)", type(error).__name__)
            return "permission_unread"
        return None if allowed else "room_not_allowed"

    async def _mark_lost(self, authority: ActAuthority, count: int) -> int:
        """Store a lost-record marker the pass could not; return the count still unmarked."""
        if not count:
            return 0
        try:
            await self._agent.wait_for(
                self._acts.record_lost_tool(authority, count),
                timeout=self._agent.timeout_seconds,
            )
        except Exception:
            log.exception("Proactive lost-tool marker unavailable; settlement keeps the count")
            return count
        return 0

    def _authority(
        self, claim: ProactiveClaim, target: ConversationTarget | None, doctrine: str,
    ) -> ActAuthority:
        room = room_key(target.platform, target.conversation_id) if target is not None else None
        revs = self._agent.revisions()
        context = PassContext(
            claim.due.unit, room, target is not None and target.conversation_type == "dm",
            "proactive", "engagement", claim.pass_id, current_trace_id() or "",
            getattr(self._agent.runner, "model_id", "") if target is not None else "",
            revs.get("rev_code") or "", doctrine, revs.get("rev_skill") or "",
            revs.get("rev_config") or "", revs.get("rev_identity") or "",
            revs.get("rev_policy") or "",
        )
        return ActAuthority(context.unit, intention=claim.due.intention, room=room,
                            pass_context=context)

    async def _context(
        self, claim: ProactiveClaim, target: ConversationTarget, self_ids: frozenset[str],
    ) -> TagContext:
        room, agent = self._room, self._agent
        platform, room_id = target.platform, target.conversation_id
        scope = Scope(ScopeKind.ROOM, room_scope_id(platform, room_id))
        as_of_ms = int(self._clock().timestamp() * 1000)
        if platform == PORTAL:
            transcript = tuple(await room.records_of(target).recent(
                conversation_id=room_id, limit=agent.context_window, as_of_ms=as_of_ms))
            if room.media_join is not None:
                transcript = await room.media_join.enrich(
                    transcript, path="proactive", chat=(platform, room_id))
        else:
            transcript = await room.quote_window.recent_for_window(
                conversation_id=room_id, context_window=agent.context_window,
                platform=platform, stage="fire_context", as_of_ms=as_of_ms,
            )
        message = NormalizedMessage(
            platform, room_id, target.conversation_type, "", None, 0, "", {},
            admitted_unit=claim.due.unit,
        )
        presence = (await room.presence.read(platform=platform, conversation_id=room_id,
                                             direct=target.conversation_type == "dm")
                    if room.presence is not None else None)
        ctx = TagContext(
            claim.pass_id, message, None,
            await room.access.name_transcript(transcript, platform=platform, scope=scope),
            time.perf_counter(), room_members=await room.access.room_refs(platform, room_id),
            presence=presence,
        )
        return await turn.rehydrate_mentions(
            ctx=ctx, display_name=agent.display_name, access=room.access, self_ids=self_ids,
            metrics=agent.metrics, content_checks=agent.registry.content_checks,
        )

    async def _prepare_room_scope(
        self, claim: ProactiveClaim, ctx: TagContext, authority: ActAuthority,
        identity: PlatformIdentity,
    ) -> tuple[TagContext, Room, PassScope, _ReplyAdmission]:
        """Resolve room documents, live roster, reading scope and reply admission."""
        agent, room = self._agent, self._room
        target = ctx.message.target()
        platform, room_id = target.platform, target.conversation_id
        policy_room = room.policy.conversation(platform, room_id)
        grant = None
        if (room.documents is not None and policy_room is not None
                and policy_room.unit == claim.due.unit and room_id in policy_room.ids):
            grant = DocumentAuthority(
                claim.due.unit, frozenset((platform, cid) for cid in policy_room.ids),
                0, read_only=True,
            )
            ctx = replace(ctx, documents=await room.documents.read(
                platform=platform, conversation_id=room_id, person_id=grant,
            ))
        destination_room = Room(
            document_grant=grant, document_index=room.documents,
            platform=platform, conversation_id=room_id, access=room.access,
            roster_source=room.rosters.get(platform), tagger=None, self_ids=identity.aliases,
        )
        live = await self._sending.who_is_there(destination_room)
        scope = PassScope(
            ReadingRoom(platform, room_id, live=live),
            claim.due.unit, nora_name=agent.display_name,
        )
        if getattr(room.records, "delivery_acts", None) is None:
            raise RuntimeError("a due reply requires a durable act envelope")
        admission = _ReplyAdmission(
            self._recheck, self._acts, authority, target, self._clock, claim.due.occurrence,
            partial(self._sending.here, destination_room),
        )
        return ctx, destination_room, scope, admission

    async def _build_turn_prompt(
        self, *, claim: ProactiveClaim, ctx: TagContext, doctrine: Doctrine,
        adapter: PlatformAdapter, identity: PlatformIdentity, destination_room: Room,
        scope: PassScope, admission: _ReplyAdmission, ending: _Ending, now: datetime,
    ) -> tuple[deliver.DeliveryHandle, ToolSurface, str] | None:
        """Build delivery handle, tool surface and assembled prompt; None if held or gone."""
        agent, room = self._agent, self._room
        registry, message = agent.registry, ctx.message
        target = message.target()
        platform, room_id = target.platform, target.conversation_id
        records = room.records_of(target)
        handle = deliver.build(
            store=records, adapter=adapter, target=target, doctrine=doctrine,
            canary=agent.canary, tag_id=ctx.tag_id, nora_sender_id=identity.primary,
            conversation_id=room_id, budgets=registry.budgets(),
            terminal=registry.terminal_tools(), metrics=agent.metrics, audience=PROACTIVE,
            here=shown_room(ctx), param_names=registry.tool_param_names(),
            cacheable_tools=registry.cacheable_tools(), tool_call_log_store=agent.tool_call_log,
            reasoning_strip_store=agent.reasoning_strip, send_permitted=admission.allowed,
            composer=turn.outbound_composer(
                platform=platform, conversation_id=room_id, metrics=agent.metrics,
                access=room.access, rosters=room.rosters, preview_source=room.previews,
                content_checks=registry.content_checks,
            ),
            content_checks=registry.content_checks,
        )
        policy_room = room.policy.conversation(platform, room_id)
        # A promise a voice asked for is kept with no more than that request had.
        aloud = await self._claims.asked_aloud(claim.due)
        turn_registry = registry.for_talk() if aloud else registry
        surface = turn_registry.surface(
            store=records, conversation_id=room_id,
            conversation_type=message.conversation_type, persons=room.persons,
            deliverer=handle.deliverer, metrics=agent.metrics, room=destination_room,
            transcript=ctx.transcript, context_window=agent.context_window, fire_turn=True,
            location_trusted=bool(policy_room and policy_room.location), links=handle.links,
            supplied_unit=claim.due.unit, defer=agent.defer_tools, message=message,
            engagement=True, grant=call_request_tools() if aloud else None,
        )
        floor = engagement_floor(
            ctx, display_name=agent.display_name, tagger_name="", now=now,
            context_window=agent.context_window, catalogue=surface.prompt_catalogue,
            proactive_event=True, due=True,
        )
        assembled = await self._assembler.assemble(
            "proactive", ProactiveInput(
                claim.due.intention, eligible_at=claim.due.eligible_at, witness=claim.due.witness,
            ), floor, scope, now,
        )
        if not assembled.intention_visible:
            if assembled.witness_gone:  # A later item makes it due again.
                await record_pass_silence(reason=WITNESS_GONE)
                return None
            if assembled.status == "unavailable":
                raise LookupError("Due intention or trigger could not be read")
            log.info("Proactive occurrence held back: its room may not be shown it now")
            ending.held = True
            note_pass_end("held")
            return None
        seed_pass_shown(assembled.shown)
        return handle, surface, assembled.render()

    async def _record_turn_outcome(
        self, *, handle: deliver.DeliveryHandle, admission: _ReplyAdmission,
        platform: str, ok: bool, reason: str | None, trace: Any,
    ) -> None:
        """Record proactive delivery, silence or pass-end status after invocation."""
        await record_pass_failure(timed_out=trace.outcome == "timeout")
        if handle.deliverer.delivered:
            self._agent.metrics.inc("nora_proactive_spoke_total", platform=platform)
        elif (ok and reason not in deliver.BUDGET_STOP_REASONS and not admission.withheld
                and (not handle.deliverer.attempted
                     or handle.deliverer.last_outcome == STOPPED)):
            await record_pass_silence(reason=handle.deliverer.last_outcome or None)
            if not handle.deliverer.called:
                self._agent.metrics.inc("nora_proactive_silence_total", platform=platform)
        else:
            note_pass_end(
                (trace.outcome or "error") if not ok else
                reason if reason in deliver.BUDGET_STOP_REASONS else "held"
            )

    async def _turn(
        self, claim: ProactiveClaim, ctx: TagContext, authority: ActAuthority,
        doctrine: Doctrine, adapter: PlatformAdapter, identity: PlatformIdentity,
        ending: _Ending,
    ) -> None:
        agent = self._agent
        now = self._clock().astimezone()
        platform = ctx.message.platform
        ctx, destination_room, scope, admission = await self._prepare_room_scope(
            claim, ctx, authority, identity,
        )
        with act_pass(authority, self._acts) as active:
            active.woken_by = {"due": 1}
            note_context(ctx)
            if platform == PORTAL:
                note_prompt(ctx)
            try:
                built = await self._build_turn_prompt(
                    claim=claim, ctx=ctx, doctrine=doctrine, adapter=adapter,
                    identity=identity, destination_room=destination_room, scope=scope,
                    admission=admission, ending=ending, now=now,
                )
                if built is None:
                    return
                handle, surface, prompt = built
                ok, _, reason, _, trace = await invoke.run(
                    runner=agent.runner, doctrine=doctrine, tools=surface.tools, pre_fill=[],
                    guard=handle.guard, tool_call_log=handle.tool_call_log,
                    reasoning_watch=handle.reasoning_watch, tool_hooks=surface.hooks,
                    tag_message=prompt, limits=surface.limits(agent.limits),
                    ctx=ctx, timeout_seconds=agent.timeout_seconds, metrics=agent.metrics,
                    audience=PROACTIVE,
                )
                await self._record_turn_outcome(
                    handle=handle, admission=admission, platform=platform,
                    ok=ok, reason=reason, trace=trace,
                )
            finally:
                ending.held = ending.held or admission.held
                ending.lost = await record_pass_lost_tools()
