"""Expectation dispatch: checks first, judge only where the stimulus's checks held."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from evals.case import Expectation, load_corpus
from evals.checks import CheckResult
from evals.dispatch import Measured, dispatch, is_read_only_tool, whole_trial
from evals.judge import CanonicalJudge, JudgeResult, render_user_input
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from evals.projection import MAX_PROJECTION_BYTES, projection_budget
from evals.projection_schema import EvidenceItem, Projection
from evals.rollup import roll_up
from evals.rubrics import Rubric, load_rubrics
from evals.window_stimulus import note_message_ids
from nora.agent.catalog import NATIVE_TOOLS
from nora.subject.url_world import UrlWorld

CORPORA = Path(__file__).resolve().parents[2] / "evals" / "corpora"
RUBRICS = {"generated-rubric": Rubric("Generated criterion.", ("controls",))}
NOW = 1_700_000_000_000


class RecordingJudge:
    """Answers from the projection it was shown: `not_met` when the stimulus says so."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.projections: list[Projection] = []
        self.budgets: list[int | None] = []

    async def judge(
        self, criterion: str, projection: Projection, *, max_input_bytes: int | None = None,
    ) -> JudgeResult:
        assert projection.stimulus is not None
        self.calls.append((criterion, projection.stimulus.text))
        self.projections.append(projection)
        self.budgets.append(max_input_bytes)
        verdict = "not_met" if "bad" in projection.stimulus.text else "met"
        return JudgeResult(verdict, "generated", (projection.final.citation,),
                           served_model="generated-judge")


def _projection(name: str, outcome: tuple[tuple[str, str], ...], *, did=(), happened=()):
    return Projection(
        scope=(), stimulus=EvidenceItem(f"bnd:{name}", name), shown=(), facts=(),
        did=tuple(did), happened=tuple(happened),
        outcome=EvidenceItem(f"bnd:{name}:out", "{}", outcome),
        final=EvidenceItem(f"bnd:{name}:final", ""), earlier=(),
    )


def _tool(name: str, *, status: str | None = None) -> EvidenceItem:
    fields = (("type", "tool"), ("tool", name), *([("status", status)] if status else []))
    return EvidenceItem(f"sp:{name}", '{"attributes":{},"events":[]}', fields)


DELIVERED = (("type", "delivery"), ("state", "delivered"))
SILENT = (("type", "silence"), ("reason", "no_trigger"))


def _row(at, kind=None, judge=None, note=None, **spec):
    return Expectation(at, kind, judge, note, spec)


async def test_a_failed_check_skips_the_judge_for_its_stimulus():
    judge = RecordingJudge()
    measured = {"a": Measured(_projection("a", DELIVERED), NOW)}
    expect = [_row("a", "outcome", **{"is": "silent:no_trigger"}),
              _row("a", judge="generated-rubric")]
    checked, judged = await dispatch(expect, measured, judge, RUBRICS, url_world=UrlWorld(None))
    assert [result.verdict for result in checked] == [FAIL]
    assert judged == () and judge.calls == []


async def test_a_passing_silent_outcome_still_calls_the_judge_with_rubric_and_note():
    judge = RecordingJudge()
    measured = {"a": Measured(_projection("a", SILENT), NOW)}
    expect = [_row("a", "outcome", **{"is": "silent:no_trigger"}),
              _row("a", judge="generated-rubric", note="generated note")]
    checked, judged = await dispatch(expect, measured, judge, RUBRICS, url_world=UrlWorld(None))
    assert [result.verdict for result in checked] == [PASS]
    assert [result.verdict for result in judged] == ["met"]
    assert judge.calls == [("Generated criterion.\n\ngenerated note", "a")]


