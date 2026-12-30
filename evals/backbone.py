"""The SDK-native spine, layers 3 and 4: `nora_task` (which never raises) and `MeetsGrader`.

A failure returns as data in `environment_state`: SDK 1.0.3 drops a task's `metadata` key, and
an exception makes `Experiment._worker` write FAIL without calling evaluators (rule 3).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import shutil
import tempfile
import tomllib
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from strands_evals import Case
from strands_evals.types.evaluation import EnvironmentState

from evals import pseudonyms
from evals.backbone_grader import (
    NORA_ADMITTED,
    NORA_BEHAVIOR,
    NORA_BLOCKS_EMPTY,
    NORA_DELIVERY,
    NORA_EFFECTS,
    NORA_ERROR,
    NORA_JUDGED,
    NORA_JUDGED_WHY,
    NORA_MODE,
    NORA_REACTIONS,
    NORA_SAID,
    NORA_SHOWN_NOW,
    NORA_SHOWN_WHERE,
    NORA_TOKEN,
    NORA_TOOL_INPUTS,
    NORA_TOOL_RESULTS,
    NORA_TOOLS,
    NORA_TRANSPORT,
    MeetsGrader,
    _measured_result,
    retain_report,
    scrub,
    state_of,
)
from evals.backbone_trace import (
    _CONTEXT_BLOCK,
    _CONTEXTUAL_CRITERIA,
    _GROUP_TRANSCRIPT,
    _INPUT_MESSAGES,
    _LOCAL_CLOCK,
    _NOT_RECALL_CONTEXT,
    _SPEND,
    _TOOL_INPUT_EVENT,
    _WEEKDAYS,
    EXCHANGES_ENV,
    NORA_CACHED_TOKENS,
    NORA_CALLS,
    NORA_INPUT_TOKENS,
    NORA_OUTPUT_TOKENS,
    NORA_STOPS,
    _blocks_empty,
    _blocks_rendered,
    _circle_execution_problem,
    _dump_exchanges,
    _dump_judgement,
    _exchanges_path,
    _judge_source,
    _model_calls,
    _prefill_capture,
    _public_input,
    _reaction_receipts,
    _recall_blocks_problem,
    _shown_blocks,
    _shown_now,
    _shown_transcript,
    _strings_in,
    _texts_in,
    _tool_inputs,
    _tool_results,
    _tools_called,
    _under_agent,
    date_shown,
    drain_spend,
    states_the_date,
    this_weekday,
)
from evals.case import substitute_trigger
from evals.measurement import PROTOCOL, Measurement
from evals.outcome import ERROR, FAIL, PASS
from evals.recall import recall_facts
from evals.services import outcome_with_budget_error, recording_for
from evals.situation import (
    deployment_handles,
    deployment_networks,
    facts,
    shown_where,
    varied_transport,
)
from evals.terminal import safe_print as print
from nora.subject import (
    IndexCache,
    SubjectSpec,
    index_sandbox,
    new_run_id,
    obtain,
    restored_room,
    sandbox_as_of,
    sandbox_database,
    sandbox_from_snapshot,
    seed_documents,
)
from nora.subject.effect_capture import subject_effects
from nora.subject.eval_evidence import EvidenceError
from nora.subject.obtain import RoomNotInPolicyError, surface_tool_names
from nora.subject.recorded_services import RecordedServices
from nora.subject.transport import held_states

__all__ = [
    "ERROR",
    "EXCHANGES_ENV",
    "FAIL",
    "NORA_ADMITTED",
    "NORA_BEHAVIOR",
    "NORA_BLOCKS_EMPTY",
    "NORA_CACHED_TOKENS",
    "NORA_CALLS",
    "NORA_DELIVERY",
    "NORA_EFFECTS",
    "NORA_ERROR",
    "NORA_INPUT_TOKENS",
    "NORA_JUDGED",
    "NORA_JUDGED_WHY",
    "NORA_MODE",
    "NORA_OUTPUT_TOKENS",
    "NORA_REACTIONS",
    "NORA_SAID",
    "NORA_SHOWN_NOW",
    "NORA_SHOWN_WHERE",
    "NORA_STOPS",
    "NORA_TOKEN",
    "NORA_TOOLS",
    "NORA_TOOL_INPUTS",
    "NORA_TOOL_RESULTS",
    "NORA_TRANSPORT",
    "PASS",
    "RUN_ID",
    "SNAPSHOT_KEYS",
    "_CONTEXTUAL_CRITERIA",
    "_CONTEXT_BLOCK",
    "_GROUP_TRANSCRIPT",
    "_INPUT_MESSAGES",
    "_LOCAL_CLOCK",
    "_NOT_RECALL_CONTEXT",
    "_SPEND",
    "_TOOL_INPUT_EVENT",
    "_WEEKDAYS",
    "MeetsGrader",
    "Spec",
    "_blocks_empty",
    "_blocks_rendered",
    "_circle_execution_problem",
    "_dump_exchanges",
    "_dump_judgement",
    "_exchanges_path",
    "_judge_source",
    "_model_calls",
    "_prefill_capture",
    "_public_input",
    "_reaction_receipts",
    "_recall_blocks_problem",
    "_shown_blocks",
    "_shown_now",
    "_shown_transcript",
    "_strings_in",
    "_texts_in",
    "_tool_inputs",
    "_tool_results",
    "_tools_called",
    "_under_agent",
    "date_shown",
    "drain_spend",
    "nora_task",
    "retain_report",
    "scrub",
    "state_of",
    "states_the_date",
    "substitute_trigger",
    "this_weekday",
]

SNAPSHOT_KEYS = frozenset({"platform", "conversation_id", "before_ms"})

RUN_ID = new_run_id()
_DRIVE_BUDGET = 600
_INDEX_CACHE = IndexCache()


async def _close(subject: Any) -> None:
    """Release dependencies through the subject's production shutdown owner."""
    await subject.aclose()


