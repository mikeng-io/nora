"""Sequence normalized messages through ambient stages. Check room scope before storing so denied
rooms leave no record. A missing message indicates refusal or a failed write of the record."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Literal, get_args

from nora.access import IdentityAccess
from nora.domain.lineage import PORTAL
from nora.domain.models import EditedMessage, EditTarget, NormalizedMessage, PersonRef, Touch
from nora.domain.ports import (
    BlobStore,
    EngageDecision,
    EngagePolicy,
    MediaObjectStore,
    RecordStore,
    Transcriber,
)
from nora.domain.usage import usage_of_unit
from nora.ingest.comprehension import MediaComprehension
from nora.ingest.stickers import StickerReader
from nora.obs.tracing import TRACE_KIND, annotate, span
from nora.platform.registry import MediaSourceRegistry
from nora.policy import Policy

from .stages import edit_gate as edit_gate_stage
from .stages import edit_media as edit_media_stage
from .stages import edit_record as edit_record_stage
from .stages import edit_target as edit_target_stage
from .stages import external_files as external_files_stage
from .stages import gate as gate_stage
from .stages import identity as identity_stage
from .stages import media as media_stage
from .stages import quote_target as quote_target_stage
from .stages import record as record_stage
from .stages import scope as scope_stage
from .stages import touch as touch_stage

log = logging.getLogger("nora.ingest.pipeline")

# Derive outcome labels from a closed type so vocabulary stays aligned.
IngestOutcome = Literal[
    "scope_refused",        # the room is not allowlisted; nothing was recorded
    "audit_refused",        # the write of the record failed; the message was dropped
    "sender_not_allowed",   # recorded, and deliberately not answered
    "sender_unavailable",   # authority unreadable; durable admission stays pending
    "engaged",              # recorded, and handed to the engagement path
    "recorded",             # recorded, and that is all — the ambient majority
    # The EDIT path. An edit is not a message, so
    # it gets its own endings rather than borrowing `recorded`/`engaged`: a
    # rate of edits is a different question from a rate of messages.
    "edit_recorded",        # folded onto the message it edits
    "edit_engaged",         # folded, and it newly addresses her — a turn
    "edit_unchanged",       # text and mentions unchanged; no turn, no feed
    "edit_stale",           # older than the edit on record (a redelivery); nothing written
    "edit_orphaned",        # no original on record; dropped, whoever sent it
    "edit_refused",         # the original is hers, or its author is not the editor
    # REACTIONS and DELETES:
    # Record items attached to the message they touch, never messages, so
    # they get their own endings for the edit path's reason.
    "reaction_recorded",    # recorded beside the message it reacts to
    "reaction_orphaned",    # no message on record to attach it to; dropped
    "delete_recorded",      # recorded beside the message it deletes
    "delete_orphaned",      # no message on record to attach it to; dropped
    "delete_refused",       # an author-only delete naming someone else's message
    "link_step",            # a private step of a first account; code answered, nothing recorded
]

_OUTCOMES: frozenset[str] = frozenset(get_args(IngestOutcome))


def _usage_unit(message: NormalizedMessage) -> str | None:
    """Whose what reading its files takes is; nobody's for a private room."""
    return message.admitted_unit if message.conversation_type == "group" else None


def _outcome(metrics: Any, message: NormalizedMessage, value: IngestOutcome) -> None:
    """Count outcomes even when sampling drops ingest spans because they lack model calls."""
    if value not in _OUTCOMES:
        log.warning(
            "ingest outcome %r is not in the declared vocabulary %s — recording it "
            "anyway; add it to IngestOutcome",
            value, sorted(_OUTCOMES),
        )
    try:
        metrics.inc(
            "nora_ingest_outcomes_total",
            platform=message.platform,
            conversation_type=message.conversation_type,
            outcome=value,
        )
    except Exception:  # an observation must never stop an ingest
        log.debug("ingest outcome %r not counted", value, exc_info=True)
    annotate(**{"nora.outcome": value})