async def test_a_failed_check_at_one_stimulus_leaves_another_stimulus_judged():
    judge = RecordingJudge()
    measured = {"a": Measured(_projection("a", DELIVERED), NOW),
                "b": Measured(_projection("b", SILENT), NOW)}
    expect = [_row("a", "outcome", **{"is": "silent:no_trigger"}),
              _row("a", judge="generated-rubric"), _row("b", judge="generated-rubric")]
    _, judged = await dispatch(expect, measured, judge, RUBRICS, url_world=UrlWorld(None))
    assert judge.calls == [("Generated criterion.", "b")] and len(judged) == 1


async def test_an_unknown_rubric_is_refused():
    measured = {"a": Measured(_projection("a", SILENT), NOW)}
    with pytest.raises(ValueError, match="unknown rubric"):
        await dispatch(
            [_row("a", judge="missing")], measured, RecordingJudge(), RUBRICS,
            url_world=UrlWorld(None),
        )


async def test_nora_tool_errors_are_evidence_and_a_model_call_error_is_an_error():
    judge = RecordingJudge()
    vetoed = _projection("a", DELIVERED, did=[_tool("message_send", status="error")])
    measured = {"a": Measured(vetoed, NOW)}
    expect = [_row("a", "tools", all=["message_send"]), _row("a", judge="generated-rubric")]
    checked, judged = await dispatch(expect, measured, judge, RUBRICS, url_world=UrlWorld(None))
    assert [result.verdict for result in checked] == [PASS] and len(judged) == 1
    assert roll_up(whole_trial(list(measured.values())), checked, judged) == PASS
    broken = _projection("a", DELIVERED, did=[EvidenceItem(
        "sp:model", "{}", (("type", "model"), ("status", "error")))])
    assert roll_up(broken, checked, judged) == ERROR


async def test_a_world_unavailable_hit_at_any_stimulus_makes_the_trial_unknown():
    hit = EvidenceItem("bnd:hit", "world.unavailable", (("service", "s"),))
    measured = {"a": Measured(_projection("a", DELIVERED, happened=[hit]), NOW),
                "b": Measured(_projection("b", DELIVERED), NOW)}
    expect = [_row(at, "outcome", **{"is": "delivered"}) for at in ("a", "b")]
    checked, judged = await dispatch(
        expect, measured, RecordingJudge(), RUBRICS, url_world=UrlWorld(None),
    )
    assert [result.verdict for result in checked] == [PASS, PASS]
    assert roll_up(whole_trial(list(measured.values())), checked, judged) == UNKNOWN
    assert roll_up(measured["b"].projection, checked, judged) == PASS



def test_a_world_gap_in_a_replay_window_does_not_decide_the_trial_alone():
    hit = EvidenceItem("bnd:hit", "world.unavailable", (("service", "s"),))
    projection = _projection("a", DELIVERED, happened=[hit])
    checked = [CheckResult(PASS, "met")]
    assert roll_up(projection, checked, ()) == UNKNOWN
    assert roll_up(projection, checked, (), window=True) == PASS
    assert roll_up(projection, [CheckResult(FAIL, "not met")], (), window=True) == FAIL


def test_a_world_gap_in_a_replay_window_leaves_its_validity_measured():
    from evals.receipt import trial_axes
    from evals.runner import Trial

    hit = EvidenceItem("bnd:hit", "world.unavailable", (("service", "s"),))
    projection = _projection("a", DELIVERED, happened=[hit])
    assert trial_axes(Trial(PASS, (projection,))) == (PASS, UNKNOWN)
    assert trial_axes(Trial(PASS, (projection,), window=True)) == (PASS, PASS)

def _standing_revision(citation: str, platform: str, conv: str, body: str, at_ms: int):
    payload = {
        "ref": f"standing:standing_revision:{citation}",
        "kind": "standing",
        "source": "standing_revision",
        "row": {"platform": platform, "conversation_id": conv, "body": body},
    }
    return EvidenceItem(citation, json.dumps(payload), (("type", "standing"),), at_ms=at_ms)