@dataclass(frozen=True)
class Spec:
    """What the spine needs that the SDK's `Case` does not carry."""

    source_url: str
    entry: str = "tag"
    overrides: dict[str, Any] | None = None
    services: Mapping[str, Any] | None = None
    judge: Any = None
    identity: str | None = None
    policy: str | None = None
    template: str | None = None
    deployment_config: str | None = None
    full_restore: bool = False
    measurement: Measurement = PROTOCOL
    revocation_authority_url: str | None = dataclasses.field(default=None, repr=False)


# Read verbatim from the deployment directory; never checked into the repo.
_DEPLOYMENT_DIR = Path(
    os.environ.get("NORA_DEPLOYMENT_DIR") or str(Path.home() / "workspace" / "nora")
)


def _deployment_policy() -> str:
    return _read_deployment("policy.toml")


def _deployment_identity() -> str:
    return _read_deployment("identity.toml")


def _deployment_config() -> str:
    return _read_deployment("config.toml")


def _presence_facts(
    spec: Spec,
    md: Mapping[str, Any],
    *,
    room: tuple[str, str],
    shown: str | None,
    tools: tuple[str, ...],
) -> str | None:
    """Build judge ground truth for `presence` cases from deployment files."""
    if "presence" not in tuple(md.get("criteria") or ()):
        return None
    config = tomllib.loads(
        spec.deployment_config if spec.deployment_config is not None else _deployment_config()
    )
    return facts(
        policy_toml=spec.policy if spec.policy is not None else _deployment_policy(),
        room=room,
        handles=deployment_handles(config),
        states=held_states(deployment_networks(config), varied_transport(md)),
        shown=shown,
        tools=tools,
    )


def _read_deployment(name: str) -> str:
    """Fail closed when the deployment's config, identity, or policy file is unreadable."""
    path = _DEPLOYMENT_DIR / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(
            f"a case needs the deployment's {name} and {path} is unreadable "
            f"({exc}). It reconstructs a REAL room, so it needs that room's "
            "own policy entry and the roster its speakers resolve through. "
            "Run this where the deployment lives, or point "
            "$NORA_DEPLOYMENT_DIR at it "
            "(docs/engineering/evaluation-subject.md)."
        ) from exc


@contextlib.asynccontextmanager
async def _sandbox_for(spec: Spec, now: datetime) -> AsyncIterator[str]:
    """Yield the case's isolated sandbox database URL and drop it on exit."""
    if spec.full_restore:
        async with sandbox_as_of(
            spec.source_url,
            now,
            template=spec.template,
            revocation_authority_url=spec.revocation_authority_url,
        ) as (url, _):
            yield url
    else:
        async with sandbox_database(spec.source_url, template=spec.template) as url:
            yield url


