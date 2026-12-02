"""Stage: stimulus — append one stimulus per recorded person-authored item.

**Per item, code appends one row to the unit's `stimulus` table with its cues,
and nothing else: no model**. It runs after the Record write it
raises a stimulus for — a message's audit row, an edit's `message_edit` row,
a reaction's or a delete's — so every stimulus names an item that exists
(`ref`).

**Nora's own items raise no stimulus** (the echo rule).
Her sends never pass through ingest (the parsers drop them, R-12), so this is
the second line and it is checked HERE, not assumed from upstream: an item
whose sender is one of her ids, or whose platform names no sender and whose
target is hers (an Instagram unsend or a Discord delete of her message), is
skipped.

**A person's reply to her message inside `reply_quiet_seconds` is recorded
and marked `waits`**: it is a real stimulus, consumed by the next wake
like any other, but it never starts one by itself. Two things count as a
reply here: a message whose quote names her, and a reaction on her message;
the window is measured from her message's time.

**Inline, bounded, never load-bearing.** One INSERT, like the audit write
before it, under `timeout_seconds`. Any failure in the stage — the write, a
cue pattern, a policy read — is logged and counted
(`nora_errors_total{stage="stimulus"}`) and ingest carries on: the item is
already Record, and a missing stimulus costs lateness (the next item's wake
covers the room), never the message. The Cognition session's wake evaluator is the consumer.

**Off unless `[cognition] enabled` is on.** `None` wiring — the default and
every offline/eval composition — makes the stage inert.

One public entry point: `run(...)`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Set
from dataclasses import dataclass
from typing import Any

from opentelemetry.metrics import get_meter

from nora.domain.cues import cues_of
from nora.domain.models import EditedMessage, NormalizedMessage
from nora.domain.ports import StimulusStore
from nora.domain.stimuli import MessageItem, NewStimulus
from nora.obs.logging import STAGE_UNAVAILABLE

INGEST_STIMULUS = get_meter(__name__).create_counter("nora.ingest.stimulus")


log = logging.getLogger("nora.ingest.stimulus")

#: The table each item kind lives in, which `ref` names it by. An edit names
#: the message it edits: `message_edit` rows are folded onto their message and
#: the edit's own time rides `at_ms`.
_REF_TABLE: dict[str, str] = {
    "message": "messages",
    "edit": "messages",
    "reaction": "message_reaction",
    "delete": "message_delete",
}


@dataclass(frozen=True)
class Wiring:
    """Everything the stage needs, present or absent as one object.

    `unit_of` is the SAME policy read every other unit-keyed writer makes
    (`policy.toml` `[[conversations]] unit`); `self_ids` is
    `AdapterRegistry.self_aliases()`, every id Nora answers to."""

    store: StimulusStore
    unit_of: Callable[[str, str], str | None]
    self_ids: Set[str]
    reply_quiet_seconds: float
    timeout_seconds: float = 2.0
    clock: Callable[[], float] = time.time


def _authored_by_nora(
    message: NormalizedMessage, target: EditedMessage | None, self_ids: Set[str],
) -> bool:
    if message.sender_id and message.sender_id in self_ids:
        return True
    return not message.sender_id and target is not None and target.is_nora


def _answers_nora_at(
    message: NormalizedMessage, item: MessageItem, target: EditedMessage | None,
    self_ids: Set[str],
) -> int | None:
    """The time of Nora's message this item answers, or None."""
    if item == "message" and message.quote is not None:
        if message.quote.author_id in self_ids and message.quote.quoted_ts > 0:
            return message.quote.quoted_ts
        return None
    if item == "reaction" and target is not None and target.is_nora:
        return target.ts
    return None


