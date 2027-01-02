"""Assemble one tag's context. Unknown senders have tagger=None. Count failed transcript reads and
continue with an empty window so a missing history cannot silence the reply."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from nora.access import IdentityAccess
from nora.agent.clearance import Readers
from nora.agent.lineage import (
    LineagePolicy,
)
from nora.agent.room import Room
from nora.domain.asked_about import (
    AboutNamesPartlyReadError,
    AboutReads,
    AboutReference,
    AskedAbout,
    read_about,
)
from nora.domain.clearance import Clearance
from nora.domain.computer_context import ComputerView
from nora.domain.documents_context import DocumentsView
from nora.domain.engagement import QUIET_LOOK
from nora.domain.identity import sender_handle
from nora.domain.lineage import PORTAL, RenderRoom
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.media_join import MediaJoin
from nora.domain.models import (
    DeliveryStatus,
    NormalizedMessage,
    PersonRef,
    TagContext,
    TranscriptRow,
)
from nora.domain.observation_render import (
    SourceEvent,
    TargetContext,
    coverage_label,
    object_handle,
    observation_summary,
    revision_label,
    target_context,
)
from nora.domain.observations import SourceScope
from nora.domain.ports import (
    EngagementRequest,
    RecordStore,
    RosterSource,
)
from nora.domain.quote_window import QuoteWindow
from nora.domain.self_presence import Presence
from nora.domain.subagents_context import SubagentsView
from nora.domain.values import now_utc
from nora.engagement.computer_context import ComputerContextReader
from nora.engagement.documents_context import DocumentsContextReader
from nora.engagement.portal_records import portal_owners, with_card
from nora.engagement.self_presence import PresenceReader
from nora.engagement.subagents_context import SubagentsContextReader
from nora.obs.tracing import traced_read
from nora.persons import Persons
from nora.policy import Policy

log = logging.getLogger(__name__)

#: The bounded head page used when resolving transcript event targets.
_SOURCE_OBJECT_MAX = 12

#: Distinct affected messages one assembly resolves — one batched Record
#: read, so the bound is on distinct targets, not on event count. A target
#: past the cap shows `target_unresolved`, not a scan.
_OBSERVATION_TARGET_MAX = 8


def _trigger_once(
    rows: tuple[TranscriptRow, ...], msg: NormalizedMessage,
) -> tuple[TranscriptRow, ...]:
    """Keep the newest row of the trigger, which a replay stores again beside its original."""
    # Replay only. A transcript row carries no platform id, so sender and timestamp identify it.
    same = [row.id for row in rows
            if not row.is_nora and row.sender_id == msg.sender_id and row.ts == msg.timestamp]
    if len(same) < 2:
        return rows
    newest = max(same)
    return tuple(row for row in rows if row.id == newest or row.id not in same)


class TranscriptInjection:
    """Satisfies `nora.domain.ports.ContextAssembler`."""

    def __init__(
        self,
        *,
        record_store: RecordStore,
        persons: Persons,
        context_window: int,
        prompt_window: int | None = None,
        metrics: Any,
        quote_window: QuoteWindow | None = None,
        ai_peer: str = "",
        display_name: str = "",
        policy: Policy | None = None,

        media_join: MediaJoin | None = None,
        presence: PresenceReader | None = None,
        lineage: LineagePolicy | None = None,
        computer: ComputerContextReader | None = None,
        documents: DocumentsContextReader | None = None,
        subagents: SubagentsContextReader | None = None,
        zone: ZoneInfo, clock: Callable[[], datetime] | None = None,
        as_of: Callable[[], datetime] | None = None,
        rosters: Mapping[str, RosterSource] | None = None,
        self_ids: Set[str] = frozenset(),
        observations: Any = None, access: Any = None, portal_lines: Any = None,
        asked_about: AboutReads | None = None,
    ) -> None:
        self._portal_lines, self._zone = portal_lines, zone
        # What portal messages were asked about. `None` leaves every reference unavailable.
        self._about = asked_about
        self._rosters = rosters or {}
        self._self_ids = self_ids
        # The typed platform-observation Record (`ObservationStore`): the
        # room's source events for the transcript window and heads for
        # resolving their poll labels and affected messages.
        self._observations = observations
        self._record_store = record_store
        # The graph's one clock (`build_dependencies`' `clock`), so a harness
        # at a fixed instant ranks and dates the pre-fetch at that instant.
        # `None` is the wall clock.
        self._clock = clock or now_utc
        # A past-time subject's clock stops the history read at the turn's instant and shows a
        # replayed trigger once, since its database holds later rows and the recorded original.
        # Production passes `None` and reads exactly as before.
        self._as_of = as_of
        self._access = access or IdentityAccess.for_files(persons, policy)
        self._context_window = context_window
        # `None` renders everything that was read (every harness that predates
        # `[store] prompt_window`); a number renders at most that many rows,
        # never reaching back less far than the quoted parent.
        self._prompt_window = prompt_window
        self._quote_window = quote_window
        self._metrics = metrics
        self._ai_peer = ai_peer
        self._display_name = display_name
        self._policy = policy
        self._persons = persons
        # Join media objects because stored bodies contain placeholders. None keeps the stored text.
        self._media_join = media_join
        # WHERE SHE IS: the room, the unit's other rooms with live transport
        # state, her handles. `None` is a harness with no reader, and the
        # prefill then renders the network alone.
        self._presence_reader = presence
        # None disables lineage when a harness has no room identity.
        self._lineage = lineage
        # `<computer>`. `None` while `[computer]` is off; the reader itself
        # gates each room and never raises, so it is safe inside the gather.
        self._computer_reader = computer
        # `<documents>`. `None` while `[documents]` is off; the reader never
        # raises, so it is safe inside the gather.
        self._documents_reader = documents
        # `<subagents>`. `None` while `[subagent]` is off; the reader never
        # raises, so it is safe inside the gather. Tag path only: the fire path
        # holds no such reader.
        self._subagents_reader = subagents

    @staticmethod
    def _room_scope(msg: NormalizedMessage) -> Scope:
        """The message's trusted room scope."""
        return Scope(ScopeKind.ROOM, room_scope_id(msg.platform, msg.conversation_id))

    async def assemble(self, *, request: EngagementRequest) -> TagContext:
        msg = request.message
        # Resolved BEFORE the gather because reads in it are keyed on it.
        ref = await self._access.resolve_ref(
            msg.platform, msg.sender_id, scope=self._room_scope(msg))
        # Who spoke last before a quiet look asked for nothing: it may show what is open to all.
        asker = None if request.occasion == QUIET_LOOK else ref

        reads, quoted, asked_about = await asyncio.gather(asyncio.gather(
            self._recent(msg), self._presence(msg), self._computer(msg),
            self._documents(msg, asker), self._subagents(msg, asker), self._observation_reads(msg),
        ), self._portal_quoted(msg), self._asked_about(msg, asker))
        transcript, presence, computer, documents, subagents, observations = reads
        if self._as_of is not None:
            transcript = _trigger_once(transcript, msg)
        transcript = await self._access.name_transcript(
            transcript, platform=msg.platform, scope=self._room_scope(msg))
        if self._media_join is not None:
            transcript = await traced_read(
                "media_join", "enrich", self._media_join.enrich(
                    transcript, path="tag", chat=(msg.platform, msg.conversation_id)),
            )

        shown = await self._with_abouts(self._shown(transcript, msg), msg, asker)
        events, failed, more = observations
        return TagContext(
            tag_id=request.tag_id, message=msg, tagger=ref, transcript=shown,
            lookup_transcript=tuple(transcript) if len(shown) < len(transcript) else (),
            started_at=time.perf_counter(), presence=presence,
            computer=computer, documents=documents, subagents=subagents,
            source_events=events, source_reads_failed=failed, source_events_more=more,
            room_members=await self._room_members(msg), quoted=quoted,
            asked_about=asked_about, words=request.words,
        )

    async def _room_members(self, msg: NormalizedMessage) -> tuple[PersonRef, ...]:
        """List explicit policy members only because open rooms do not enumerate people."""
        if self._policy is None and self._access.is_file_backend:
            return ()
        return await self._access.room_refs(msg.platform, msg.conversation_id)

    def _obs_actor_name(
        self, platform: str, actor: str | None, *, known: bool = True
    ) -> str | None:
        """The name a sync summary renders."""
        return self._access.account_person(platform, actor) if actor and known else None

    def _shown(
        self, read: Sequence[TranscriptRow], msg: NormalizedMessage,
    ) -> tuple[TranscriptRow, ...]:
        """Extend the newest prompt window only to include a quoted parent."""
        rows = tuple(read)
        if self._prompt_window is None or len(rows) <= self._prompt_window:
            return rows
        start = len(rows) - self._prompt_window
        # A portal message's line is carried beside the transcript: the window keeps its rows.
        if msg.quote is not None and msg.quote.row_id is None:
            parent = next(
                (i for i, row in enumerate(rows) if row.ts == msg.quote.quoted_ts),
                None,
            )
            if parent is not None:
                start = min(start, parent)
        return rows[start:]

    async def _clearance(
        self, msg: NormalizedMessage, stage: str,
    ) -> tuple[RenderRoom, Clearance] | None:
        """The place, and what whoever is here now may be shown; None where nobody can tell."""
        if self._lineage is None:
            return None
        try:
            live = (await Room(
                platform=msg.platform, conversation_id=msg.conversation_id,
                roster_source=self._rosters.get(msg.platform), persons=self._persons,
                access=self._access, self_ids=self._self_ids,
            ).scope()).live()
            return await Readers(self._access, self._lineage).clearance_for(
                msg.platform, msg.conversation_id, live)
        except Exception as error:  # noqa: BLE001 — the type alone: a message can name a person
            log.warning("%s: who may know of it was not read (%s)", stage, type(error).__name__)
            self._metrics.inc("nora_errors_total", stage=stage, platform=msg.platform)
            return None

    async def _computer(self, msg: NormalizedMessage) -> ComputerView | None:
        """Her computer work that whoever is here now may know of; None without any."""
        if self._computer_reader is None:
            return None
        if (found := await self._clearance(msg, "computer_context")) is None:
            return None
        place, clearance = found
        return await traced_read("computer", "read", self._computer_reader.read(
            platform=msg.platform, conversation_id=msg.conversation_id,
            conversation_type=msg.conversation_type, clearance=clearance,
            unit=place.room.unit if place.room is not None else "",
        ))

    async def _documents(
        self, msg: NormalizedMessage, ref: PersonRef | None,
    ) -> DocumentsView | None:
        """Include only documents the tagger may read, or None when unavailable or empty."""
        if self._documents_reader is None:
            return None
        return await traced_read("documents", "read", self._documents_reader.read(
            platform=msg.platform, conversation_id=msg.conversation_id,
            person_id=ref.person_id if ref is not None else None,
        ))

    async def _subagents(
        self, msg: NormalizedMessage, ref: PersonRef | None,
    ) -> SubagentsView | None:
        """The room's jobs that whoever is here now may know of; None without any."""
        if self._subagents_reader is None:
            return None
        if (found := await self._clearance(msg, "subagents_context")) is None:
            return None
        return await traced_read("subagents", "read", self._subagents_reader.read(
            platform=msg.platform, conversation_id=msg.conversation_id,
            person_id=ref.person_id if ref is not None else None, clearance=found[1],
        ))

    async def _presence(self, msg: NormalizedMessage) -> Presence | None:
        """Read at turn start without letting presence failures abort the reply."""
        if self._presence_reader is None:
            return None
        try:
            return await traced_read(
                "presence", "read", self._presence_reader.read(
                    platform=msg.platform, conversation_id=msg.conversation_id,
                    direct=msg.conversation_type == "dm",
                ),
            )
        except Exception:
            log.exception("presence read failed; continuing with the network alone")
            self._metrics.inc("nora_errors_total", stage="presence", platform=msg.platform)
            return None

    async def _recent(self, msg: NormalizedMessage) -> tuple[TranscriptRow, ...]:
        """Fall back to an empty window so a history outage cannot silence the reply."""
        as_of_ms = (None if self._as_of is None
                    else int(self._as_of().timestamp() * 1000))
        if msg.platform == PORTAL:
            return await self._portal_recent(msg, as_of_ms)
        if self._quote_window is not None:
            return await traced_read(
                "record", "recent", self._quote_window.recent_for_quote(
                    conversation_id=msg.conversation_id,
                    context_window=self._context_window,
                    quote=msg.quote, platform=msg.platform, stage="context",
                    as_of_ms=as_of_ms,
                ),
            )
        try:
            return tuple(await traced_read(
                "record", "recent", self._record_store.recent(
                    conversation_id=msg.conversation_id,
                    limit=self._context_window, as_of_ms=as_of_ms,
                ),
            ))
        except Exception:
            log.exception("context collection failed; continuing with an empty transcript")
            self._metrics.inc("nora_errors_total", stage="context", platform=msg.platform)
            return ()

    async def _portal_recent(
        self, msg: NormalizedMessage, as_of_ms: int | None,
    ) -> tuple[TranscriptRow, ...]:
        """Its person's portal lines, under any of their ids; no other room's, whatever its id."""
        try:
            owners, now_ms = await self._portal_owners(msg, as_of_ms)
            hits, _, _ = await traced_read("record", "portal", self._portal_lines.direct_rows(
                owners, portal=True, end_ms=now_ms + 1, as_of_ms=now_ms,
                limit=self._context_window,
            ))
        except Exception as error:  # noqa: BLE001 — the type alone: a message can name the person
            log.warning("portal room read failed (%s); continuing with an empty transcript",
                        type(error).__name__)
            self._metrics.inc("nora_errors_total", stage="context", platform=msg.platform)
            return ()
        return tuple(with_card(hit.row) for hit in hits)

    async def _portal_owners(
        self, msg: NormalizedMessage, as_of_ms: int | None,
    ) -> tuple[frozenset[str], int]:
        """The portal room's person under every id of theirs, and the instant of its reads."""
        if self._portal_lines is None:
            raise LookupError("portal lines unwired")
        owners = await portal_owners(self._access, msg.conversation_id)
        return owners, as_of_ms if as_of_ms is not None else int(time.time() * 1000)

    async def _portal_quoted(self, msg: NormalizedMessage) -> TranscriptRow | None:
        """Her line a portal message answers, read again by row id; None when gone or unread."""
        if msg.platform != PORTAL or msg.quote is None or msg.quote.row_id is None:
            return None
        as_of_ms = None if self._as_of is None else int(self._as_of().timestamp() * 1000)
        row_id = msg.quote.row_id

        async def _read() -> Any:
            try:
                owners, now_ms = await self._portal_owners(msg, as_of_ms)
                return await self._portal_lines.direct_lines(
                    owners, frozenset({row_id}), as_of_ms=now_ms)
            except Exception as error:  # noqa: BLE001 — a span records the message, which can name the person
                log.warning("portal quoted line read failed (%s)", type(error).__name__)
                raise LookupError(type(error).__name__) from None

        try:
            hits = await traced_read("record", "portal_quoted", _read())
        except LookupError:
            self._metrics.inc("nora_errors_total", stage="context", platform=msg.platform)
            return None
        return next((hit.row for hit in hits if hit.row.id == row_id
                     and hit.row.body and hit.row.is_nora and not hit.deleted
                     and hit.row.delivery_status is DeliveryStatus.SENT), None)

    async def _asked_about(
        self, msg: NormalizedMessage, ref: PersonRef | None,
    ) -> AskedAbout | None:
        """What a portal message was asked about now, or why it is not shown; None for nothing."""
        about = msg.about
        if msg.platform != PORTAL or about is None:
            return None
        # A replay has none: what they could see then cannot be asked any more.
        if ref is None or self._as_of is not None:
            return AskedAbout(missing="unread")

        async def _read() -> AskedAbout | None:
            try:
                if self._about is None:
                    raise LookupError("unwired")
                return await self._about.read(ref.person_id, msg.conversation_id, about)
            except Exception as error:  # noqa: BLE001 — a span records the message, which can name the person
                log.warning("asked-about read failed (%s)", type(error).__name__)
                raise LookupError(type(error).__name__) from None

        try:
            found = await traced_read("asked_about", "read", _read())
        except LookupError:
            self._metrics.inc("nora_errors_total", stage="context", platform=msg.platform)
            return AskedAbout(missing="unread")
        return found or AskedAbout(missing="not_shown")

    async def _with_abouts(
        self, rows: tuple[TranscriptRow, ...], msg: NormalizedMessage, ref: PersonRef | None,
    ) -> tuple[TranscriptRow, ...]:
        """Each earlier portal line with its reference's kind, and its name if the room shows it."""
        refs = {row.id: about for row in rows if msg.platform == PORTAL and not row.is_nora
                and row.ts != msg.timestamp and (about := read_about(row.raw_json)) is not None}
        if not refs:
            return rows
        names: Mapping[AboutReference, str] = {}
        if self._about is not None and ref is not None and self._as_of is None:
            try:
                names = await self._about.names(
                    ref.person_id, frozenset(refs.values()), msg.conversation_id)
            except Exception as error:  # noqa: BLE001 — the type alone: a message can name the person
                if isinstance(error, AboutNamesPartlyReadError):
                    names = error.found
                log.warning("asked-about names failed (%s)",
                            type(error.__cause__ or error).__name__)
                self._metrics.inc("nora_errors_total", stage="context", platform=msg.platform)
        return tuple(
            row if (about := refs.get(row.id)) is None else replace(row, about=": ".join(
                filter(None, (about.kind, names.get(about)))))
            for row in rows)

    async def _observation_reads(
        self, msg: NormalizedMessage,
    ) -> tuple[tuple[SourceEvent, ...], bool, int]:
        """Recent source events, read failure, and the overflow count for this room."""
        if self._observations is None:
            return (), False, 0
        scope = SourceScope(platform=msg.platform, account_key="",
                            conversation_id=msg.conversation_id)
        limit = self._prompt_window or self._context_window
        try:
            # Read one extra event to detect overflow. Heads resolve poll labels.
            rows, heads = await asyncio.gather(
                traced_read(
                    "observations", "recent",
                    self._observations.recent(scope=scope, limit=limit + 1)),
                traced_read(
                    "observations", "heads",
                    self._observations.heads(scope=scope, limit=64)),
            )
        except Exception:
            log.exception("observation reads failed; continuing without them")
            self._metrics.inc(
                "nora_errors_total", stage="observations", platform=msg.platform)
            return (), True, 0

        # A vote's option ref resolves to the definition's label through
        # the object's OWN head (matched on ref + its account/thread —
        # two accounts' same-named polls never lend each other labels).
        poll_heads = {(h.object_ref, h.account_key, h.thread): h
                      for h in heads if h.kind == "poll"}

        def option_label(r: Any, ref: str) -> str | None:
            h = poll_heads.get((
                r.observation.object_ref, r.observation.scope.account_key,
                r.observation.scope.thread))
            entry = (h.state.get("options") or {}).get(ref) if h else None
            return (entry or {}).get("label")

        events = tuple(
            SourceEvent(
                ref=f"platform_observation:{r.id}",
                kind=r.observation.object_kind, operation=r.observation.operation,
                at_ms=(r.observation.occurred_ms
                       if r.observation.occurred_ms is not None
                       else r.observation.received_ms),
                time_quality=r.observation.time_quality,
                actor=self._obs_actor_name(
                    r.observation.scope.platform, r.observation.actor_id,
                    known=r.observation.actor_status == "known"),
                actor_status=r.observation.actor_status,
                handle=object_handle(
                    r.observation.object_kind, r.observation.object_ref,
                    account_key=r.observation.scope.account_key,
                    thread=r.observation.scope.thread),
                summary=observation_summary(
                    r.observation, zone=self._zone,
                    name_of=lambda ref, o=r.observation: self._obs_actor_name(
                        o.scope.platform, ref),
                    option_label=lambda ref, r=r: option_label(r, ref)),
                target_message_id=r.target_message_id,
                delivered_message_id=r.delivered_message_id,
                received_ms=r.observation.received_ms,
                revision=revision_label(
                    r.observation.source_position,
                    r.observation.revision_scope),
                coverage=coverage_label(r.observation.coverage),
            )
            for r in rows[:limit]
        )
        # Preserve the recency bound for resolving event targets.
        heads = [h for h in heads if h.applied > 0]
        shown = heads[: _SOURCE_OBJECT_MAX]
        # Resolve event and head targets in two bounded reads within the room boundary.
        targets = await self._observation_targets(
            msg, scope, rows[:limit], [h.head_id for h in shown])
        events = tuple(
            replace(e, target=targets.get(e.target_message_id)
                    if e.target_message_id is not None else None)
            for e in events)
        return events, False, max(0, len(rows) - len(events))

    async def _observation_targets(
        self, msg: NormalizedMessage, scope: SourceScope,
        rows: Sequence[Any], head_ids: Sequence[int],
    ) -> dict[int, TargetContext]:
        """Key affected messages by ID using two bounded room-scoped reads."""
        try:
            head_rows = (
                await traced_read(
                    "observations", "targets",
                    self._observations.by_ids(
                        scope=scope, ids=tuple(head_ids)))
                if head_ids else ())
            wanted = {r.target_message_id for r in rows}
            wanted.update(r.target_message_id for r in head_rows)
            wanted.discard(None)
            if self._quote_window is not None:
                wanted -= await self._quote_window.closed(msg.platform, msg.conversation_id)
            if not wanted:
                return {}
            found, gone = await traced_read(
                "record", "targets",
                self._record_store.by_ids(
                    platform=msg.platform, conversation_id=msg.conversation_id,
                    ids=tuple(sorted(wanted))[:_OBSERVATION_TARGET_MAX]))
            named = await self._access.name_transcript(
                list(found.values()), platform=msg.platform,
                scope=self._room_scope(msg))
            return {
                mid: target_context(
                    row, deleted=mid in gone,
                    author="nora" if row.is_nora else row.person_id or sender_handle(row.sender_id))
                for mid, row in zip(found, named, strict=True)
            }
        except Exception:
            log.exception(
                "observation target read failed; continuing without it")
            self._metrics.inc(
                "nora_errors_total", stage="observations",
                platform=msg.platform)
            return {}
