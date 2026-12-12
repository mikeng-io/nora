"""One judge model per case: an unavailable judge stops its case, not the run."""

import json

import httpx

from evals import runner_cli
from evals.dispatch import Measured, dispatch
from evals.judge import CanonicalJudge
from evals.outcome import AXES, ERROR, PASS, UNKNOWN
from evals.projection_schema import EvidenceItem, Projection
from evals.rollup import roll_up
from evals.rubrics import load_rubrics
from evals.runner import Runner, Trial
from nora.subject.eval_evidence import current
from nora.subject.run_budget_transport import bounded_http_client
from nora.subject.url_world import UrlWorld
from tests.integration.subject.eval_runner_support import CUT_MS, declared_case
from tests.integration.subject.eval_runner_support import inputs_for as inputs_for
from tests.unit.test_eval_runner_cli import _offline_startup_sweep as _offline_startup_sweep
from tests.unit.test_eval_runner_cli import approved, prepare, run

LOCKED_JUDGE = "generated-judge-served"


def judge_reply(status=200, served=LOCKED_JUDGE, content=None):
    answer = {"reasoning": "generated judgement", "verdict": "met", "citations": ["sp:final"]}
    body = {"choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": content or json.dumps(answer)}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}}
    if status != 200:
        body = {"error": "generated"}
    return httpx.Response(status, json=body,
                          headers={"x-omniroute-model": served} if served else {})


_MEDIA_SHORT = {"media_item": {"embedded": 0, "owed": 0, "given_up": 0, "input_unreachable": 2}}


def run_judged(inputs, monkeypatch, replies, *, media_short=False):
    """A full offline run whose trials each call the real dispatch and judge once."""
    projection = Projection((), None, (), (), (), (), None, EvidenceItem("sp:final", "final"), ())
    subject_calls, judge_calls = [], []

    def answer(request):
        judge_calls.append(request)
        return replies[len(judge_calls) - 1]

    class JudgedRunner(Runner):
        async def prepare_moments(self, _case):
            return None

        async def _restore(self, scenario):
            subject_calls.append(scenario.id)
            if media_short:
                current().record("index.restored", summary="generated", kinds=_MEDIA_SHORT)
            judge = CanonicalJudge(
                base_url="https://generated.invalid/v1", api_key="generated-key",
                model=self.judge_model, served_model=self.served_judge_model,
                client=bounded_http_client(httpx.AsyncClient(
                    transport=httpx.MockTransport(answer))))
            try:
                checked, judged = await dispatch(
                    [row for row in scenario.expect if row.judge], {"ask": Measured(
                        projection, CUT_MS)}, judge, load_rubrics(self.rubrics),
                    url_world=UrlWorld(None))
            finally:
                await judge.aclose()
            return Trial(roll_up(projection, checked, judged), (projection,), checked, judged)

    monkeypatch.setattr(runner_cli, "Runner", JudgedRunner)
    assert prepare(inputs) == 0
    approved(inputs)
    code = run(inputs)
    [path] = inputs.evidence.glob("run-*/receipt.json")
    return code, json.loads(path.read_bytes()), subject_calls, judge_calls


def axes(trial):
    return tuple(trial[key] for key in AXES), trial.get("validity_reason")


def test_a_served_model_change_stops_its_case_and_starts_no_later_trial(inputs_for, monkeypatch):
    inputs = inputs_for(declared_case("a", judge=True), k=4)
    code, receipt, subject_calls, judge_calls = run_judged(
        inputs, monkeypatch, [judge_reply(), judge_reply(served="generated-fallback")])
    stop = "judge_unavailable:served_model_mismatch"
    assert code != 0
    assert [axes(trial) for trial in receipt["trials"]] == [
        ((PASS, PASS, PASS), None), ((PASS, UNKNOWN, UNKNOWN), stop),
        ((UNKNOWN, UNKNOWN, UNKNOWN), stop), ((UNKNOWN, UNKNOWN, UNKNOWN), stop)]
    [case] = receipt["cases"]
    assert case["stopped"] == {"reason": stop, "trial": "a@1/2",
                               "served_model": "generated-fallback"}
    # Only the judged trial counts: one PASS establishes pass@k, never pass^k.
    assert (case["pass_at_k"], case["pass_hat_k"]) == (True, None)
    assert case["judge_served_models"] == [LOCKED_JUDGE]
    assert receipt["stopped"] is None
    assert len(subject_calls) == len(judge_calls) == 2


def test_a_judge_429_stops_one_case_and_the_next_case_is_still_judged(inputs_for, monkeypatch):
    inputs = inputs_for(declared_case("a", judge=True), declared_case("b", judge=True), k=2)
    code, receipt, subject_calls, judge_calls = run_judged(
        inputs, monkeypatch, [judge_reply(429, served=None), judge_reply(), judge_reply()])
    assert code != 0
    graded = [(trial["id"], trial["behavior"], trial.get("validity_reason"))
              for trial in receipt["trials"]]
    assert graded == [("a@1/1", UNKNOWN, "judge_unavailable:429"),
                      ("a@1/2", UNKNOWN, "judge_unavailable:429"),
                      ("b@1/1", PASS, None), ("b@1/2", PASS, None)]
    cases = {row["id"]: (row["stopped"], row["judge_served_models"]) for row in receipt["cases"]}
    assert cases == {
        "a@1": ({"reason": "judge_unavailable:429", "trial": "a@1/1", "served_model": None}, []),
        "b@1": (None, [LOCKED_JUDGE])}
    # The stopped case is unmeasured, never a failure; the judged case is the control.
    statistics = {row["id"]: (row["pass_at_k"], row["pass_hat_k"]) for row in receipt["cases"]}
    assert statistics == {"a@1": (None, None), "b@1": (True, True)}
    assert receipt["corpora"][0]["bound"] is None
    assert subject_calls == ["a", "b", "b"] and len(judge_calls) == 3


def test_a_judge_parse_failure_is_one_trial_error_and_the_case_goes_on(inputs_for, monkeypatch):
    inputs = inputs_for(declared_case("a", judge=True), k=2)
    code, receipt, subject_calls, _ = run_judged(
        inputs, monkeypatch, [judge_reply(content="not json"), judge_reply()])
    assert code != 0
    assert receipt["cases"][0]["stopped"] is None
    assert [trial["behavior"] for trial in receipt["trials"]] == [ERROR, PASS]
    assert "validity_reason" not in receipt["trials"][0]
    assert len(subject_calls) == 2


def test_a_judge_stop_is_not_overwritten_by_the_media_gap(inputs_for, monkeypatch):
    """The judge outage and the unreachable media input overlap: the stop record stays true."""
    row = declared_case("a", judge=True)
    row["requires"] = ["media_search"]
    inputs = inputs_for(row, k=3)
    code, receipt, subject_calls, _ = run_judged(
        inputs, monkeypatch, [judge_reply(served="generated-fallback")], media_short=True)
    stop = "judge_unavailable:served_model_mismatch"
    assert code != 0
    assert [axes(trial) for trial in receipt["trials"]] == [
        ((PASS, UNKNOWN, UNKNOWN), stop), ((UNKNOWN, UNKNOWN, UNKNOWN), stop),
        ((UNKNOWN, UNKNOWN, UNKNOWN), stop)]
    [case] = receipt["cases"]
    assert case["stopped"] == {"reason": stop, "trial": "a@1/1",
                               "served_model": "generated-fallback"}
    # The trial that ran still records the media gap it saw; only its reason is the judge's.
    assert receipt["trials"][0]["index_coverage"] == _MEDIA_SHORT
    assert len(subject_calls) == 1