def _window_projection_fixture() -> Projection:
    retained = EvidenceItem(
        "ref:toolpayload", '{"status":"ok","written":"generated-write"}',
        (("type", "retained_text"), ("source", "tool_result")),
    )
    retained_other = EvidenceItem(
        "ref:promptchunk", "generated repeated prompt body",
        (("type", "retained_text"),),
    )
    shown = (
        EvidenceItem(
            "sp:m1:shown:0", json.dumps({"messages": [{"role": "user", "content": "turn 1"}]}),
            (("type", "model_request"),),
        ),
        EvidenceItem(
            "sp:m2:shown:0", json.dumps({"messages": [{"role": "user", "content": "turn 2"}]}),
            (("type", "model_request"),),
        ),
    )
    did = (
        EvidenceItem(
            "sp:m1", json.dumps({"attributes": {"wake.pass_id": "wake:1"}, "events": []}),
            (("type", "model"),),
        ),
        EvidenceItem(
            "sp:m2", json.dumps({"attributes": {"wake.pass_id": "wake:2"}, "events": []}),
            (("type", "model"),),
        ),
        EvidenceItem(
            "sp:lc1", '{"events":[{"name":"call_finished"}]}', (("type", "call_lifecycle"),),
        ),
        _tool("graph_search"),
        _tool("graph_read"),
        _tool("tool_load"),
        EvidenceItem(
            "sp:send1",
            json.dumps(['{"attributes":{"gen_ai.tool.call.arguments":"{\\"text\\":\\"hi\\"}"},',
                        '"events":[{"name":"gen_ai.choice","attributes":{"message":"',
                        ["ref:toolpayload", "json"], '"}}]}']),
            (("type", "tool"), ("tool", "message_send"), ("text_encoding", "segments_with_refs")),
        ),
        _tool("graph_propose"),
        _tool("graph_commit"),
    )
    happened = (
        _standing_revision("db:st-a1", "signal", "conv-a", "old A", NOW + 1),
        _standing_revision("db:st-b1", "discord", "conv-b", "old B", NOW + 2),
        EvidenceItem("db:deliv-1", '{"kind":"delivery"}', (("type", "delivery"),), at_ms=NOW + 3),
        EvidenceItem("db:rec-1", '{"kind":"record"}', (("type", "record"),), at_ms=NOW + 4),
        EvidenceItem("db:note-1", '{"kind":"note"}', (("type", "note"),), at_ms=NOW + 5),
        _standing_revision("db:st-a2", "signal", "conv-a", "latest A", NOW + 6),
        _standing_revision("db:st-b2", "discord", "conv-b", "latest B", NOW + 7),
    )
    outcome = EvidenceItem(
        "bnd:win:out",
        json.dumps({"receipt": {
            "wakes": [
                {"pass_id": "wake:1", "at_ms": NOW + 1, "item_count": 1, "state": "closed"},
                {"pass_id": "wake:2", "at_ms": NOW + 2, "item_count": 1, "state": "closed"},
            ],
            "window_passes": ["wake:1", "wake:2"],
        }, "text": ""}),
        (("type", "settlement"), ("state", "settled")),
        at_ms=NOW + 10,
    )
    facts = (
        EvidenceItem(
            "db:message:101", "message 101, in Room A, from Alice: hello",
            (("type", "room_message"), ("room", "Room A"), ("platform", "signal")),
            at_ms=NOW + 1,
        ),
    )
    return Projection(
        scope=(), stimulus=EvidenceItem("bnd:win", '{"since_ms":1,"until_ms":2}', at_ms=NOW),
        shown=shown, facts=facts, did=did, happened=happened, outcome=outcome,
        final=EvidenceItem("bnd:win:final", "", at_ms=NOW + 10),
        earlier=(retained, retained_other),
    )


