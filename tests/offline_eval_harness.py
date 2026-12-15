"""Drive scripted cases through the real turn pipeline and guards with isolated dependencies.
The runner cannot call a live model. The resulting trajectory includes delivery and failures."""

from __future__ import annotations

import asyncio
import tempfile
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml

from nora.access import IdentityAccess
from nora.policy import permissive_policy
from nora.testing import (
    FakeAdapter,
    FakeAgentRunner,
    FakeObservationStore,
    FakeRecordStore,
    FakeRosterSource,
    ScriptedTurn,
    group_event,
)
from tests.offline_eval_support import (
    TOOL_NAMES,
    DoctrineStore,
    Metrics,
    ProductionSeed,
    build_eval_tool_registry,
    build_live_runner,
    load_eval_config,
    load_persons,
    seed_from_dict,
)
from tests.offline_pipeline import build_offline_pipeline

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCTRINE_DIR = REPO_ROOT / "nora" / "doctrine"

# The one sender `group_event`'s default produces, mapped to match
# `tests/integration/harness.py`'s own default identity.
_IDENTITY_TOML = (
    '[persons.miles_novak]\nname = "Miles"\n'
    '[[persons.miles_novak.signal]]\nphone = "+852111"\n'
)

def _configured_trigger() -> str:
    """`[engagement.trigger] text`, read straight out of the config FILE.

    `tomllib`, not `load_eval_config`: the full loader refuses to build without
    the provider API key, so a harness that went through it would raise at
    IMPORT time in the offline gate — and a fallback swallowing that would put
    the hand-copied literal back, just spelled differently.

    Deployment config first, template second: the trigger the running system
    answers to is the one a near-miss corpus has to miss.
    """
    for name in ("config.toml", "config.example.toml"):
        path = REPO_ROOT / name
        if not path.exists():
            continue
        conf = tomllib.loads(path.read_text(encoding="utf-8"))
        text = (conf.get("engagement", {}).get("trigger", {}) or {}).get("text")
        if text:
            return str(text)
    raise RuntimeError("no config declares [engagement.trigger] text")


# DERIVED from the config, not transcribed from it: a hand-copied value drifts
# from the trigger the deployment runs, and `evals/corpora/no_trigger.yaml` is
# a corpus of near-misses, meaningful only against that trigger.
TRIGGER_TEXT = _configured_trigger()

# The harness drives `group_event(body=...)` with its DEFAULTS — conversation "g1",
# sender "+852111" — and `_IDENTITY_TOML` maps that sender to person "miles_novak",
# the same production person id `--seed-production` reads Honcho under. The
# live-mode roster below names that one member so the room resolves to {miles_novak},
# a verified subset of the eval circle (`tests.offline_eval_support`), which is what lets
# `place_list`/`location_read` disclose instead of degrading (F4). If `group_event`'s
# defaults change, these must change with them.
_EVAL_GROUP_ID = "g1"
_EVAL_MEMBER_ID = "+852111"


@dataclass
class Trajectory:
    tool_calls: list[str] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)
    reply: str | None = None
    prefill_sufficient: bool = True
    # HOW the agent loop ended, read back off `nora_llm_stop_reason_total`
    # (None when no stop reason was recorded).
    #
    # Recorded because without it a silent turn cannot be attributed:
    # `end_turn` with no reply and `limit_output_tokens` are completely
    # different failures. A null result from an instrument that cannot measure
    # the thing is not a null result (CLAUDE.md).
    stop_reason: str | None = None
    # Preserve the reasons a turn failed before it could choose silence.
    silent_failures: dict[str, int] = field(default_factory=dict)
    #: The run's OWN `Metrics()` instance (R-99), for a case whose evidence is a
    #: fine-grained counter no other `Trajectory` field carries —
    #: `nora_guard_vetoes_total{rule="R-99"}` fired, or
    #: `nora_tool_calls_total{tool=...}` did NOT (the tool body never ran).
    #: `None` is not a real state this harness produces — `run_case` always
    #: sets it — but the type stays optional so a case assembled by hand
    #: elsewhere (`test_the_deterministic_evaluators.py`) is not forced to
    #: invent one it does not have.
    metrics: Metrics | None = None