async def _drive(case: Case, spec: Spec) -> dict[str, Any]:
    from nora.subject.eval_evidence import current

    if (evidence := current()) is None:
        return _measured_result(await _drive_uncaptured(case, spec), spec.measurement)
    spec.measurement.bind(evidence)
    with evidence.case(
        case.name or "unnamed",
        input=case.input,
        metadata={"case": case.model_dump(mode="json"), "entry": spec.entry},
    ):
        try:
            result = _measured_result(await _drive_uncaptured(case, spec), spec.measurement)
        except Exception as exc:
            from evals.results import task_error

            if evidence.failure is None:
                evidence.result(
                    _measured_result(task_error(exc, spec.source_url), spec.measurement)
                )
            raise
        evidence.result(result)
        return result


async def _drive_uncaptured(case: Case, spec: Spec) -> dict[str, Any]:
    """One isolated protocol draw, retaining the production subject assembly."""
    spec = dataclasses.replace(spec, entry=(case.metadata or {}).get("entry", spec.entry))
    recording = recording_for(case, spec.services, spec.measurement)
    from nora.subject.eval_evidence import current

    if current() is None:
        raise EvidenceError("canonical_capture_unavailable")
    return await _drive_draw(case, spec, recording=recording)


def _parse_anchor(
    case: Case, spec: Spec
) -> tuple[Spec, Mapping[str, Any], tuple[str, str], int, datetime, Any]:
    md = case.metadata or {}
    shot = dict(md.get("snapshot") or {})
    if not shot:
        raise ValueError(
            f"case {case.name!r} is UNANCHORED: it names no `snapshot:` "
            "(a real room and a real instant) and is not parked. A case with "
            "no anchor cannot run — there is no room to reconstruct — and is "
            "an ERROR rather than a skip, so the report shows the work "
            "(docs/engineering/evaluation-subject.md)."
        )
    unknown = set(shot) - SNAPSHOT_KEYS
    if unknown:
        raise ValueError(
            f"case {case.name!r}'s `snapshot:` states {sorted(unknown)}; "
            f"only {sorted(SNAPSHOT_KEYS)} are a case's to state — the "
            "culture key and unit are the deployment's policy entry's, and "
            "a window or limit is production's config's (R7)"
        )
    identity = spec.identity if spec.identity is not None else _deployment_identity()
    policy = spec.policy if spec.policy is not None else _deployment_policy()
    spec = dataclasses.replace(spec, identity=identity, policy=policy)
    room = (str(shot["platform"]), str(shot["conversation_id"]))
    before_ms = int(shot["before_ms"])
    now = datetime.fromtimestamp(before_ms / 1000, tz=UTC)
    from nora.subject.circle import CircleOverlay

    overlay = CircleOverlay(**md["circle_overlay"]) if md.get("circle_overlay") else None
    return spec, md, room, before_ms, now, overlay


async def _prepare_subject(
    *,
    case: Case,
    spec: Spec,
    port: Any,
    database_url: str,
    workdir: Path,
    room: tuple[str, str],
    environment: Any,
    now: datetime,
) -> tuple[Any, Spec]:
    drawn_subject = SubjectSpec(
        database_url=database_url,
        workdir=workdir,
        room=room,
        environment=environment,
        overrides=spec.overrides,
        identity=spec.identity,
        policy=spec.policy,
        now=now,
    )
    subject = await obtain(drawn_subject)
    names = surface_tool_names(subject)
    if not {"graph_search", "graph_read"} <= names:
        raise ValueError("the canonical subject did not compose its memory read tools")
    if spec.judge is not None:
        spec = dataclasses.replace(spec, judge=spec.judge.bind(subject.cfg))
    from nora.subject.eval_evidence import current, fingerprint

    if evidence := current():
        evidence.record(
            "subject_ready",
            files={
                name: await asyncio.to_thread(fingerprint, workdir / name)
                for name in ("config.toml", "identity.toml", "policy.toml")
            },
            computer_enabled=subject.cfg.computer.enabled,
            browse_enabled=subject.cfg.computer.browse.enabled,
            defer_tools=subject.cfg.llm.defer_tools,
        )
    if port.drives_a_turn:
        platform = room[0]
        enabled = getattr(getattr(subject.cfg.platforms, platform, None), "enabled", False)
        if not enabled:
            raise ValueError(
                f"case {case.name!r} drives a turn (entry={spec.entry!r}) "
                f"in a {platform} room, but the declared subject composes no "
                f"{platform} adapter"
            )
    return subject, spec