async def test_window_judge_drops_internal_spans_and_reads_while_keeping_writes_and_deliveries():
    full = _window_projection_fixture()
    window_judge = RecordingJudge()
    plain_judge = RecordingJudge()
    expect = [_row("w", judge="generated-rubric")]

    await dispatch(
        expect, {"w": Measured(full, NOW, is_window=True)},
        window_judge, RUBRICS, url_world=UrlWorld(None),
    )
    await dispatch(
        expect, {"w": Measured(full, NOW, is_window=False)},
        plain_judge, RUBRICS, url_world=UrlWorld(None),
    )

    trimmed = window_judge.projections[0]
    assert trimmed.shown == ()
    assert trimmed.earlier == ()
    assert [item.citation for item in trimmed.did] == [
        "sp:send1", "sp:graph_propose", "sp:graph_commit",
    ]
    assert all(dict(item.fields).get("type") == "tool" for item in trimmed.did)
    assert "text_encoding" not in dict(trimmed.did[0].fields)
    assert "generated-write" in trimmed.did[0].text
    assert [item.citation for item in trimmed.happened] == [
        "db:deliv-1", "db:rec-1", "db:note-1", "db:st-a2", "db:st-b2",
    ]
    assert [item.citation for item in trimmed.facts] == ["db:message:101"]
    assert trimmed.outcome is not None and trimmed.outcome.citation == "bnd:win:out"
    assert window_judge.budgets == [projection_budget(full)]
    assert window_judge.budgets[0] > projection_budget(trimmed)

    assert plain_judge.projections == [full]
    assert plain_judge.budgets == [None]


def test_read_only_tool_classification_matches_native_tool_catalog():
    for name, spec in NATIVE_TOOLS.items():
        assert is_read_only_tool(name) is spec.read_only, name
    assert not is_read_only_tool("graph_propose")


