"""The native SDK lifecycle keeps its SQL-effect custody end to end."""

from __future__ import annotations

import json

import httpx
import pytest
from openai import AsyncOpenAI
from strands_evals import Case, Experiment

from evals import backbone
from evals.backbone import MeetsGrader, Spec, nora_task
from evals.rebuilt.domain import Outcome
from evals.rebuilt.entry import ENTRY_POINTS, EntryPoint
from evals.rebuilt.grading import Judge
from nora.app.fire import SENT
from nora.infra.sql import create_sql_engine
from nora.infra.sql.notes import SqlNoteStore
from nora.subject import effect_capture as effects_mod
from nora.subject.effect_capture import subject_effects
from nora.subject.eval_evidence import read_events
from nora.subject.obtain import SubjectSpec, build_config, default_policy, obtain
from tests.integration.subject.test_sdk_recorded_caller import (
    NOW,
    recording,
    state_of_from_row,
)
from tests.integration.subject.test_sdk_recorded_caller import (
    sdk_evidence as sdk_evidence,
)
from tests.sandbox_fixtures import Knowledge, OfflineSubjectServices, seed_source


async def _write_note(subject, marker: str, now_ms: int) -> str:
    """One scoped SQL effect the lifecycle read must attribute to this drive."""
    engine = create_sql_engine(subject.database_url)
    try:
        note = await SqlNoteStore(engine).create(
            unit=subject.unit,
            title=f"Generated lifecycle {marker}",
            description=f"Generated description {marker}",
            uncertainty=f"Generated uncertainty {marker}",
            closing_condition=f"Generated closing condition {marker}",
            established_in=subject.room[1],
            body=f"Generated lifecycle body {marker}",
            established_by="generated-sdk-control",
            now_ms=now_ms,
            anchor_date=20330518,
        )
        return note.id
    finally:
        await engine.dispose()


class _LifecyclePort:
    """A test double at the entry-point seam that writes one scoped SQL effect."""

    def __init__(self) -> None:
        self.count = 0

    async def drive(self, subject, case, *, now_ms: int) -> Outcome:
        self.count += 1
        self.last_note_id = await _write_note(subject, str(self.count), now_ms)
        return Outcome(admitted=True, said=("Generated lifecycle reply",), outcome_token=SENT)


def _lifecycle_case(name: str = "generated-lifecycle") -> Case:
    return Case(name=name, input="Generated lifecycle input", metadata={
        "expect": "either",
        "snapshot": {"platform": "signal", "conversation_id": "g1", "before_ms": NOW},
    })


async def _seed(clean_pg_url, pg_template, tmp_path):
    return await seed_source(
        clean_pg_url,
        tmp_path,
        Knowledge(transcript=("Generated earlier lifecycle conversation",)),
        template=pg_template,
        room=("signal", "g1"),
        before_ms=NOW,
    )