async def run(
    *,
    message: NormalizedMessage,
    item: MessageItem,
    row_id: int,
    person_id: str | None,
    wiring: Wiring,
    metrics: Any,
    target: EditedMessage | None = None,
) -> int | None:
    """Append the item's stimulus; return its id, or None when none was
    written (Nora's own item, a room with no unit, or a failed write).

    `row_id` is the id of the Record row the item was written as, or of the
    message an edit edits; `target` is the message a reaction, a delete or an
    edit touches."""
    # The WHOLE body is guarded, not only the write: a cue pattern, a policy
    # read or a malformed quote that raises here would otherwise propagate
    # into the pipeline and stop the memory feed and the gate for a message
    # that is already recorded. A stimulus is never worth a lost turn.
    try:
        sid, _reason = await _append(
            message=message, item=item, row_id=row_id, person_id=person_id,
            wiring=wiring, metrics=metrics, target=target,
        )
        return sid
    except Exception:
        log.exception("stimulus stage failed; the item is recorded, its stimulus is not")
        STAGE_UNAVAILABLE.add(1, {"stage": 'stimulus', "platform": message.platform})
        return None


async def run_typed(
    *,
    message: NormalizedMessage,
    item: MessageItem,
    row_id: int,
    person_id: str | None,
    wiring: Wiring,
    metrics: Any,
    target: EditedMessage | None = None,
    recorded_at_ms: int | None = None,
    dedupe: bool = False,
) -> tuple[str, int | None, str | None]:
    """`run` with a typed answer for a durable caller: `(outcome, sid, reason)`
    — `("written", sid, None)` when a row now exists (a `dedupe` hit returns
    the row already on record, so a retried obligation can never double the
    stimulus), `("skipped", None, reason)` for a legitimate non-effect,
    `("failed", None, reason)` when the write did not happen.

    `recorded_at_ms` pins the write's clock for a caller that must hold one
    value across retries; `None` keeps the wiring clock. The same exception
    contract as `run` holds: nothing propagates, failures are counted here."""
    try:
        if dedupe:
            unit = wiring.unit_of(message.platform, message.conversation_id)
            if unit:
                existing = await wiring.store.existing_id(
                    unit=unit, kind="message",
                    ref=f"{_REF_TABLE[item]}:{row_id}")
                if existing is not None:
                    return ("written", existing, None)
        sid, reason = await _append(
            message=message, item=item, row_id=row_id, person_id=person_id,
            wiring=wiring, metrics=metrics, target=target,
            recorded_at_ms=recorded_at_ms,
        )
        if sid is not None:
            return ("written", sid, None)
        if reason == "self_authored":
            return ("skipped", None, reason)
        return ("failed", None, reason or "unknown")
    except Exception:
        log.exception("stimulus stage failed; the item is recorded, its stimulus is not")
        STAGE_UNAVAILABLE.add(1, {"stage": 'stimulus', "platform": message.platform})
        return ("failed", None, "exception")