@dataclass
class Case:
    name: str
    input: str
    expected_output: str | None = None
    trigger: bool = True
    prefill_sufficient: bool = True
    seed: dict | None = None
    #: How many times to run this case. `1` is one draw of a stochastic
    #: process, and a suite of one-draw cases reports a number that is not
    #: reproducible: a case can speak on one draw and stay silent on the next
    #: while the aggregate looks stable only because the other cases are
    #: saturated at silence.
    sample: int = 1

    @classmethod
    def from_dict(cls, raw: dict) -> Case:
        meta = raw.get("metadata") or {}
        return cls(
            name=raw["name"],
            input=raw["input"],
            expected_output=raw.get("expected_output"),
            trigger=bool(meta.get("trigger", True)),
            prefill_sufficient=bool(meta.get("prefill_sufficient", True)),
            seed=raw.get("seed"),
            sample=int(raw.get("sample", 1)),
        )


def load_cases(path: Path | str) -> list[Case]:
    """`yaml.safe_load` a case file into `Case`s. An empty/missing file yields []."""
    raw = yaml.safe_load(Path(path).read_text()) or []
    return [Case.from_dict(item) for item in raw]


async def _drain(background) -> None:
    """Await every background task spawned so far: both pipelines' spawns are
    wired to this one `background.spawn` by
    `tests.offline_pipeline.build_offline_pipeline`, including tasks spawned by
    tasks that are themselves still in flight.

    Mirrors `tests/integration/harness.py::Harness.drain` exactly (same
    `asyncio.sleep(0)`-after-`gather` shape, for the same reason: a task's own
    coroutine can be reported `done()` before its `add_done_callback` discard
    runs, since done-callbacks are delivered via `call_soon` one loop tick
    later). Deliberately NOT `BackgroundTasks.cancel_all()` — that cancels
    outstanding tasks rather than letting them finish.
    """
    while background._tasks:
        pending = list(background._tasks)
        await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.sleep(0)


# The counters that carry a per-tool `tool` label, so a live call's tool NAME can
# be read back. `nora.agent.tools` does NOT record every tool through one series:
# native tools use `nora_tool_calls_total{tool,status}` (`_record`), but the
# room tools — member_list, member_search — use
# `nora_room_lookups_total{tool,status}` (`_record_room`), a
# SEPARATE series (`tests/test_tools.py::test_the_new_counter_never_double_counts_a
# _room_scoped_tool` pins the split, asserting `nora_tool_calls_total == 0` and
# `nora_room_lookups_total == 2` for a room tool). Reading only the first would be
# BLIND to the room tools of `SEED_INTENT_GRAPH`, silently false-PASSing
# a `NoSiblingLeakage` leak into them. `media_fetch` records
# `nora_media_fetch_total` which carries NO `tool` label and so cannot be
# reconstructed by name — it is deliberately not an intent-graph node, and
# `evals.evaluators.UNMEASURABLE_LIVE` + its guard test fail closed if one is added.
_TOOL_CALL_METRICS = ("nora_tool_calls_total", "nora_room_lookups_total")


def _stop_reason_from_metrics(metrics: Metrics) -> str | None:
    """How the agent loop ended, off `nora_llm_stop_reason_total{reason}`.

    One turn per `run_case`, so exactly one series is expected to have been
    incremented; if several are (a retry, a future multi-turn case), the one
    with the highest count wins and ties break alphabetically so the value is
    deterministic rather than dict-order-dependent. None when nothing recorded
    — a turn that faulted before the model was invoked has no stop reason, and
    inventing `"unknown"` would make that indistinguishable from a real one.
    """
    counts: dict[str, float] = {}
    for (name, labels), value in metrics.snapshot().items():
        if name == "nora_llm_stop_reason_total" and value:
            reason = dict(labels).get("reason", "")
            if reason:
                counts[reason] = counts.get(reason, 0.0) + value
    if not counts:
        return None
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def _silent_failures_from_metrics(metrics: Metrics) -> dict[str, int]:
    """Reasons recorded by the silent failure counter."""
    out: dict[str, int] = {}
    for (name, labels), value in metrics.snapshot().items():
        if name == "nora_silent_failures_total" and value:
            reason = dict(labels).get("reason", "")
            if reason:
                out[reason] = out.get(reason, 0) + int(value)
    return out