@pytest.mark.fresh_database
async def test_repeat_drives_use_independent_sql_boundaries(
    clean_pg_url, pg_template, tmp_path, monkeypatch, sdk_evidence,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    source = await _seed(clean_pg_url, pg_template, tmp_path)
    async with OfflineSubjectServices().open(clean_pg_url, redis=True) as environment:
        subject = await obtain(SubjectSpec(
            database_url=source.url,
            workdir=tmp_path / "repeat-drive",
            room=source.room,
            environment=environment,
            policy=source.policy,
            identity=source.identity,
        ))
        try:
            port = _LifecyclePort()
            first_id = second_id = None
            with sdk_evidence.case("repeat-boundaries", input="generated", metadata={}):
                async with subject_effects(subject) as capture:
                    await capture.drive(port, _lifecycle_case("repeat-boundaries"), now_ms=NOW)
                    first_id = port.last_note_id
                    await capture.drive(port, _lifecycle_case("repeat-boundaries"), now_ms=NOW + 1)
                    second_id = port.last_note_id
            first, second = capture.receipt()["drives"]
            assert first_id in json.dumps(first)
            assert first_id not in json.dumps(second)
            assert second_id in json.dumps(second)
            assert second_id not in json.dumps(first)
        finally:
            await subject.aclose()


@pytest.mark.parametrize("broken", [False, True])
async def test_native_sdk_report_and_error_result_retain_lifecycle_custody(
    clean_pg_url,
    pg_template,
    evaluation_config,
    tmp_path,
    monkeypatch,
    broken,
    sdk_evidence,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    source = await _seed(clean_pg_url, pg_template, tmp_path)
    overrides = {
        "platforms.signal.enabled": True,
        "platforms.signal.mode": "bridge",
        "participation.enabled": True,
        "relevance_gate.enabled": True,
    }
    cfg = build_config(SubjectSpec(
        database_url=clean_pg_url,
        workdir=tmp_path / "declared",
        overrides=overrides,
    ))
    reader = effects_mod.read_effects

    async def read(*args, **kwargs):
        if broken:
            raise RuntimeError("generated reader outage")
        return await reader(*args, **kwargs)

    monkeypatch.setattr(effects_mod, "read_effects", read)
    port = _LifecyclePort()
    monkeypatch.setitem(ENTRY_POINTS, "tag", EntryPoint(drive=port.drive))
    case = _lifecycle_case("generated-lifecycle-error" if broken else "generated-lifecycle")
    spec = Spec(
        revocation_authority_url=source.url, source_url=source.url,
        entry="tag",
        identity=source.identity,
        policy=default_policy(source.room),
        overrides=overrides,
        services={case.name: recording(cfg, model_responses=[])},
    )
    report = await Experiment(cases=[case], evaluators=[MeetsGrader()]).run_evaluations_async(
        task=nora_task(spec), max_workers=1,
    )
    row = report.cases[0]
    effects = state_of_from_row(row, backbone.NORA_EFFECTS)
    error = state_of_from_row(row, backbone.NORA_ERROR)
    events = read_events(sdk_evidence.path)
    if broken:
        assert "canonical_lifecycle_unavailable" in error
        assert report.detailed_results[0][0].label == "ERROR"
        result = next(e for e in events if e["kind"] == "case_result")
        assert "canonical_lifecycle_unavailable" in str(result["result"])
        sdk_evidence.record("expected_invalid_capture")
        return
    assert error is None
    assert report.detailed_results[0][0].label == "PASS"
    assert effects["status"] == "observed"
    assert port.last_note_id in json.dumps(effects)


async def test_the_judge_input_retains_the_exact_lifecycle_block(
    tmp_path, monkeypatch, sdk_evidence,
):
    effects = {
        "status": "observed",
        "items": [{"kind": "note", "marker": "canonical-lifecycle-marker"}],
        "tools": [],
    }
    judge = Judge(
        base_url="https://generated.invalid/v1",
        model="generated-judge",
        samples=1,
    ).bind_evidence(effects)
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        content = body["messages"][0]["content"]
        assert "post_execution_effects" in content
        assert "canonical-lifecycle-marker" in content
        return httpx.Response(200, json={
            "id": "generated-completion",
            "object": "chat.completion",
            "created": 1,
            "model": body["model"],
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps([{
                    "criterion": "no_overreach_or_fabrication",
                    "score": 1,
                    "confidence": 1,
                    "rationale": "Generated support",
                }])},
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        })

    monkeypatch.setattr(Judge, "_endpoint", lambda self: (
        "https://generated.invalid/v1", "generated-key", self.model,
    ))
    monkeypatch.setattr(Judge, "_client", lambda self: AsyncOpenAI(
        base_url="https://generated.invalid/v1",
        api_key="generated-key",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    ))
    judgement = await judge.grade(
        said="Generated answer",
        asked="Generated question",
        doctrine="Generated rule",
    )
    assert judgement.verdict == "PASS"
    assert len(requests) == 1