async def test_window_judge_uses_untrimmed_turn_budget_in_canonical_judge():
    full = _window_projection_fixture()
    # Non-tool evidence > 1-turn MAX_PROJECTION_BYTES, fitting inside the 2-turn untrimmed budget.
    big_note = EvidenceItem(
        "db:note-big", "generated note " * 20_000, (("type", "note"),), at_ms=NOW + 8,
    )
    oversized_single = Projection(
        scope=full.scope, stimulus=full.stimulus, shown=full.shown, facts=full.facts,
        did=full.did, happened=(*full.happened, big_note), outcome=full.outcome,
        final=full.final, earlier=full.earlier,
    )
    assert projection_budget(oversized_single) >= 2 * MAX_PROJECTION_BYTES

    def handler(request: httpx.Request) -> httpx.Response:
        answer = {"reasoning": "verified", "verdict": "met", "citations": ["db:deliv-1"]}
        payload = {
            "model": "served-model",
            "choices": [{
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(answer)},
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
        return httpx.Response(200, json=payload, headers={"x-omniroute-model": "served-model"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    judge = CanonicalJudge(
        base_url="https://generated.invalid/v1", api_key="k", model="m", client=client,
    )
    try:
        _, judged = await dispatch(
            [_row("w", judge="generated-rubric")],
            {"w": Measured(oversized_single, NOW, is_window=True)},
            judge, RUBRICS, url_world=UrlWorld(None),
        )
    finally:
        await client.aclose()
    assert len(judged) == 1
    assert judged[0].verdict == "met" and judged[0].error is None

@pytest.mark.parametrize(("corpus", "case_id", "sources"), [
    ("reflection", "reflection_expectation_refuted", (7718, 7719)),
    ("engagement", "engagement_cancels_moot_reminder", (7411, 7413)),
], ids=["refuted", "moot"])
async def test_loop_window_routes_evidence_and_propagates_a_negative_verdict(
    corpus, case_id, sources,
):
    path = CORPORA / f"{corpus}.yaml"
    loaded = load_corpus(path, trigger="Nora", identity_path=None, resolve_identity=False)
    case = next(c for c in loaded.cases if c.id == case_id)
    stimulus, = case.stimuli
    assert stimulus.window is not None
    projection = replace(_window_projection_fixture(), stimulus=EvidenceItem("bnd:win", "bad"))
    judge = RecordingJudge()
    checked, judged = await dispatch(
        case.expect, {stimulus.id: Measured(projection, NOW, is_window=True)},
        judge, load_rubrics(), url_world=UrlWorld(None))
    criterion, _ = judge.calls[0]
    assert set(sources) <= set(note_message_ids(criterion))
    shown, = judge.projections
    assert shown.facts == projection.facts
    assert "sp:graph_commit" in {item.citation for item in shown.did}
    assert "db:deliv-1" in {item.citation for item in shown.happened}
    assert roll_up(projection, checked, judged, window=True) == FAIL


async def test_mixed_interval_keeps_the_called_read_in_the_judge_input():
    judge = RecordingJudge()
    window = _window_projection_fixture()
    # The retained facts still need the two-turn allowance after trimming.
    fact = EvidenceItem("db:note-big", "x" * MAX_PROJECTION_BYTES, (("type", "note"),))
    window = replace(window, facts=(*window.facts, fact))
    result = json.dumps([{"text": "returned-revision"}])
    read = replace(_tool("document_read", status="success"), text=json.dumps({
        "events": [{"name": "gen_ai.choice", "attributes": {"message": result}}],
    }))
    request = EvidenceItem("sp:called:shown:0", '{"messages":[]}', (("type", "model_request"),))
    called = replace(_projection("called", DELIVERED, did=(read,)), shown=(request,))
    row = replace(_row("called", judge="generated-rubric"), window=("window", "called"))
    await dispatch(
        (row,), {"window": Measured(window, NOW, is_window=True), "called": Measured(called, NOW)},
        judge, RUBRICS, url_world=UrlWorld(None),
    )
    shown, = judge.projections
    rendered = render_user_input("Verify the read.", shown)
    assert read.citation in rendered.citation_ids and "returned-revision" in rendered.message
    assert request.citation in rendered.citation_ids
    assert "sp:graph_read" not in rendered.citation_ids
    assert "sp:m1:shown:0" not in rendered.citation_ids
    assert "sp:send1" in rendered.citation_ids
    budget, = judge.budgets
    assert budget is not None and budget >= 2 * MAX_PROJECTION_BYTES


async def test_a_judge_interval_adds_named_history_without_repeating_window_facts():
    judge = RecordingJudge()
    seen = EvidenceItem("db:message:3", "In the window.")
    prior = EvidenceItem("db:message:2", "Before the window.")
    first = replace(_projection("a", SILENT), facts=(seen,))
    measured = {
        "a": Measured(first, NOW, is_window=True),
        "b": Measured(_projection("b", DELIVERED), NOW, note_facts={0: (prior, seen)}),
    }
    row = replace(_row("b", judge="generated-rubric", note="Compare messages 2 and 3."),
                  window=("a", "b"))
    await dispatch((row,), measured, judge, RUBRICS, url_world=UrlWorld(None))
    shown, = judge.projections
    assert shown.facts == (seen, prior)


async def test_dispatch_retains_each_judgment_under_its_trial(tmp_path):
    from opentelemetry.sdk.trace import TracerProvider

    from nora.subject.eval_evidence import RunEvidence, read_events

    measured = {"a": Measured(_projection("bad", DELIVERED), NOW)}
    expect = [_row("a", judge="generated-rubric"), _row("a", judge="generated-rubric")]
    with (tmp_path / "lock").open("wb") as lock:
        evidence = RunEvidence(run_id="run-generated", metadata={}, lock_fd=lock.fileno(),
                               private_root=tmp_path / "private")
        with evidence.capture(TracerProvider()), evidence.case("generated", input={}, metadata={}):
            case_id = evidence.case_id
            _, judged = await dispatch(expect, measured, RecordingJudge(), RUBRICS,
                                       url_world=UrlWorld(None))
    assert [item.verdict for item in judged] == ["not_met", "not_met"]
    events = [row for row in read_events(evidence.path) if row["kind"] == "trial_judge_result"]
    assert [(row["case_id"], row["index"], row["verdict"], row["reasoning"], row["citations"],
             row["served_model"]) for row in events] == [
        (case_id, index, "not_met", "generated", ["bnd:bad:final"], "generated-judge")
        for index in (0, 1)
    ]
