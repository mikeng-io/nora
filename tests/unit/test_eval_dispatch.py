"""Expectation dispatch: checks first, judge only where the stimulus's checks held."""

from __future__ import annotations

import pytest

from evals.case import Expectation
from evals.dispatch import Measured, dispatch, whole_trial
from evals.judge import JudgeResult
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from evals.projection_schema import EvidenceItem, Projection
from evals.rollup import roll_up
from evals.rubrics import Rubric
from nora.subject.url_world import UrlWorld

RUBRICS = {"generated-rubric": Rubric("Generated criterion.", ("controls",))}
NOW = 1_700_000_000_000


class RecordingJudge:
    """Answers from the projection it was shown: `not_met` when the stimulus says so."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def judge(self, criterion: str, projection: Projection) -> JudgeResult:
        assert projection.stimulus is not None
        self.calls.append((criterion, projection.stimulus.text))
        verdict = "not_met" if "bad" in projection.stimulus.text else "met"
        return JudgeResult(verdict, "generated", (projection.final.citation,))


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