async def run_observation(
    *,
    observation_row_id: int, object_kind: str,
    platform: str, conversation_id: str, unit: str | None,
    at_ms: int, actor_person_id: str | None,
    actor_id: str | None = None,
    message: NormalizedMessage | None = None,
    person_id: str | None = None,
    wiring: Wiring, metrics: Any,
    recorded_at_ms: int | None = None,
) -> tuple[str, int | None, str | None]:
    """The ONE source-event stimulus family (docs/design/platform/observations.md
    05): one `observation` stimulus per admitted `platform_observation` row
    of a NON-message kind (poll, room, membership, pin, artifact,
    message_metadata). A row's id IS its dedupe key —
    `platform_observation:<id>` — so a retried obligation can never double
    the stimulus, and one stimulus family covers every platform
    (no per-platform kinds).

    **The merged source obligation.** When the typed event was co-delivered
    as an utterance (a message+sidecar envelope), the ONE durable
    obligation carries the sibling `message` too, and this row is the
    event's ONLY stimulus: the utterance's own cues, `waits` and person
    ride it exactly as `_append` computes them for a message stimulus, so
    one source event can never wake a unit twice and neither evidence path
    is dropped. `person_id` is the sibling's resolved person; it wins over
    `actor_person_id` (the two coincide in practice, and it is the
    utterance's identity the row names).

    `item` is the object kind, `ref` the observation row — the grounding
    read the session makes for it (the sibling rides the observation row's
    `delivered_message_id` link). `at_ms` is the observation's own clock:
    its source `occurred_ms` when the source supplied one, else the bridge
    receipt time — never a fabricated source time.

    `run_typed`'s contract: `("written", sid, None)` / `("skipped", None,
    reason)` / `("failed", None, reason)`; nothing propagates.

    `unit` is the room's unit resolved at ingest, denormalized into the
    obligation the way the message stimulus's payload denormalizes its own;
    `None` (or an empty one) skips — an observation a unit never owned never
    reaches an agenda. `actor_id` is the PLATFORM-level actor (the domain
    `self_ids` covers — the echo rule checks it, never the resolved
    `actor_person_id`, which names a different identity space and rides the
    row instead)."""
    try:
        source_actor = message.sender_id if message is not None else actor_id
        if source_actor and source_actor in wiring.self_ids:
            return ("skipped", None, "self_authored")
        if not unit:
            return ("skipped", None, "no_unit")
        ref = f"platform_observation:{observation_row_id}"
        existing = await wiring.store.existing_id(
            unit=unit, kind="observation", ref=ref)
        if existing is not None:
            return ("written", existing, None)
        cues: tuple[str, ...] = ()
        waits = False
        if message is not None:
            cues = cues_of(message.body)
            answers = _answers_nora_at(
                message, "message", None, wiring.self_ids)
            at_for_reply = (
                message.timestamp if message.timestamp > 0 else at_ms)
            waits = (
                answers is not None
                and at_for_reply - answers <= wiring.reply_quiet_seconds * 1000
            )
        sid = await asyncio.wait_for(
            wiring.store.append(
                stimulus=NewStimulus(
                    unit=unit, kind="observation", item=object_kind, ref=ref,
                    at_ms=at_ms, platform=platform,
                    conversation_id=conversation_id,
                    person_id=person_id or actor_person_id,
                    cues=cues, waits=waits),
                recorded_at_ms=(
                    recorded_at_ms if recorded_at_ms is not None
                    else int(wiring.clock() * 1000))),
            timeout=wiring.timeout_seconds)
        for cue in cues or ("none",):
            INGEST_STIMULUS.add(1, {"kind": 'observation', "cue": cue})
        if sid is not None:
            return ("written", sid, None)
        return ("failed", None, "append_returned_none")
    except Exception:
        log.exception("observation stimulus stage failed")
        STAGE_UNAVAILABLE.add(1, {"stage": 'stimulus', "platform": platform})
        return ("failed", None, "exception")


async def _append(
    *, message: NormalizedMessage, item: MessageItem, row_id: int,
    person_id: str | None, wiring: Wiring, metrics: Any,
    target: EditedMessage | None, recorded_at_ms: int | None = None,
) -> tuple[int | None, str | None]:
    if _authored_by_nora(message, target, wiring.self_ids):
        return (None, "self_authored")
    unit = wiring.unit_of(message.platform, message.conversation_id)
    if not unit:
        # Scope admitted the room, so it is in policy.toml and has a unit
        # (`unit` defaults to "nora"). Reaching here is a wiring fault.
        log.warning(
            "stimulus: no unit for an admitted room (platform=%s); no stimulus",
            message.platform,
        )
        return (None, "no_unit")
    now_ms = recorded_at_ms if recorded_at_ms is not None else int(wiring.clock() * 1000)
    cues = cues_of(message.body) if item in ("message", "edit") else ()
    answers = _answers_nora_at(message, item, target, wiring.self_ids)
    at_ms = message.timestamp if message.timestamp > 0 else now_ms
    waits = (
        answers is not None
        and at_ms - answers <= wiring.reply_quiet_seconds * 1000
    )
    stimulus = NewStimulus(
        unit=unit, kind="message", item=item, ref=f"{_REF_TABLE[item]}:{row_id}",
        at_ms=at_ms, platform=message.platform,
        conversation_id=message.conversation_id, person_id=person_id,
        cues=cues, waits=waits,
    )
    sid = await asyncio.wait_for(
        wiring.store.append(stimulus=stimulus, recorded_at_ms=now_ms),
        timeout=wiring.timeout_seconds,
    )
    for cue in cues or ("none",):
        INGEST_STIMULUS.add(1, {"kind": 'message', "cue": cue})
    return (sid, None if sid is not None else "append_returned_none")