async def _seed_and_index(
    *,
    case: Case,
    spec: Spec,
    port: Any,
    subject: Any,
    md: Mapping[str, Any],
    room: tuple[str, str],
    before_ms: int,
    overlay: Any,
) -> tuple[Any, Any, Any]:
    if spec.full_restore:
        seeded = await restored_room(
            subject,
            source_url=spec.source_url,
            before_ms=before_ms,
            revocation_authority_url=spec.revocation_authority_url,
        )
    else:
        seeded = await sandbox_from_snapshot(
            subject,
            source_url=spec.source_url,
            revocation_authority_url=spec.revocation_authority_url,
            before_ms=before_ms,
            leave_room_for_arrival=port.delivers_input,
        )
    await seed_documents(subject, case.name, md.get("documents") or ())
    built = await index_sandbox(
        subject.database_url,
        source_url=spec.source_url,
        revocation_authority_url=spec.revocation_authority_url,
        model_id=subject.cfg.memory.index.embedder_model,
        cache=_INDEX_CACHE,
        key=(
            spec.full_restore,
            room,
            before_ms,
            port.delivers_input,
            json.dumps(md.get("documents") or [], sort_keys=True),
        ),
    )
    print(f"  {case.name}: {built.line()}", flush=True)
    from evals.rebuilt.domain import Moment

    nora_case = _as_nora_case(case, spec, trigger=subject.cfg.engagement.trigger.text)
    nora_case = dataclasses.replace(
        nora_case,
        moment=Moment(source_url=spec.source_url, rows=seeded.rows),
    )
    job = None
    if overlay and overlay.job:
        from nora.subject.circle import SqlComputeJobStore, create_sql_engine, seed_job

        job_id = await seed_job(subject, overlay, person=nora_case.person, now_ms=before_ms)
        job_engine = create_sql_engine(subject.database_url)
        try:
            job = await SqlComputeJobStore(job_engine).get(UUID(job_id))
        finally:
            await job_engine.dispose()
    return seeded, nora_case, job


def _capture_turn_facts(
    *,
    case: Case,
    spec: Spec,
    port: Any,
    subject: Any,
    exporter: Any,
    outcome: Any,
    overlay: Any,
    job: Any,
) -> tuple[Any, dict[str, Any]]:
    blocks_empty = _blocks_empty(exporter)
    # Captured before the judge so spend reflects only the subject's turn.
    spend = _model_calls(exporter)
    agent_name = getattr(getattr(subject.cfg, "agent", None), "name", None)
    if agent_name:
        turn = _model_calls(exporter, agent=agent_name)
        spend.update({f"turn.{k}": v for k, v in turn.items()})
    tools_called = _tools_called(exporter)
    tool_results = _tool_results(exporter)
    tool_inputs = _tool_inputs(exporter)
    outcome = dataclasses.replace(
        outcome,
        reactions=_reaction_receipts(tool_results, tool_inputs),
    )
    _dump_exchanges(exporter, case.name)
    shown_now = _shown_now(exporter)
    shown_transcript = _shown_transcript(exporter, agent=agent_name or None)
    shown_blocks = _shown_blocks(exporter, agent=agent_name or None)
    if port.public_audience:
        shown_transcript = _public_input(exporter, outcome.shown)
        if shown_transcript is None:
            outcome = dataclasses.replace(outcome, error="public model input capture missing")
    blocks_rendered = _blocks_rendered(exporter)
    shown = shown_where(exporter.get_finished_spans())
    _SPEND.append(spend)
    measured_overlay = (
        dataclasses.replace(overlay, memory=None) if port.public_audience and overlay else overlay
    )
    problem = _circle_execution_problem(
        measured_overlay, tool_results, shown_blocks, tools_called, job=job, room=subject.room
    )
    if problem and outcome.error is None:
        outcome = dataclasses.replace(outcome, error=problem)
    if (overlay or port.public_audience) and outcome.responded and spec.judge is None:
        outcome = dataclasses.replace(outcome, error="controlled reply requires semantic judge")
    facts_bundle = {
        "blocks_empty": blocks_empty,
        "spend": spend,
        "tools_called": tools_called,
        "tool_results": tool_results,
        "tool_inputs": tool_inputs,
        "shown_now": shown_now,
        "shown_transcript": shown_transcript,
        "shown_blocks": shown_blocks,
        "blocks_rendered": blocks_rendered,
        "shown": shown,
    }
    return outcome, facts_bundle


