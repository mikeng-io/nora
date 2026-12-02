"""Stage: debrief — a SECOND model reading the FINISHED exchange and revising
Nora's own position in the conversation (the room's Standing).

**It is a pipeline stage on the tag path, not a Dreamer adaptor.** Dreamer
adaptors are background and unattended; this runs **inside the reply slot**, on
the live path, on every completed turn, so a bug here costs a live turn.

**A second model, for impartiality rather than cost.** Not the model that
replied, reflecting: a different call, seeing the whole turn *including its own
outcome*. A model asked to judge its reply mid-turn is judging under social
pressure with the reply still to write. It is also why Nora's own tools cannot
do this: `ReplyGuard` cancels the next model call once the terminal budget is
spent, so **nothing in her own loop runs after the reply**.

**It runs on EVERY completed turn, not only the ones that sent something.**
Success, an R-5 silence, a veto, a timeout — `outcome` carries which. Gating on
`feedback.run`'s *"if sent and there is a tagger"* would be wrong: a turn that
deliberately said nothing produced just as much reasoning as one that replied,
and a deliberate silence is the decision most likely to be wrong in a way
nobody complains about. A debrief that only reviews successful replies measures
the path that already works.

## The three things this module must not get wrong

**1. It NEVER raises.** The whole body is inside one `try` whose `except` is
`BaseException`, and `run` has no `raise` in it. `except Exception` would leave
the cancel path open — `CancelledError` is not an `Exception` — and a
cancellation escaping here reaches `EngagementPipeline._run_admitted`'s own
outer handler, which counts `nora_silent_failures_total{reason="handler_error"}`
and logs a silent failure **on a turn that delivered a complete reply**. A false
alarm on a working turn is worse than the debrief simply not running.

**2. The turn is marked completed BEFORE this is awaited** — that is the call
site's job (`_run_admitted`'s `finally`), stated here too because the failure it
prevents is invisible from either side alone: an escape after successful
delivery would leave `completed` False, and `deliver.truncation_reason` would
then report a partial reply on a turn that sent a whole one.

**3. It holds the slot, so EVERY await in it is bounded.** The store reads and
writes run while the per-conversation lock is held and `create_sql_engine` sets
no `command_timeout`, so a hung Postgres connection would wedge the
conversation on a turn that already delivered. The model call is bounded by
`[standing] timeout_seconds`; the store calls (`STORE_CALLS_PER_FOLD`) by
`[standing] store_timeout_seconds`; and the SUM is asserted at startup against
`[standing] max_slot_hold_seconds`
(`nora.config.Config._the_standing_slot_hold_fits_its_budget`).

The cost is user-visible — **but not to the person being reviewed**, who already
has their reply. It lands on the **second person queued behind a busy
conversation**, which is why the gate is `nora_debrief_seconds` p95 ≤ 5s and why
that series is deliberately **separate** from `nora_tag_latency_seconds`:
folding it in would change what an existing SLO series measures.

## The fold

**The fold is a tools-less completion.** `client.complete` (production:
`_DebriefModelClient`) calls `nora.agent.structured.ask_text`, which builds
`Agent(model=model, tools=[], callback_handler=None, ...)`. The debrief's whole
input set is knowable in advance, so it gains nothing from an agent loop; the
Agent wrapper is there for Strands' own tracing (see `_complete`).

**`finish_reason` is checked explicitly in `_check`.** `ask_text` translates a
normally-returned Strands `stop_reason` into the raw-completion vocabulary
(`"max_tokens"` → `"length"`), and also catches `MaxTokensReachedException`
(which Strands raises unconditionally on a cut-off), recovering the partial text
from `agent.messages` and returning `StructuredResult(finish_reason="length",
...)`. A cut-off therefore reaches `_check` and counts as
`nora_debrief_total{outcome="unavailable"}`, not `error`.
`tests/unit/test_structured.py` pins the catch.

**The fold reads the current Standing before writing the next. This is the
non-negotiable.** A fold that cannot see what is already there writes a second
row beside a wrong one. `nora_debrief_prior_total` is what makes «this fold read
nothing» a reading rather than an assumption.

**Overflow refuses and consolidates; it never truncates.** When the body will
not fit `[standing] max_chars`, the write is refused, the model is told the cap
and its own over-long answer, and asked to consolidate — one retry, inside the
same timeout. A second overflow writes nothing at all and the PRIOR position
stands, which is the fail-closed choice: a coherent stale position beats a
sentence cut in half. Silently dropping the oldest line is how a rolling summary
quietly becomes a recent summary.

**Everything is screened before the write, not before the read.** The trace
holds raw tool results and a `where_is` result contains a live position, so
there is a path from a coordinate to a row that is injected into every
subsequent turn — persisting **by design** rather than by attack. R-18/R-28
screen egress from a *reply*; Standing is an *input*. `nora.agent.dream_screen`
is the screen for exactly this class of write; the gate belongs where the
content class changes, and that is the write.

## What this stage does NOT do

It produces one output: `Standing`.

It creates no notes. The fold never sees the unit's open notes, so it could not
tell a new question from one already tracked, and notes about Nora's own turns
do not belong in the group's notebook. Notes are created by people on a tag and
by the Cognition session, which reads the index and revises instead of
duplicating. It also emits no per-turn grounding verdict, and the response
schema is not widened for optional fields nothing validates. The tests that
count the store awaits are what catch a new output appearing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import tzinfo
from typing import Any, Protocol

from opentelemetry import trace as otel_trace
from opentelemetry.util.types import AttributeValue

from nora.agent.dream_screen import screen
from nora.domain.culture import CultureRevision
from nora.domain.lineage import RenderRoom
from nora.domain.media_join import MediaJoin
from nora.domain.models import TranscriptRow
from nora.domain.note_body import Shown
from nora.domain.ports import RecordStore, StandingStore
from nora.domain.profile import ProfileView
from nora.domain.standing import (
    DEFAULT_STANDING_MAX_CHARS,
    DEFAULT_WORKING_SET_MAX_CHARS,
    DEFAULT_WORKING_SET_MAX_ITEMS,
    STANDING_STORE_CALLS_PER_FOLD,
    WORKING_SET_TTL_HOURS,
    Standing,
    WorkingSetItem,
    working_set_to_json,
)
from nora.domain.standing_ledger import LedgerOp, StandingLedger
from nora.domain.tag_trace import TagTrace
from nora.domain.turn_record import DisclosureRequirement, turn_handles_in
from nora.engagement.debrief_render import (
    consolidate_prompt,
    fold_prompt,
    render_debrief_input,
    shown_step_tool_names,
)
from nora.infra.sql.standing_revise import standing_revise
from nora.obs.metrics import Metrics

log = logging.getLogger("nora.engagement.debrief")


@dataclass(frozen=True)
class Completion:
    """One raw completion, with the field that decides whether it may be
    parsed at all.

    `finish_reason` rides here rather than being dropped because a raw call's
    cut-off is SILENT: `"length"` comes back with a truncated body and no
    exception, and a truncated JSON body can still parse into something. The
    two must arrive together or a caller will eventually check one and use the
    other.
    """

    content: str
    finish_reason: str


class ModelClient(Protocol):
    """The debrief's one collaborator that talks to a model.

    A documented structural type rather than a `nora.domain.ports` Protocol:
    one consumer, one verb, and promoting it would commit a production
    implementation plus a fake to the shared contract-suite rule for a shape
    with nothing to share it with. `nora.engagement` may not import
    `nora.config` or build an OpenAI client, so the real one is constructed in
    the composition root and injected.

    It returns a `Completion` and not a `str` — see `Completion`.
    """

    @property
    def model(self) -> str: ...

    async def complete(
        self, *, system: str, prompt: str,
        trace_attributes: Mapping[str, AttributeValue] | None = None,
    ) -> Completion: ...


class ObjectiveSource(Protocol):
    """One objective body by name, read fresh on every call.

    A SOURCE and not a string: the objective files are bind-mounted and
    hot-reload on mtime, so a stage handed the text at construction would keep
    sending whatever was on disk when the process started and an operator's
    edit would look like it did nothing. This text is the only lever on what a
    position CONTAINS.
    """

    def objective_body(self, name: str) -> str: ...


#: The objective the STANDING call reads. `objective_body`, never
#: `for_objective`: the latter prepends the DREAMER's doctrine, which is
#: research-framed, and a research-framed doctrine on a task with no research
#: risks a runaway completion.
OBJECTIVE = "standing-debrief"

#: How many BOUNDED STORE AWAITS one fold holds the conversation's slot for.
#: `nora.config` imports this to compute the worst-case hold, so the number
#: lives in the module that makes the calls rather than in the validator that
#: checks them.
#:
#: The four are the prior read, the watermark batch read, the media-join read
#: and the Standing write.
#:
#: `test_the_slot_hold_counts_every_store_await_the_stage_makes` counts the
#: `asyncio.wait_for` calls in `run` and asserts this matches, so adding a
#: fifth store call fails a test instead of silently widening the hold.
#: Re-exported from `nora.domain.standing`, where it lives so `nora.config`
#: can read it without importing this package (see its own comment there).
STORE_CALLS_PER_FOLD = STANDING_STORE_CALLS_PER_FOLD


async def _complete(
    client: ModelClient, *, prompt: tuple[str, str], call: str,
    tag_id: str, conversation_id: str,
) -> Completion:
    """The fold's model call.

    No hand-rolled span: `client.complete` is `_DebriefModelClient.complete` in
    production, which calls `nora.agent.structured.ask_text`, a real Strands
    `Agent` invocation. Strands instruments that itself: an agent span plus a
    `chat` model-invoke span underneath it, both carrying the SDK's own GenAI
    semconv and its native redaction lever, the same mechanism the tag path's
    agent loop relies on. A second span of our own would nest a redundant
    parent around it.

    `tag_id`/`conversation_id`/`call` ride as `trace_attributes` —
    `ask_text`'s own parameter, which the SDK's event loop copies onto the
    agent span AND the model-invoke span underneath it. `call` distinguishes
    fold/consolidate as a filterable attribute rather than a span name.
    """
    system, user = prompt
    return await client.complete(
        system=system, prompt=user,
        trace_attributes={
            "nora.tag_id": tag_id,
            "nora.conversation_id": conversation_id,
            "nora.debrief.call": call,
        },
    )


def _parsed(raw: str) -> dict[str, Any] | None:
    """The model's answer, as a JSON object, or `None` — the shared first step
    `_body`/`_working_set_raw` both need, split out so working_set parsing
    reads the SAME object `standing` is read from rather than a second
    `json.loads` of the same string that could theoretically disagree."""
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _body(parsed: dict[str, Any]) -> str | None:
    """The `standing` string out of the model's parsed JSON, or `None`.

    A missing key, a non-string value, or a body that is only whitespace are
    ONE outcome here (`malformed`) and deliberately not three: every one of
    them means the same thing operationally — nothing was written and the
    prior position stands — and splitting them would be three labels on a
    counter nobody could act on differently.
    """
    body = parsed.get("standing")
    if not isinstance(body, str) or not body.strip():
        return None
    return body.strip()


def _working_set_raw(parsed: dict[str, Any]) -> list[Any] | None:
    """The `working_set` array out of the model's parsed JSON, or `None` when
    absent, empty, or not a list — all of which read as "nothing to carry"
    (the objective's own words), never as a malformed answer: unlike
    `standing`, this key is optional on every turn that found nothing worth
    holding, which the objective says is the ordinary state."""
    raw = parsed.get("working_set")
    return raw if isinstance(raw, list) and raw else None


def _working_set(
    raw: list[Any] | None, *,
    now_ms: int,
    shown_steps: frozenset[str],
    prior: tuple[WorkingSetItem, ...],
    max_items: int,
    max_chars: int,
    metrics: Metrics,
    content_checks: bool = True,
) -> tuple[WorkingSetItem, ...]:
    """The revised `working_set`, from the model's raw array
    — never raises, and every
    exit is one of "the new set", "the prior set, unchanged" or `()`.

    **`found_at` is stamped HERE, from `now_ms` — never read off the model's
    JSON.** `WorkingSetItem`'s own rule: "there is no second clock". An item
    the model re-states UNCHANGED from `prior` (same `what` AND `source`) is
    a CARRY-FORWARD, and keeps the `found_at` it already had — the model is
    shown its own prior (`<standing_working_set_prior>`) and told to
    re-judge it the same way it re-judges the paragraph, so an item surviving
    that re-judgment did not just get found again; only a `(what, source)`
    pair absent from `prior` is a genuinely NEW item, and only a new item's
    `found_at` becomes `now_ms`.

    **A carry-forward past its OWN TTL is dropped here, deterministically,
    whatever the model does.** The shared reader's finding TTL
    already filters an expired item out of what a downstream reader sees, but
    that is a READ-time filter over what the row still HOLDS — nothing before
    this stopped the model from re-stating a stale item every turn (its
    `found_at` preserved, per the paragraph above) and having it written back
    forever, occupying a budget slot no live item could use. There is no
    "the model chose to keep it" here: an item whose `now_ms - found_at`
    exceeds `WORKING_SET_TTL_HOURS` is refused a place in the WRITTEN row,
    counted, full stop — the same fail-closed posture the render side already
    has, also at the one other place this field's state can persist.

    **A NEW item's `source` must name a step this turn's `<steps>` actually
    showed, EXACTLY** (`shown_step_tool_names`) — the tool's own name and
    nothing else, never a paraphrase of the room's question or a description
    that happens to mention the tool. A SUBSTRING match let
    `"the room's own web_search question, paraphrased"` through, because it
    merely CONTAINS `web_search`; equality is what the objective's own worked
    example already shows (`"source": "web_search"`, bare). One that does not
    match exactly is DROPPED, counted, and never reaches `screen` at all: it
    was never a candidate, so its drop is not the budget refusal below. A
    CARRIED-FORWARD item is not re-checked against THIS turn's steps — it was
    checked when it was new, and most turns call no tools at all, which would
    otherwise make every carry-forward unsourced on sight.

    **Screened like the body**, item by item, before the budget
    check: an item dropped here was never a candidate for overflow either.

    **The budget is the OPERATING cap** (`[standing] working_set_max_items`/
    `_max_chars`), checked on the SURVIVING set. Overflowing it refuses the
    WHOLE new working set and keeps `prior` UNCHANGED — never a silent
    truncation, the same "a coherent stale position beats one cut in half"
    argument as the body's. There is no
    consolidate retry for this cap, unlike the body's: the objective states
    the limit up front and asks the model to self-manage it, and the
    fail-closed backstop here is a single refusal, not a second model call.
    """
    if raw is None:
        return ()
    ttl_ms = int(WORKING_SET_TTL_HOURS * 3_600_000)
    prior_found_at = {(item.what, item.source): item.found_at for item in prior}
    candidates: list[WorkingSetItem] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        what = entry.get("what")
        source = entry.get("source")
        bears_on = entry.get("bears_on")
        if not isinstance(what, str) or not what.strip():
            continue
        if not isinstance(source, str) or not source.strip():
            continue
        what = what.strip()
        source = source.strip()
        carried = prior_found_at.get((what, source))
        if carried is None:
            # A NEW item: its source must be a shown step's tool name,
            # EXACTLY — equality, never a substring match, so a description
            # that merely mentions the tool cannot pass as sourced.
            if not any(name.lower() == source.lower() for name in shown_steps):
                metrics.inc("nora_standing_working_set_unsourced_dropped_total")
                continue
        elif now_ms - carried > ttl_ms:
            # A CARRY-FORWARD past its own TTL: dropped here, deterministically
            # — never kept merely because the model re-stated it.
            metrics.inc("nora_standing_working_set_expired_dropped_total")
            continue
        candidates.append(WorkingSetItem(
            what=what, source=source,
            found_at=carried if carried is not None else now_ms,
            bears_on=(
                bears_on.strip()
                if isinstance(bears_on, str) and bears_on.strip() else None
            ),
        ))
    if not candidates:
        return ()
    _kept, rejected = screen(
        adaptor="debrief_working_set",
        items=[
            {"what": item.what, "source": item.source,
             "bears_on": item.bears_on or ""}
            for item in candidates
        ],
        metrics=metrics,
        content_checks=content_checks,
    )
    rejected_indices = {r.index for r in rejected}
    survivors = tuple(
        item for i, item in enumerate(candidates) if i not in rejected_indices
    )
    if not survivors:
        return ()
    rendered_chars = len(json.dumps(
        working_set_to_json(survivors), separators=(",", ":"), ensure_ascii=False,
    ))
    if len(survivors) > max_items or rendered_chars > max_chars:
        metrics.inc("nora_standing_working_set_overflow_refusals_total")
        return prior
    return survivors


@dataclass(frozen=True)
class Wiring:
    """Everything the stage needs, as ONE object that is either present or
    absent — never four optional parameters on the pipeline.

    The shape is the point. Four independently-defaulting collaborators let a
    deployment wire a store and forget the model client, and the result is a
    stage that runs, finds nothing to do, and reports nothing: the
    `unavailable`-that-looks-like-`nothing_found` failure this repo names
    R-27. `EngagementPipeline` holds `Wiring | None`, so «configured» and «not
    configured» are the only two states expressible, and `[standing] enabled`
    is what decides which one the composition root builds.

    `max_chars` is the OPERATING cap and is config
    (`nora.domain.standing.DEFAULT_STANDING_MAX_CHARS` is its default);
    `standing_body_fits_the_ceiling_check` in the database is the absolute
    ceiling underneath it that no config can pass. `fold_batch` is the fold's
    batch size: the fold reads `since_including_nora(after_id=watermark,
    limit=fold_batch)` through `record_store` — the NEXT `fold_batch` rows
    since the last fold's row-id watermark, not the reply path's window.
    """

    store: StandingStore
    client: ModelClient
    objective: ObjectiveSource
    # The RECORD store, for the fold's watermark read: the tag fold reads
    # `since_including_nora(after_id=prior.last_folded_row_id, limit=fold_batch)`
    # — the conversation stretch since the last fold — rather than slicing the
    # reply path's window.
    record_store: RecordStore
    max_chars: int
    fold_batch: int
    timeout_seconds: float
    store_timeout_seconds: float
    # The shared media join. The fold renders these rows for a model, so it
    # needs the same answer to «what did that photo show» that the reply path
    # gets. `None` is the inert state and renders the bare handles the row
    # actually carries. LAST, because a defaulted field cannot precede the
    # ones above it.
    media_join: MediaJoin | None = None
    content_checks: bool = True
    # `working_set`'s own two operating caps — `max_chars`'s siblings and, like
    # it, config (`StandingConfig.working_set_max_items`/`_max_chars`).
    # Defaulted so a caller that omits them still builds a `Wiring`.
    working_set_max_items: int = DEFAULT_WORKING_SET_MAX_ITEMS
    working_set_max_chars: int = DEFAULT_WORKING_SET_MAX_CHARS






def _fold_lineage(prior: Standing | None, requirements: dict[str, Any]) -> Any:
    """The lineage a fold's write carries: the prior's, UNION the entries
    the retained Record's own `DisclosureRequirement`s produce, on EVERY
    section the write touches — `body`/`hold_open`/`i_owe`/`working_set`
    all derive from the same Record, so the same source requirements gate
    them all (a withheld body cannot leak through an updated sibling).

    Requirements `dict[toolUseId, list[to_json()]]` parse back through the
    canonical `from_json`; a requirement with no resolvable entries still
    contributes its `unresolved(origin)` marker — an unknown source is
    recorded as unknown, never silently skipped."""
    from nora.domain.lineage import (
        BODY,
        HOLD_OPEN,
        I_OWE,
        WORKING_SET,
        Lineage,
        unresolved,
    )

    reqs = [
        DisclosureRequirement.from_json(r)
        for rs in requirements.values() for r in rs
    ]
    req_entries = tuple(
        req.entry() if req.known else unresolved(req.origin)
        for req in reqs
    )
    sections = (BODY, HOLD_OPEN, I_OWE, WORKING_SET)
    if prior is None or not prior.lineage.to_json():
        return (Lineage.of(dict.fromkeys(sections, req_entries))
                if req_entries else None)
    return Lineage.of({
        s: tuple(dict.fromkeys((*prior.lineage.section(s), *req_entries)))
        for s in sections
    })


async def fold_unit(
    *,
    trace: TagTrace,
    unit: str,
    rooms: tuple[tuple[str, str], ...],
    ledger: StandingLedger,
    target: RenderRoom,
    tag_traces: Any,
    client: ModelClient,
    objective: ObjectiveSource,
    metrics: Metrics,
    display_name: str,
    timeout_seconds: float,
    store_timeout_seconds: float,
    now_ms: int,
    tz: tzinfo | None = None,
) -> None:
    """The ONE unit-scoped materialization after a completed Cognition loop
    (docs/design/cognition/graph.md §3-4): the same tools-less
    updater contract as `run`, writing into the scoped Standing Ledger at
    `scope="unit"` — never into a room Standing row, never a copy of the
    whole session Record into every bound room.

    The write goes through `check_ledger_op` semantics end to end: prior
    unit-scope entries are READ first, a revise/close names the entry by the
    `id` it was shown (never a subject paraphrase), `base` is the revision
    it was read at (CAS), status changes only through `close` with cited
    grounds, and every written section cites the session's OWN saved Record
    (`turn(<handle>)`, resolved from the store, not guessed) so `_evidence`
    derives the entry's lineage and exclusions by code. An item the Record
    does not ground is skipped, a no-change item writes no revision, and a
    cut-off or malformed answer preserves the prior exactly as a failed
    room fold does.

    Never raises: this runs after the session's outcome is already recorded.
    """
    started = time.perf_counter()
    outcome = "error"
    try:
        # The saved Record's own identity — `save` is fire-and-forget and the
        # frozen trace never learns its `turn_id`, so the handle the entries
        # cite is the store's readback, never the in-memory object's guess.
        try:
            saved = await asyncio.wait_for(
                tag_traces.by_tag(tag_id=trace.tag_id),
                timeout=store_timeout_seconds,
            )
        except Exception:
            log.exception(
                "fold_unit: saved-Record readback failed (tag=%s)",
                trace.tag_id,
            )
            outcome = "unavailable"
            return
        if saved is None or saved.handle is None:
            # The session's Record is not persisted — «could not check»,
            # never a write resting on an unverifiable source.
            log.warning(
                "fold_unit: no saved Record for %s; not folding",
                trace.tag_id,
            )
            outcome = "unavailable"
            return

        try:
            seen: dict[str, Any] = {}
            for platform, conversation_id in rooms:
                for entry in await asyncio.wait_for(
                    ledger.read(
                        unit=unit, platform=platform,
                        conversation_id=conversation_id,
                    ),
                    timeout=store_timeout_seconds,
                ):
                    if entry.scope == "unit":
                        seen[entry.id] = entry
            prior = tuple(seen.values())
        except Exception:
            log.exception(
                "fold_unit: could not read the prior scoped entries "
                "(tag=%s); not folding", trace.tag_id,
            )
            outcome = "unavailable"
            return

        instructions = objective.objective_body(OBJECTIVE)
        rendered = render_debrief_input(
            trace=trace, prior=None,
            display_name=display_name, metrics=metrics, since_rows=(), tz=tz,
            # The scoped prior rides the declared assemble walk — escaped,
            # with every entry's id/kind/scope/revision/status and full body.
            ledger_prior=prior,
        )

        reply = await asyncio.wait_for(
            _complete(
                client, call="fold_unit",
                tag_id=trace.tag_id, conversation_id="",
                prompt=fold_prompt(
                    instructions=instructions, rendered=rendered,
                    max_chars=DEFAULT_STANDING_MAX_CHARS,
                    working_set_max_items=0, working_set_max_chars=0,
                    unit=True,
                ),
            ),
            timeout=timeout_seconds,
        )
        # finish_reason BEFORE any parse or write: a truncated items list is
        # not an items list.
        if _truncated(reply, trace.tag_id, what="the unit fold"):
            outcome = "unavailable"
            return
        parsed = _parsed(reply.content)
        items = parsed.get("items") if parsed is not None else None
        if not isinstance(items, list):
            outcome = "malformed"
            return

        shown = Shown(turn_handles=frozenset({saved.handle}))
        ops = _unit_ops(items, prior={e.id: e for e in prior},
                        handle=saved.handle)

        wrote = refused = 0

        async def _write() -> tuple[int, int]:
            nonlocal wrote, refused
            last_created = None
            for op in ops:
                if op.op == "open":
                    last_created = None
                if op.id is None and op.op != "open":
                    # A `close`/`revise` on an entry this batch just opened:
                    # its id and base are the store's own, not the fold's.
                    if last_created is None:
                        refused += 1
                        continue
                    op = replace(
                        op, id=last_created.id,
                        base=last_created.revision,
                    )
                got = await asyncio.wait_for(
                    ledger.apply(op, target=target, shown=shown,
                                 now_ms=now_ms),
                    timeout=store_timeout_seconds,
                )
                if got.refusal is None:
                    wrote += 1
                    if op.op == "open":
                        last_created = got.entry
                else:
                    refused += 1
            return wrote, refused

        await asyncio.wait_for(_write(), timeout=timeout_seconds)
        outcome = ("written" if wrote
                   else "refused" if refused else "no_change")
    except TimeoutError:
        outcome = "timeout"
    except asyncio.CancelledError:
        outcome = "cancelled"
    except BaseException:
        log.exception("fold_unit failed (tag=%s); keeping prior entries",
                      trace.tag_id)
        outcome = "error"
    finally:
        metrics.inc("nora_debrief_total", outcome=outcome, source="cognition")
        metrics.observe(
            "nora_debrief_seconds", time.perf_counter() - started)


#: Sections an item's write may name, by kind — `check_ledger_op`'s own
#: vocabulary, mirrored so an unwritable item is dropped BEFORE the apply,
#: with the same refusal the store would return never reaching it.
_ALLOWED_SECTIONS = {
    "decision": ("Options", "Criteria", "Leaning", "Blocked on", "Reopen if",
                 "Closed as"),
    "commitment": ("Owed", "Done as"),
}
_REQUIRED_OPEN_SECTIONS = {
    "decision": ("Options", "Leaning"),
    "commitment": ("Owed",),
}


def _unit_ops(
    items: list[Any], *, prior: dict[str, Any], handle: str,
) -> list[LedgerOp]:
    """The `LedgerOp`s a fold's `items` produce — grounded or nothing.

    Every written line cites the session's saved Record as `turn(<handle>)`
    so `_evidence` derives the entry's lineage and exclusions from the
    Record's own requirements rather than trusting the fold's say-so.

    IDENTITY: an `id` names the entry it revises — a subject match is never
    a match. An item without `id` matches a prior entry ONLY by the saved
    Record's own provenance: the same `turn(<handle>)` already cited in
    that entry's body plus the same subject — i.e., this exact Record was
    already folded. Anything else is a new expression and opens fresh; an
    `id` the prior does not hold is left unresolved, never a guessed merge.

    A decision FIRST made during this session (`status` closed, no `id`)
    writes its lifecycle in order: a grounded `open`, then `close` against
    the id/revision the store actually returned — the `id=None` marker
    `_write` substitutes.
    """
    ops: list[LedgerOp] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        subject = item.get("subject")
        if (kind not in _ALLOWED_SECTIONS
                or not isinstance(subject, str) or not subject.strip()
                or "\n" in subject):
            continue
        subject = subject.strip()
        raw_sections = item.get("sections")
        sections = {
            k: v for k, v in (raw_sections or {}).items()
            if k in _ALLOWED_SECTIONS[kind] and isinstance(v, str)
            and v.strip()
        }
        item_id = item.get("id")
        match = prior.get(item_id) if isinstance(item_id, str) else None
        if match is None and not isinstance(item.get("id"), str):
            # Provenance, not paraphrase: this exact Record already folded
            # into a prior entry — re-folding must not open a duplicate.
            match = next(
                (e for e in prior.values()
                 if e.subject == subject
                 and handle in turn_handles_in(e.body or "")),
                None,
            )
        if item.get("status") in ("closed", "done", "resolved"):
            outcome_text = item.get("outcome")
            if (not isinstance(outcome_text, str)
                    or not outcome_text.strip()):
                continue  # closing needs cited grounds
            grounded = f"{outcome_text.strip()} turn({handle})"
            if match is not None:
                if match.status in ("closed", "done"):
                    continue  # already recorded — no churned revision
                ops.append(LedgerOp(
                    "close", kind=kind, id=match.id, base=match.revision,
                    outcome=grounded,
                ))
            elif isinstance(item.get("id"), str):
                continue  # cites an entry the unit does not hold — unresolved
            else:
                # Settled within THIS session: ground the open, then close
                # it under the id the store actually issues (`id=None`
                # marks "the entry just created" for `_write` to fill).
                if not all(sections.get(name, "").strip()
                           for name in _REQUIRED_OPEN_SECTIONS[kind]):
                    continue
                ops.append(LedgerOp(
                    "open", kind=kind, scope="unit",
                    subject=subject,
                    sections=_cite_sections(sections, handle),
                ))
                ops.append(LedgerOp(
                    "close", kind=kind, id=None, outcome=grounded,
                ))
            continue
        if not all(sections.get(name, "").strip()
                   for name in _REQUIRED_OPEN_SECTIONS[kind]):
            continue  # the Record did not ground the required sections
        sections = _cite_sections(sections, handle)
        if match is not None:
            if _unchanged(match, subject, sections):
                continue  # replay/no-change writes no revision
            ops.append(LedgerOp(
                "revise", kind=kind, id=match.id, base=match.revision,
                subject=subject, sections=sections,
            ))
        elif isinstance(item.get("id"), str):
            continue  # cites an entry the unit does not hold — unresolved
        else:
            ops.append(LedgerOp(
                "open", kind=kind, scope="unit",
                subject=subject, sections=sections,
            ))
    return ops


def _cite_sections(sections: dict[str, str], handle: str) -> dict[str, str]:
    return {
        name: "\n".join(
            f"{line.rstrip()} turn({handle})"
            for line in body.splitlines() if line.strip()
        )
        for name, body in sections.items()
    }


def _uncited(text: str) -> str:
    """A section's content minus its `turn(...)` citation tokens — what a
    no-change comparison must see: two folds of the same expressed content
    cite DIFFERENT saved Records, and provenance bookkeeping alone must
    never force a fresh revision."""
    import re
    return re.sub(r"turn\([^)]*\)", "", text).strip()


def _unchanged(entry: Any, subject: str, sections: dict[str, str]) -> bool:
    """Whether a revise would write what the entry already says, compared
    on CONTENT: the entry's recorded provenance is preserved exactly
    because nothing is written, while the candidate's current-Record
    citations are compared out, not carried."""
    from nora.domain.note_body import split_sections
    if entry.subject != subject:
        return False
    prior_sections = {
        h: "\n".join(lines) for h, lines in
        split_sections(entry.body or "", schema=_ALLOWED_SECTIONS[entry.kind])
    } if entry.body else {}
    return all(
        _uncited(prior_sections.get(name, "")) == _uncited(value)
        for name, value in sections.items()
    )



async def run(
    *,
    trace: TagTrace,
    platform: str,
    store: StandingStore,
    client: ModelClient,
    objective: ObjectiveSource,
    metrics: Metrics,
    display_name: str,
    record_store: RecordStore,
    max_chars: int,
    fold_batch: int,
    timeout_seconds: float,
    store_timeout_seconds: float,
    now_ms: int,
    media_join: MediaJoin | None = None,
    tz: tzinfo | None = None,
    culture: CultureRevision | None = None,
    # The switch (45 §5): the room's Profile account as the TURN read it,
    # handed through for `culture`'s own reason (the fold reads the SAME
    # account the reply did). Set, it replaces `culture` in the fold's input.
    profile_room: ProfileView | None = None,
    profile_name_of: Callable[[str], str] | None = None,
    working_set_max_items: int = DEFAULT_WORKING_SET_MAX_ITEMS,
    working_set_max_chars: int = DEFAULT_WORKING_SET_MAX_CHARS,
    content_checks: bool = True,
    conversation_id: str | None = None,
    source: str = "fold",
) -> None:
    """Fold this finished turn into the conversation's position. **Never
    raises, and never returns anything** — a stage that runs after delivery has
    nothing to hand back to a turn that is already over, and anything it could
    signal would be a signal the caller must then decide what to do with on the
    live path.

    Every exit lands on exactly one `nora_debrief_total{outcome}` label, and the
    `finally` observes `nora_debrief_seconds` on all of them including the
    failures — a latency series that only records successes describes the path
    that already works.
    """
    started = time.perf_counter()
    outcome = "error"
    cid = trace.conversation_id if conversation_id is None else conversation_id
    try:
        # The prior is read first: a store that cannot be read is
        # `unavailable`, and a fold against a guessed-empty prior is the
        # two-contradictory-rows failure. An ERROR is never a PASS.
        try:
            prior: Standing | None = await asyncio.wait_for(
                store.read(
                    platform=platform, conversation_id=cid,
                ),
                timeout=store_timeout_seconds,
            )
        except Exception:
            log.exception(
                "debrief: could not read the prior position (tag=%s); "
                "not folding", trace.tag_id,
            )
            outcome = "unavailable"
            return
        metrics.inc(
            "nora_debrief_prior_total",
            prior="read" if prior is not None else "absent",
        )


        # THE WATERMARK BATCH READ. The fold reads the NEXT `fold_batch` rows
        # since the last fold's row-id watermark — including Nora's own rows,
        # which `since` excludes and which the fold needs to re-judge her
        # position. NULL watermark = read from the beginning (no backfill: a
        # conversation that has never folded reads its history in batches).
        # A failed read is `unavailable`, never a fold against a guessed-empty
        # stretch: the fold must SEE what arrived since it last folded.
        try:
            batch: tuple[TranscriptRow, ...] = tuple(
                await asyncio.wait_for(
                    record_store.since_including_nora(
                        conversation_id=cid,
                        after_id=(
                            prior.last_folded_row_id
                            if prior is not None
                            and prior.last_folded_row_id is not None else 0
                        ),
                        limit=fold_batch,
                    ),
                    timeout=store_timeout_seconds,
                )
            )
        except Exception:
            log.exception(
                "debrief: could not read the watermark batch (tag=%s); "
                "not folding", trace.tag_id,
            )
            outcome = "unavailable"
            return
        if media_join is not None:
            # BOUNDED like every other store call the fold makes, and counted
            # in `STORE_CALLS_PER_FOLD`: this is a real read of
            # `media_objects` on a slot-held path, and a hold whose declared
            # ceiling omits one of its awaits is what the validator catches.
            #
            # Its failure is NOT the read's failure, though, so it is outside
            # the `try` above: `enrich` degrades to the unmodified rows, and
            # folding it into that `except` would report `unavailable` — a fold
            # that did not happen — when what happened is a fold with thinner
            # evidence.
            try:
                batch = await asyncio.wait_for(
                    media_join.enrich(batch, path="debrief"),
                    timeout=store_timeout_seconds,
                )
            except Exception:
                log.exception(
                    "debrief: media join failed (tag=%s); folding on the bare "
                    "handles", trace.tag_id,
                )

        instructions = objective.objective_body(OBJECTIVE)
        # **The prior is ALWAYS rendered.** Withholding it would tell the model
        # "no position yet — this is the first fold" and let it write a fresh
        # position over one that is holding threads open.
        rendered = render_debrief_input(
            trace=trace, prior=prior,
            display_name=display_name, metrics=metrics, since_rows=batch, tz=tz,
            # The room's account (DEC-207) — the one the turn itself read at
            # its start, handed through rather than read a second time. Under
            # the switch (45 §5) that account is the Profile view.
            culture=culture,
            profile_room=profile_room,
            profile_name_of=profile_name_of,
        )
        # ONE `wait_for` around the whole fold, the consolidate retry
        # included: the budget the slot can afford is a total, and a retry
        # bounded on its own would add up to twice it on exactly the turn that
        # was already slow.
        async def _fold() -> tuple[str | None, list[Any] | None, dict[str, Any], str]:
            """The standing call, and its consolidate retry when the first
            answer does not fit, as `(body, working_set_raw, sections,
            refusal_label)`."""
            reply = await _complete(
                client, call="fold",
                tag_id=trace.tag_id, conversation_id=trace.conversation_id,
                prompt=fold_prompt(
                    instructions=instructions, rendered=rendered,
                    max_chars=max_chars,
                    working_set_max_items=working_set_max_items,
                    working_set_max_chars=working_set_max_chars,
                ),
            )
            first = _check(reply, trace.tag_id)
            if first[0] is None or len(first[0]) <= max_chars:
                return first
            metrics.inc("nora_standing_overflow_refusals_total", stage="first")
            # Its OWN span, not a second event on the first one. The retry is a
            # different prompt producing a different answer, and a trace that
            # folded them together would show one generation whose input does
            # not explain its output — the shape the consolidate retry exists to
            # make legible.
            retry = await _complete(
                client, call="consolidate",
                tag_id=trace.tag_id, conversation_id=trace.conversation_id,
                prompt=consolidate_prompt(
                    instructions=instructions, rendered=rendered,
                    max_chars=max_chars, over=first[0],
                    working_set_max_items=working_set_max_items,
                    working_set_max_chars=working_set_max_chars,
                ),
            )
            return _check(retry, trace.tag_id)

        body, working_set_raw, sections, refusal = await asyncio.wait_for(
            _fold(), timeout=timeout_seconds)
        if body is None:
            outcome = refusal
            return

        if len(body) > max_chars:
            # The second refusal. Nothing is written and the PRIOR position
            # stands — a coherent stale position beats a sentence cut in half,
            # and truncating here would be a silent eviction.
            metrics.inc("nora_standing_overflow_refusals_total", stage="final")
            log.warning(
                "debrief: the fold would not fit %d characters even after "
                "consolidating (tag=%s); keeping the prior position",
                max_chars, trace.tag_id,
            )
            outcome = "refused_overflow"
            return

        # Screened BEFORE the write, because the write is where the
        # content class changes — this row is injected into every subsequent
        # turn until a later fold happens to drop it, so a coordinate reaching
        # it persists by design rather than by attack.
        kept, rejected = screen(
            adaptor="debrief", items=[{"standing": body}], metrics=metrics,
            content_checks=content_checks,
        )
        if not kept:
            log.warning(
                "debrief: the fold was screened out (tag=%s reason=%s); "
                "keeping the prior position",
                trace.tag_id, rejected[0].reason if rejected else "?",
            )
            outcome = "screened"
            return

        # The working set's own validation — stamped, sourced, screened
        # and budget-checked. Runs AFTER the body's own overflow/screen
        # checks pass, not before: if the paragraph itself is refused,
        # nothing is written at all and the prior stands whole, working set
        # included.
        working_set = _working_set(
            working_set_raw, now_ms=now_ms,
            shown_steps=shown_step_tool_names(trace.messages),
            prior=prior.working_set if prior is not None else (),
            max_items=working_set_max_items, max_chars=working_set_max_chars,
            metrics=metrics,
            content_checks=content_checks,
        )

        # Bounded and labelled `unavailable`, NOT `timeout`, exactly as the read
        # above is. `asyncio.TimeoutError IS TimeoutError` on every Python this
        # project supports (>= 3.11), so without this `except` a write that
        # timed out would fall through to `except TimeoutError` below and be
        # counted as «the fold did not finish inside its own budget» — on the
        # very series `[standing] timeout_seconds` is tuned against. A store
        # that could not be written is «I could not check», the same R-27 state
        # the read path was already careful about; reading that off the
        # debrief-budget series would send the next investigation at the model
        # when the problem is Postgres.
        # `standing_revise` is the ONE write path for room Standing, so the head
        # has one shape and one validator whichever caller wrote it.
        #
        # A domain-invariant refusal (a schema violation `standing_revise`'s
        # own checks catch — including the body-length ceiling on
        # `hold_open`/`i_owe`) must never be caught by the `except Exception`
        # below and counted `unavailable`: it is "the candidate row is
        # invalid", not "I could not check the store" (R-27).
        # `standing_revise` returns a typed `Refusal` for every invariant its
        # inner `Standing(...)` would otherwise raise on, so nothing this `try`
        # can catch is a schema problem: the `if not revision.committed`
        # branch below counts a refusal, and this `except` means the store did
        # not respond.
        #
        # The watermark: it advances on exactly ONE condition — a fold that
        # read new rows. Carried forward unchanged on a fold with nothing to
        # read, and on every refusal path above this write (which never
        # reaches here at all). Advanced to the last row the fold actually
        # read — the batch is ascending, so `batch[-1]` is the furthest it
        # saw; a batch capped at `fold_batch` leaves the rest for the next
        # fold.
        try:
            revision = await asyncio.wait_for(
                standing_revise(
                    store=store, prior=prior,
                    platform=platform, conversation_id=cid,
                    where_it_stands=body,
                    hold_open=sections.get("hold_open") or (
                        prior.hold_open if prior is not None else None),
                    i_owe=sections.get("i_owe") or (
                        prior.i_owe if prior is not None else None),
                    # Exclusions are code-derived, never model-asserted:
                    # the prior's gate, plus every exclusion the retained
                    # Record itself carries (docs/design/cognition/graph.md:
                    # updater source requirements derived by code), plus any the output
                    # names — unioned, never narrowed.
                    # Exclusions are code-derived, never model-asserted:
                    # the prior's gate, plus every exclusion the retained
                    # Record itself carries — `requirements` is the saved
                    # `dict[toolUseId, list[DisclosureRequirement.to_json()]]`
                    # (TurnRecording.to_json), parsed back through the
                    # canonical `from_json` — plus any the output names.
                    # Unioned, never narrowed.
                    exclude_persons=tuple(dict.fromkeys(
                        [*(prior.exclude_persons if prior is not None else ()),
                         *(sections.get("exclude_persons") or ()),
                         *(p for reqs in trace.requirements.values()
                           for req in reqs
                           for p in DisclosureRequirement.from_json(req)
                           .exclude_persons)],
                    )),
                    # Source lineage, code-derived like the exclusions
                    # above: the prior's carried gates UNION every consumed
                    # Record requirement's `entry()` on the section this
                    # write revises (`body`). `SqlStandingStore._derived`
                    # merges this over the room's own defaults; without it
                    # the new content's sources never reach the row.
                    lineage=_fold_lineage(
                        prior, trace.requirements),
                    last_folded_row_id=(
                        batch[-1].id if batch else (
                            prior.last_folded_row_id if prior is not None else None)
                    ),
                    working_set=working_set,
                    now_ms=now_ms, source=source,
                ),
                timeout=store_timeout_seconds,
            )
        except Exception:
            # **Says what it KNOWS, not what it assumes.** On a `wait_for` timeout
            # the upsert is cancelled MID-STATEMENT and asyncpg gives us no way
            # to know from here whether it committed; if it did, the next fold
            # reads the new `fold_count` and watermark as though it had. So the
            # log does not claim the prior position stands. `unavailable` is
            # precisely «I could not check».
            log.exception(
                "debrief: the write of the revised position did not complete "
                "(tag=%s); whether it committed is unknown from here",
                trace.tag_id,
            )
            outcome = "unavailable"
            return
        if not revision.committed:
            # Refused by `standing_revise` itself (ADR 0009's `refused`), never a store
            # failure — the body is already known non-blank (`_body`) and
            # `mode="deduced"` is always allowed, so this is unreachable on
            # this call today (no `base_revision_id` is asserted here), and
            # counted rather than silently treated as `written` if it ever
            # is reachable.
            log.warning(
                "debrief: standing_revise refused the revision (tag=%s "
                "reason=%s %s); keeping the prior position",
                trace.tag_id,
                revision.refusal.reason if revision.refusal else "?",
                revision.refusal.detail if revision.refusal else "",
            )
            outcome = (
                f"refused_{revision.refusal.reason}" if revision.refusal
                else "refused"
            )
            return
        outcome = "written"
    except TimeoutError:
        # Its own label rather than `error`, and its own branch rather than an
        # `isinstance` inside the one below: the debrief holds the slot, so a
        # timeout here is the failure whose cost lands on the next person in
        # the queue, and it is the reading `[standing] timeout_seconds` is
        # tuned against. Rolled into `error` it would be invisible under
        # whatever else went wrong that week.
        log.warning(
            "debrief timed out after %.1fs (tag=%s); keeping the prior position",
            timeout_seconds, trace.tag_id,
        )
        outcome = "timeout"
    except asyncio.CancelledError:
        # Its own label and its own LOG LEVEL, and both are about alert
        # fatigue rather than correctness.
        #
        # Swallowing this is mandated (catch `BaseException`, never re-raise).
        # A routine shutdown cancel of an in-flight tag must not write an
        # ERROR-level "debrief failed" traceback or count `outcome="error"`,
        # the one label that means SOMETHING IS WRONG: a counter that fires on
        # ordinary shutdown is a counter nobody reads.
        #
        # A cancellation is not a fault: the process is going away and the
        # position simply is not revised this turn. INFO, and a label that
        # says so. Nothing awaits after `outcome = "written"`, so a cancel
        # never lands on a committed position.
        log.info(
            "debrief cancelled (tag=%s); keeping the prior position",
            trace.tag_id,
        )
        outcome = "cancelled"
    except BaseException:
        # `BaseException`, and it is not defensive breadth — see the module
        # docstring's (1). `CancelledError` is not an `Exception`, and letting
        # one out of here reports a silent failure on a turn that delivered.
        # Cancellation is caught ABOVE so shutdown does not masquerade as a
        # defect; this branch is genuinely «something unexpected».
        log.exception("debrief failed (tag=%s); keeping the prior position",
                      trace.tag_id)
    finally:
        metrics.observe("nora_debrief_seconds", time.perf_counter() - started)
        metrics.inc("nora_debrief_total", outcome=outcome)
        # The fold's verdict on the span the pipeline opened around this call.
        # `nora_debrief_total` already carries it as a series; the span is what
        # makes «this fold, on this tag» answerable — and it sits beside the
        # generation children, so a `refused_overflow` is one click from the
        # over-long body that caused it. In the `finally` because every exit
        # sets `outcome` and then leaves by a different door.
        #
        # `outcome` and nothing else: it is a local `str` that cannot raise on
        # read. `client.model` is an injected property, and this `finally` sits
        # past every handler in this function — a raise from someone else's
        # getter here would escape `run`, which the module docstring promises
        # can never happen. The model name is on the generation children, where
        # a raise is inside the guarded region.
        otel_trace.get_current_span().set_attributes({"nora.debrief.outcome": outcome})


def _truncated(completion: Completion, tag_id: str, *, what: str) -> bool:
    """The finish_reason-FIRST refusal.

    A `"length"` finish means the body is truncated, so it must never reach
    `json.loads`: a truncated JSON document can parse into something (a shorter
    string, a dict missing its last key) and that «something» is an ERROR
    wearing a PASS. `_check` calls this for the fold and for the consolidate
    retry alike, so the two cannot drift apart on it.
    """
    if completion.finish_reason == "length":
        log.warning(
            "debrief: %s was cut off at the output ceiling (tag=%s); not "
            "parsing a truncated body", what, tag_id,
        )
        return True
    return False


def _check(
    completion: Completion, tag_id: str,
) -> tuple[str | None, list[Any] | None, dict[str, Any], str]:
    """`(body, working_set_raw, sections, refusal_label)` for the STANDING call —
    `finish_reason` first.

    **The two failures carry DIFFERENT labels and that is the point**, even
    though both write nothing. `"unavailable"` is «the call was cut off, I
    could not check»; `"malformed"` is «the model answered and the answer was
    not the shape asked for». R-27's whole discipline is that those are not the
    same reading: a rising `unavailable` says the output ceiling or the input
    size is wrong, a rising `malformed` says the objective text or the schema
    is. Collapsing them would make the one instrument this stage has unable to
    tell an infrastructure problem from a prompt problem.

    `working_set_raw` rides beside `body` rather than being parsed a second
    time by the caller: both come out of the SAME `_parsed` call, so a
    truncated or malformed completion that refuses `standing` refuses
    `working_set` with it — there is no reading where the paragraph is
    rejected and an unvalidated working set is written anyway.
    """
    if _truncated(completion, tag_id, what="the fold"):
        return None, None, {}, "unavailable"
    parsed = _parsed(completion.content)
    if parsed is None:
        return None, None, {}, "malformed"
    body = _body(parsed)
    if body is None:
        return None, None, {}, "malformed"
    sections: dict[str, Any] = {}
    for key in ("hold_open", "i_owe"):
        value = parsed.get(key)
        if isinstance(value, str) and value.strip():
            sections[key] = value.strip()
    excludes = parsed.get("exclude_persons")
    if isinstance(excludes, list):
        sections["exclude_persons"] = tuple(
            str(e) for e in excludes if isinstance(e, str) and e.strip())
    items = parsed.get("items")
    if isinstance(items, list):
        sections["items"] = items
    return body, _working_set_raw(parsed), sections, ""