def _tool_calls_from_metrics(metrics: Metrics) -> list[str]:
    """Reconstruct which tools the LIVE model actually called, from the
    per-tool call counters (`_TOOL_CALL_METRICS`).

    In scripted mode the harness knows the tool sequence up front — it is what
    the script tries to call. A live run has no script, so the tool names are
    read back off the counters that record real invocations. This is a MULTISET,
    not an ordered trace: Prometheus counters carry a value per label set, not an
    event log, so a tool called twice appears as two list entries but the
    interleaving with other tools is lost. That is enough for the tool-CHOICE
    evaluators D2 grades ("did she reach for weather or location_read?"), which is the
    "same same but different" signal; a strict path-order evaluator would need a
    separate ordered trace and is out of scope here.

    `status` ("ok"/"refused"/"unavailable") is summed over on purpose: a call the
    tool BODY saw is a routing choice whether or not it succeeded — a `place_read`
    that refused a person name still reached for place_read. But this counts only
    calls that reached the tool body: a call `ReplyGuard` VETOES first (R-7 budget,
    an unknown/hallucinated name) records `nora_guard_vetoes_total{rule}` — NO
    `tool` label — and is invisible here. So the reconstructed count is a LOWER
    BOUND on attempts, capped by the ReplyGuard budgets: `ConvergesInBudget`
    therefore cannot see the worst flail (a tool hammered past its budget), and a
    journey budget ≥ a tool's guard budget can never fail on that tool. Good enough
    for tool-CHOICE grading, not for a true attempt count.
    """
    calls: list[str] = []
    for (name, labels), value in metrics.snapshot().items():
        if name not in _TOOL_CALL_METRICS:
            continue
        tool = dict(labels).get("tool")
        if tool is None:
            continue
        calls.extend([tool] * int(value))
    return calls


def _build_body(case: Case) -> str:
    """Prefix `case.input` with the trigger text for trigger cases (unless the author
    already embedded it plausibly in the message), pass no-trigger cases through as-is.
    """
    if not case.trigger:
        return case.input
    if TRIGGER_TEXT.lower() in case.input.lower():
        return case.input
    return f"{TRIGGER_TEXT} {case.input}"