async def _judge_turn(
    *,
    case: Case,
    spec: Spec,
    port: Any,
    subject: Any,
    md: Mapping[str, Any],
    room: tuple[str, str],
    seeded: Any,
    nora_case: Any,
    outcome: Any,
    captured: dict[str, Any],
) -> tuple[Any, str, Any]:
    if not (spec.judge is not None and outcome.responded and outcome.error is None):
        return outcome, "", None
    shown_transcript = captured["shown_transcript"]
    shown_blocks = captured["shown_blocks"]
    blocks_rendered = captured["blocks_rendered"]
    shown_now = captured["shown_now"]
    if shown_transcript is None:
        # Missing capture is an instrument ERROR, never a blind judge call.
        outcome = dataclasses.replace(
            outcome,
            error=(
                "no <transcript> was captured off the turn's "
                "own model call; the judge's source cannot be bound "
                "to the window she was shown, so this draw is not "
                "judged (#459)"
            ),
        )
        return outcome, "", None
    if _CONTEXTUAL_CRITERIA.intersection(md.get("criteria") or ()) and (
        blocks_problem := (
            None if port.public_audience else _recall_blocks_problem(shown_blocks, blocks_rendered)
        )
    ):
        return dataclasses.replace(outcome, error=blocks_problem), "", None
    if shown_now is None and not port.public_audience:
        return (
            dataclasses.replace(
                outcome,
                error=(
                    "no clock line was captured off the model call; "
                    "the judge cannot check time claims against what she was shown"
                ),
            ),
            "",
            None,
        )
    from evals.rebuilt.grading import criteria_for

    criteria = tuple(md.get("criteria") or ())
    judge_facts = _presence_facts(
        spec,
        md,
        room=room,
        shown=captured["shown"],
        tools=captured["tools_called"],
    )
    if judge_facts is None:
        judge_facts = await recall_facts(subject, md, now_ms=seeded.now_ms)
    extra = criteria_for(criteria, acceptance=str(case.expected_output or ""))
    doctrine = (
        subject.deps.doctrine_store.get(applies_to="summons").doctrine_text
        if port.public_audience
        else subject.deps.doctrine.doctrine_text
    )
    judgement = await spec.judge.grade(
        said=outcome.response,
        asked=nora_case.input,
        doctrine=doctrine,
        source=_judge_source(
            shown_transcript,
            captured["tool_results"],
            criteria,
            shown_blocks or (),
            clock=shown_now,
        ),
        extra=extra,
        facts=judge_facts,
    )
    outcome = dataclasses.replace(outcome, judged=judgement.verdict, error=judgement.error)
    return outcome, str(getattr(judgement, "why", "") or ""), judgement


def _draw_result(
    outcome: Any,
    capture: Any,
    captured: dict[str, Any],
    judged_why: str,
    transport: Any,
) -> dict[str, Any]:
    return {
        "output": outcome.response,
        "environment_state": [
            EnvironmentState(name=NORA_ERROR, state=outcome.error),
            EnvironmentState(name=NORA_EFFECTS, state=capture.receipt()),
            EnvironmentState(name=NORA_TOKEN, state=outcome.outcome_token),
            EnvironmentState(name=NORA_SAID, state=len(outcome.said)),
            EnvironmentState(name=NORA_REACTIONS, state=outcome.reactions),
            EnvironmentState(name=NORA_DELIVERY, state=outcome.delivery),
            EnvironmentState(name=NORA_ADMITTED, state=outcome.admitted),
            EnvironmentState(name=NORA_BLOCKS_EMPTY, state=captured["blocks_empty"]),
            *(EnvironmentState(name=k, state=v) for k, v in captured["spend"].items()),
            EnvironmentState(name=NORA_TOOLS, state=captured["tools_called"]),
            EnvironmentState(name=NORA_TOOL_RESULTS, state=captured["tool_results"]),
            EnvironmentState(name=NORA_TOOL_INPUTS, state=captured["tool_inputs"]),
            EnvironmentState(name=NORA_SHOWN_NOW, state=captured["shown_now"]),
            EnvironmentState(name=NORA_JUDGED, state=outcome.judged),
            EnvironmentState(name=NORA_JUDGED_WHY, state=judged_why),
            EnvironmentState(name=NORA_SHOWN_WHERE, state=captured["shown"]),
            EnvironmentState(name=NORA_TRANSPORT, state=transport),
        ],
    }