@dataclass(frozen=True)
class IngestResult:
    message: NormalizedMessage | None
    decision: EngageDecision | None
    # An audit failure must never retire as an intentional skip. Older callers leave the stage
    # empty.
    outcome: str = ""
    # Set when durable=True so the caller can persist follow-on obligations
    # (the stimulus runs as durable work instead of an inline await).
    row_id: int | None = None
    person: PersonRef | None = None
    # Retain admission-time absorption so deferred work can distinguish a policy change from an
    # originally excluded room.
    absorbed: bool = True
    # Refuse deferred writes after a unit change to avoid disclosing old content in a new unit.
    unit: str | None = None


class IngestPipeline:
    def __init__(
        self,
        *,
        record_store: RecordStore,
        policy: EngagePolicy,
        allowlist: Policy,
        access: IdentityAccess,
        metrics: Any,
        spawn: Callable[[Coroutine[Any, Any, None]], None],
        media_sources: MediaSourceRegistry | None = None,
        blobs: BlobStore | None = None,
        media_store: MediaObjectStore | None = None,
        stickers: StickerReader | None = None,
        transcriber: Transcriber | None = None,
        comprehension: MediaComprehension | None = None,
        language: str = "",
        link_step: Callable[[NormalizedMessage], Awaitable[bool]] | None = None,
    ) -> None:
        """None for media sources or blob storage leaves custody disabled. `link_step` says
        whether a private message was a step of a first account, which goes no further."""
        self._link_step = link_step
        self._record_store = record_store
        self._access = access
        self._policy = policy
        self._allowlist = allowlist
        self._metrics = metrics
        self._spawn = spawn
        self._media_sources = media_sources
        self._blobs = blobs
        self._media_store = media_store
        self._stickers = stickers
        self._transcriber = transcriber
        self._comprehension = comprehension
        self._language = language

    async def run(self, *, message: NormalizedMessage, tx_hook: Any = None,
                  durable: bool = False, waited: bool = False) -> IngestResult:
        """Accept normalized input so downstream stages never reparse the transport envelope.
        `waited` marks a message that already waited for access: it is not counted twice, and asks
        for access before it fetches and transcribes media, so an outage does not repeat it."""
        # Count attachments before custody so failures remain visible. Set sampling attributes at
        # span start because later changes cannot affect selection. Keep identifiers, names, bodies
        # and coordinates out of external traces.
        with span(
            "ingest",
            **{TRACE_KIND: "queue",
               "nora.platform": message.platform,
               # A private chat's id is somebody's number, a portal room's a person's id.
               **({} if message.conversation_type == "dm" or message.platform == PORTAL
                  else {"nora.conversation_id": message.conversation_id}),
               "nora.conversation_type": message.conversation_type,
               "nora.attachments": len(message.media)},
        ):
            return await self._run(message=message, tx_hook=tx_hook,
                                   durable=durable, waited=waited)

    async def withdrawn(self, message: NormalizedMessage, row_id: int | None) -> bool:
        """Whether a recorded message was deleted or forgotten since. A row not found is neither."""
        found = await self._record_store.find_edited(
            conversation_id=message.conversation_id, sender_id=message.sender_id,
            target=EditTarget(message_id=message.message_id, sent_ts=message.timestamp))
        return found is not None and found.id == row_id and found.hidden

    async def read_held(self, *, message: NormalizedMessage, person: PersonRef) -> None:
        """Read the files of a portal line, which was recorded with them already in custody; the
        same transcription and comprehension as `run` gives an arriving message. Never raises."""
        if not message.media:
            return
        try:
            with span("ingest.media", **{TRACE_KIND: "queue",
                                         "nora.platform": message.platform,
                                         "nora.attachments": len(message.media)}), usage_of_unit(
                    _usage_unit(message)):
                await media_stage.read_held(
                    message=message, blobs=self._blobs, media_store=self._media_store,
                    metrics=self._metrics, transcriber=self._transcriber,
                    comprehension=self._comprehension, person=person, language=self._language)
        except Exception as error:  # noqa: BLE001 — the turn is owed whatever its files hold
            log.warning("a portal line's files were not read (%s)", type(error).__name__)
            self._metrics.inc("nora_errors_total", stage="portal_files")

    async def _access_is_out(
        self, message: NormalizedMessage, person: PersonRef | None,
    ) -> bool:
        verdict = await self._access.permitted(
            platform=message.platform, conversation_id=message.conversation_id,
            person_id=person.person_id if person else None,
        )
        return verdict.must_wait

    async def _run(self, *, message: NormalizedMessage, tx_hook: Any = None,
                   durable: bool = False, waited: bool = False) -> IngestResult:
        """Keep every early return inside the root span for outcome reporting."""
        m = self._metrics
        # Messages and edits. A reaction or a delete is not a message: it is
        # counted on `nora_ingest_outcomes_total` (`reaction_*`, `delete_*`),
        # never here.
        if message.touch is None and not waited:
            m.inc("nora_messages_total", platform=message.platform)

        if self._link_step is not None and await self._link_step(message):
            _outcome(m, message, "link_step")
            return IngestResult(message=None, decision=None, outcome="link_step")

        # The ROOM gate, before anything is written: a conversation the
        # operator has not allowlisted is not recorded at all.
        with span("ingest.scope"):
            admitted = await scope_stage.run(
                message=message, policy=self._allowlist, metrics=m,
            )
        if not admitted:
            # Ends here, and ENDS VISIBLY: without the attribute an unallowlisted
            # room is a trace that simply stops, indistinguishable from a crash.
            _outcome(m, message, "scope_refused")
            return IngestResult(message=None, decision=None,
                                outcome="scope_refused")
        # Use the conversation's canonical absorption decision for ambient processing.
        room = self._allowlist.conversation(message.platform, message.conversation_id)
        absorbed = room is not None and room.absorbed
        message = dataclasses.replace(message, admitted_unit=room.unit if room else "")
        ambient = room is not None and room.ambient

        # Edits belong beside their existing target.
        if message.edit_of is not None:
            with span("ingest.edit_target"):
                found = await edit_target_stage.run(
                    message=message, target=message.edit_of, record_store=self._record_store,
                    access=self._access, metrics=m,
                )
            if found.ending is not None or found.original is None:
                _outcome(m, message, found.ending or "edit_orphaned")
                return IngestResult(message=None, decision=None,
                                    outcome=found.ending or "edit_orphaned")
            return await self._run_edit(
                message=found.message, original=found.original, tx_hook=tx_hook,
                durable=durable, waited=waited,
            )

        # A REACTION or a DELETE:
        # recorded beside the message it touches, never as a message, and
        # never a turn — a reaction is not an utterance, a delete says nothing.
        if message.touch is not None:
            return await self._run_touch(message=message, touch=message.touch)

        # Resolve once through the selected backend before the record INSERT.
        with span("ingest.identity"):
            person = await identity_stage.run(
                message=message, access=self._access, metrics=m
            )
        # Expose only a resolution flag to avoid placing person identifiers in traces.
        annotate(**{"nora.person_known": person is not None})
        if waited and await self._access_is_out(message, person):
            _outcome(m, message, "sender_unavailable")
            return IngestResult(message=None, decision=None, outcome="sender_unavailable")
        # Take custody before storing so the inserted message already carries durable attachment
        # handles.
        with span("ingest.media"), usage_of_unit(_usage_unit(message)):
            message = await media_stage.run(
                message=message, sources=self._media_sources, blobs=self._blobs,
                media_store=self._media_store, metrics=m,
                stickers=self._stickers, transcriber=self._transcriber,
                comprehension=self._comprehension,
                # `person` is resolved above and passed on untouched to the
                # spawned comprehension, which reads nothing from it. The
                # custody stage neither resolves identity nor reads it.
                person=person, language=self._language,
            )
        # Shared file links become handles in the record: pure, no network, on
        # every platform, and before the record so the refs land in the same
        # INSERT as the row.
        with span("ingest.external_files"):
            message = await external_files_stage.run(message=message)
        # A reply to an EDITED message quotes the revision's timestamp on
        # Signal; point it at the row the transcript holds before it is
        # written, so every reader resolves the parent against the transcript.
        with span("ingest.quote_target"):
            message = await quote_target_stage.run(
                message=message, record_store=self._record_store, metrics=m,
            )
        decision: EngageDecision | None = None
        if durable:
            # Commit the decision with the row so a retry can resume the handoff.
            decision = await self._decide(message=message, person=person, ambient=ambient, m=m)
            if decision.reason == "sender_unavailable":
                return IngestResult(message=None, decision=decision,
                                    outcome="sender_unavailable")
        with span("ingest.audit"):
            row_id = await record_stage.run(
                message=message, record_store=self._record_store, metrics=m, person=person,
                tx_hook=tx_hook, absorbed=absorbed, decision=decision,
                unit=room.unit if room is not None else None,
            )
        if row_id is None:
            _outcome(m, message, "audit_refused")
            return IngestResult(message=None, decision=None,
                                outcome="audit_refused")
        if not durable:
            decision = await self._decide(message=message, person=person, ambient=ambient, m=m)
        if decision is None:
            raise AssertionError("gate did not run before the outcome")
        return IngestResult(message=message, decision=decision,
                            outcome=("sender_unavailable" if decision.reason == "sender_unavailable"
                                     else "engaged" if decision.engage else "recorded"),
                            row_id=row_id, person=person, absorbed=absorbed,
                            unit=room.unit if room is not None else None)

    async def _decide(
        self, *, message: NormalizedMessage, person: PersonRef | None,
        ambient: bool, m: Any,
    ) -> EngageDecision:
        """Decide once before durable audit or after inline audit, including sender checks."""
        with span("ingest.gate"):
            decision = await gate_stage.run(
                message=message, policy=self._policy, metrics=m
            )
        # Record the gate answer separately because sender policy can replace it.
        annotate(**{"nora.engage_reason": decision.reason})

        # The SENDER gate. Only consulted once something would actually be
        # answered, so an unrecognised sender in an allowed room is still
        # audited — which is what `nora persons pending` reads.
        verdict = (
            await self._access.permitted(
                platform=message.platform,
                conversation_id=message.conversation_id,
                person_id=person.person_id if person else None,
            )
            if decision.engage
            else None
        )
        if verdict is not None and not verdict.allowed:
            unavailable = verdict.must_wait
            m.inc("nora_denied_senders_total", platform=message.platform)
            log.warning(
                "tagged by a sender who is not allowed in this conversation "
                "(platform=%s person=%s verdict=%s) — not answered",
                message.platform,
                person.person_id if person else "<unmapped>",
                verdict.verdict.value,
            )
            reason: IngestOutcome = "sender_unavailable" if unavailable else "sender_not_allowed"
            decision = EngageDecision(engage=False, reason=reason)
            _outcome(m, message, reason)
        else:
            # The ambient majority ends `recorded`, so a message that passed
            # cleanly still says how it ended.
            _outcome(m, message, "engaged" if decision.engage else "recorded")
        return dataclasses.replace(
            decision, ambient=ambient and decision.reason == "no_trigger",
        )

    async def _decide_edit(
        self, *, message: NormalizedMessage, original: EditedMessage,
        person: PersonRef | None, m: Any,
    ) -> EngageDecision:
        with span("ingest.gate"):
            decision = await edit_gate_stage.run(
                message=message, previous=original, policy=self._policy, metrics=m,
            )
        annotate(**{"nora.engage_reason": decision.reason})
        if decision.engage:
            verdict = await self._access.permitted(
                platform=message.platform,
                conversation_id=message.conversation_id,
                person_id=person.person_id if person else None,
            )
            if not verdict.allowed:
                m.inc("nora_denied_senders_total", platform=message.platform)
                decision = EngageDecision(
                    engage=False,
                    reason=(
                        "sender_unavailable"
                        if verdict.must_wait
                        else "sender_not_allowed"
                    ),
                )
        return decision

    async def _run_edit(
        self, *, message: NormalizedMessage, original: EditedMessage,
        tx_hook: Any = None, durable: bool = False, waited: bool = False,
    ) -> IngestResult:
        """Answer newly addressed edits on the original handle without counting a new message."""
        m = self._metrics
        with span("ingest.identity"):
            try:
                person = await identity_stage.run(
                    message=message, access=self._access, metrics=m
                )
            except Exception as exc:
                if not durable:
                    raise
                # The type only: a database error's text can name the sender.
                log.error("edit sender lookup failed; the edit waits: %s", type(exc).__name__)
                m.inc("nora_errors_total", stage="edit_identity", platform=message.platform)
                _outcome(m, message, "sender_unavailable")
                return IngestResult(message=None, decision=None, outcome="sender_unavailable")
        annotate(**{"nora.person_known": person is not None})
        if waited and await self._access_is_out(message, person):
            _outcome(m, message, "sender_unavailable")
            return IngestResult(message=None, decision=None, outcome="sender_unavailable")

        async def _custody(msg: NormalizedMessage) -> NormalizedMessage:
            return await media_stage.run(
                message=msg, sources=self._media_sources, blobs=self._blobs,
                media_store=self._media_store, metrics=m,
                stickers=self._stickers, transcriber=self._transcriber,
                comprehension=self._comprehension,
                person=person, language=self._language,
            )

        with span("ingest.media"), usage_of_unit(_usage_unit(message)):
            message = await edit_media_stage.run(
                message=message, original=original, custody=_custody,
            )
        decision: EngageDecision | None = None
        if durable:
            decision = await self._decide_edit(
                message=message, original=original, person=person, m=m,
            )
            if decision.reason == "sender_unavailable":
                _outcome(m, message, "sender_unavailable")
                return IngestResult(
                    message=None, decision=decision, outcome="sender_unavailable",
                )
        answered_as = dataclasses.replace(
            message, timestamp=original.ts,
            message_id=original.platform_message_id,
        )
        with span("ingest.edit_record"):
            recorded = await edit_record_stage.run(
                message=message, original=original, record_store=self._record_store, metrics=m,
                tx_hook=tx_hook if durable else None,
                answered_as=answered_as, decision=decision,
            )
        if recorded != "recorded":
            ending: IngestOutcome = (
                "edit_unchanged" if recorded == "recorded_unchanged" else recorded
            )
            _outcome(m, message, ending)
            return IngestResult(message=None, decision=None, outcome=ending)
        if not durable:
            decision = await self._decide_edit(
                message=message, original=original, person=person, m=m,
            )
        if decision is None:
            raise AssertionError("edit gate did not run before the outcome")
        outcome: IngestOutcome = (
            "sender_unavailable" if decision.reason == "sender_unavailable"
            else "edit_engaged" if decision.engage else "edit_recorded"
        )
        _outcome(m, message, outcome)
        return IngestResult(message=answered_as, decision=decision, outcome=outcome)

    async def _run_touch(self, *, message: NormalizedMessage, touch: Touch) -> IngestResult:
        """Record reactions and withdrawals beside their targets without opening a turn."""
        m = self._metrics
        with span("ingest.touch"):
            done = await touch_stage.run(
                message=message, touch=touch, record_store=self._record_store,
                access=self._access, metrics=m,
            )
        _outcome(m, message, done.ending)
        return IngestResult(message=None, decision=None, outcome=done.ending)