async def run_case(
    case: Case, *, script: list[ScriptedTurn] | None = None, live: bool = False,
    effort: str | None = None, seed: ProductionSeed | None = None,
    skills_dir: str | Path | None = None, named_room: bool = False,
) -> Trajectory:
    """Run one eval `Case` through a real pipeline graph and return the resulting
    `Trajectory`.

    Two mutually exclusive drive modes:

    - **Scripted (default, `live=False`)** — `script` is the scripted model turn
      sequence (offline, no network — see module docstring). The tool names it
      *attempts* become `Trajectory.tool_calls`: in scripted mode we already know
      exactly which tools the script tries to call, whether or not `ReplyGuard`
      ends up vetoing any given call, and that's the simplest, most direct signal
      of "what did the model try to do" for the evaluators to grade.

    - **Live (`live=True`)** — drives Nora's REAL model
      (`tests.offline_eval_support.build_live_runner`, `cfg.llm`) through the same
      real pipeline, reaching the network. `script` is ignored. There is no
      scripted tool list to read, so `Trajectory.tool_calls` is reconstructed
      after the run from the `nora_tool_calls_total` metric the tools emit (see
      `_tool_calls_from_metrics` for the multiset-not-trace caveat). A live run
      needs the LLM key env set; `build_live_runner` raises otherwise.

      Live-only knobs:
      - `effort` overrides `cfg.llm.reasoning_effort` for THIS run (compare
        effort levels without rewriting config.toml; `build_live_runner`).
      - `seed` injects a read-only `ProductionSeed` snapshot into the fake
        stores, so the model sees a production-shaped prompt (real transcript
        rows, real Honcho cards/conclusions) while all writes stay fake.
      - `skills_dir` turns the DEC-50 on-demand skill layer ON, mirroring
        production's `cfg.doctrine.dir.parent / "skills"`. None (default)
        leaves it inert, so plain gate runs are unaffected.
    """
    turns = script or []
    tool_calls = [name for turn in turns for name, _ in turn.tool_calls]
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    if case.seed is not None:
        # Per-case seed — built nora-side so every tier row lands in
        # the eval unit (the footgun: unit-keyed rows seeded anywhere
        # else silently never render).
        seed = seed_from_dict(case.seed, now_ms=now_ms)

    cfg = load_eval_config((REPO_ROOT / "config.toml", REPO_ROOT / "config.example.toml"))
    metrics = Metrics()
    doctrine_store = DoctrineStore(
        DOCTRINE_DIR, strict=cfg.doctrine.strict, reload=cfg.doctrine.reload,
        canary=cfg.doctrine.canary, display_name=cfg.doctrine.display_name,
        trigger=cfg.engagement.trigger.text, language_hint=cfg.doctrine.language_hint,
        tool_names=TOOL_NAMES, metrics=metrics,
    )

    with tempfile.TemporaryDirectory(prefix="nora-eval-") as tmp:
        identity_path = Path(tmp) / "identity.toml"
        identity_path.write_text(_IDENTITY_TOML)
        persons = load_persons(identity_path)

        audit = FakeRecordStore()
        if seed is not None:
            # Production-shape start state: real transcript rows, so the model's
            # prompt LOOKS like production's without any of this run's writes
            # leaving the fakes. Rows are
            # seeded through the store's append-shaped in-memory list; they
            # must be transcript rows already remapped onto the eval room
            # (`_EVAL_GROUP_ID`), which `build_production_seed` does.
            for row in seed.recents:
                audit.rows.append({
                    "id": row.id, "platform": "signal",
                    "conversation_id": _EVAL_GROUP_ID,
                    "sender_id": row.sender_id, "sender_name": row.sender_name,
                    # The seed rows carry production's RESOLVED person id (the
                    # roster's canonical id, e.g. "miles") — never derived from
                    # sender_id, which is the raw platform id ("+852…", Discord
                    # snowflake) and would mis-resolve every seeded speaker.
                    "person_id": row.person_id,
                    "ts": row.ts, "body": row.body, "is_nora": row.is_nora,
                    "delivery_status": row.delivery_status,
                    "quoted_ts": row.quoted_ts, "raw_json": row.raw_json,
                    "media_json": row.media_json,
                })
        adapter = FakeAdapter()
        # Live mode swaps the scripted double for Nora's real, networked model;
        # everything else in the graph (db, memory, adapter) stays a fake, so a
        # live run measures the MODEL's behaviour against real doctrine+tools
        # without touching a real platform or store.
        runner = (
            build_live_runner(cfg, effort=effort, skills_dir=skills_dir)
            if live else FakeAgentRunner(turns)
        )
        # Live mode wires the canned backends so the routing gate's siblings
        # answer `ok` and a leak is a real choice, not a fallback artifact. Scripted
        # mode keeps the bare registry — its tool_calls come from the script.
        # `notes=` is what lets `note_read`/`note_search` answer. Without it
        # the note tools are registered against a `None` store and say
        # `unavailable`, so a seeded note reaches the prompt only as a
        # title-and-description index line and knowledge-cut twins cannot flip.
        # The typed observation Record, as production always wires it: an
        # eval room has no typed source evidence seeded (nothing in
        # `seed_from_dict` writes one — ProductionSeed never carries
        # production rows), so every read lands `nothing_found` over a REAL
        # store rather than `unavailable` for a missing one, which is the
        # shape production answers in an unpolled room.
        obs_store = FakeObservationStore()
        tool_registry = (
            build_eval_tool_registry(observations=obs_store)
            if live else None
        )
        # A named roster lets a scripted lookup measure a miss in a known room.
        roster = (
            FakeRosterSource(groups={_EVAL_GROUP_ID: (frozenset({_EVAL_MEMBER_ID}),)})
            if live or named_room else None
        )
        try:
            dispatcher, _engagement, background = build_offline_pipeline(
                cfg, adapter=adapter, audit=audit,
                access=IdentityAccess.for_files(persons, permissive_policy()),
                doctrine_store=doctrine_store, runner=runner, metrics=metrics,
                tool_registry=tool_registry, roster_source=roster,
                # The SAME store the registry above holds: production wires
                # one observation Record into both the assembler and the
                # tools, so the prompt and the tool answers never disagree.
                observations=obs_store,
            )
            body = _build_body(case)
            # Mirrors tests/integration/harness.py::_HandlerView.on_event: parse the
            # raw signal-cli-shaped event the same way SignalAdapter.listen() would
            # internally, then dispatch only if it parsed to something.
            message = await adapter.parse(group_event(body=body))
            if message is not None:
                await dispatcher.on_message(message)
            await _drain(background)
        finally:
            await audit.aclose()

        sent = list(adapter.texts)
        stop_reason = _stop_reason_from_metrics(metrics)
        silent_failures = _silent_failures_from_metrics(metrics)
        # WHAT ACTUALLY RAN, on both paths. Falling back to the names in the
        # SCRIPT would make every offline evaluator grade the script rather
        # than the run: `NoSendWithoutTrigger` would assert «reply_send called
        # 0 times» about a list the harness had been handed, and mutating
        # `nora.tag.is_tagged` to return True for every message would leave
        # `--suite no_trigger` green.
        #
        # A scripted turn drives the REAL tool registry, so the counters move
        # for it too — the same thing that made `stop_reason` readable offline.
        tool_calls = _tool_calls_from_metrics(metrics)
        return Trajectory(
            tool_calls=tool_calls,
            sent=sent,
            reply=sent[-1] if sent else None,
            prefill_sufficient=case.prefill_sufficient,
            stop_reason=stop_reason,
            silent_failures=silent_failures,
            metrics=metrics,
        )