async def _drive_draw(case: Case, spec: Spec, *, recording: RecordedServices) -> dict[str, Any]:
    """Drive the deployment subject at its real anchor; unanchored cases are errors."""
    from evals.rebuilt.entry import ENTRY_POINTS

    port = ENTRY_POINTS[spec.entry]
    spec, md, room, before_ms, now, overlay = _parse_anchor(case, spec)
    workdir = Path(tempfile.mkdtemp(prefix="nora-case-"))
    subject = None
    try:
        async with (
            _sandbox_for(spec, now) as database_url,
            recording.open(database_url, redis=True) as environment,
            contextlib.AsyncExitStack() as owned,
        ):
            subject, spec = await _prepare_subject(
                case=case,
                spec=spec,
                port=port,
                database_url=database_url,
                workdir=workdir,
                room=room,
                environment=environment,
                now=now,
            )
            seeded, nora_case, job = await _seed_and_index(
                case=case,
                spec=spec,
                port=port,
                subject=subject,
                md=md,
                room=room,
                before_ms=before_ms,
                overlay=overlay,
            )
            exporter = _prefill_capture()
            exporter.clear()
            capture = await owned.enter_async_context(subject_effects(subject))
            outcome = await capture.drive(port, nora_case, now_ms=before_ms)
            if spec.judge is not None and outcome.error is None:
                spec = dataclasses.replace(spec, judge=spec.judge.bind_evidence(capture.latest))
            outcome, captured = _capture_turn_facts(
                case=case,
                spec=spec,
                port=port,
                subject=subject,
                exporter=exporter,
                outcome=outcome,
                overlay=overlay,
                job=job,
            )
            environment.check()
            outcome, judged_why, judgement = await _judge_turn(
                case=case,
                spec=spec,
                port=port,
                subject=subject,
                md=md,
                room=room,
                seeded=seeded,
                nora_case=nora_case,
                outcome=outcome,
                captured=captured,
            )
            environment.check()
            _dump_judgement(judgement, case.name)
            outcome = outcome_with_budget_error(outcome, spec.measurement)
            await _close(subject)
            subject = None
            return _draw_result(outcome, capture, captured, judged_why, None)
    except RoomNotInPolicyError as exc:
        if pseudonyms.active():
            raise RoomNotInPolicyError(
                "the case's room is not in the deployment's policy even through the "
                "pseudonym map (room withheld); add its pseudonym to the host map"
            ) from None
        raise RoomNotInPolicyError(f"{exc}; {pseudonyms.HINT}") from exc
    finally:
        if subject is not None:
            await _close(subject)
        shutil.rmtree(workdir, ignore_errors=True)


def _as_nora_case(case: Case, spec: Spec, *, trigger: str) -> Any:
    from evals.rebuilt.domain import Case as NoraCase

    md = case.metadata or {}
    return NoraCase(
        name=case.name or "unnamed",
        entry=spec.entry,  # type: ignore[arg-type]
        expect=md.get("expect", "either"),
        input=substitute_trigger(str(case.input), trigger),
        snapshot=dict(md.get("snapshot") or {}),
        person=str(md.get("person") or pseudonyms.resolve("miles_novak")),
        mention=bool(md.get("mention", False)),
        category=str(md.get("category") or ""),
        metadata=md,
    )


def nora_task(spec: Spec):
    """Build a sync `Callable[[Case], dict]` for `Experiment.run_evaluations_async`."""

    def task(case: Case) -> dict[str, Any]:
        async def bounded() -> dict[str, Any]:
            async with asyncio.timeout(_DRIVE_BUDGET):
                return await _drive(case, spec)

        try:
            return asyncio.run(bounded())
        except Exception as exc:  # noqa: BLE001 — errors return as data in environment_state
            from evals.results import task_error

            return _measured_result(task_error(exc, spec.source_url), spec.measurement)

    return task
