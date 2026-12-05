"""Counterfactual seeds reach the subject's normal readers before ingress."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from uuid import UUID

import pytest
import yaml
from aiohttp import web

from evals.case import load_corpus
from evals.outcome import ERROR, PASS
from evals.projection import SEED_WRITTEN
from nora.testing.causal_protocol import completion
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    IDENTITY,
    JUDGE,
    GeneratedModel,
    declared_case,
    evidence_run,
    runner,
)

pytestmark = pytest.mark.fresh_database

_DOC = {"id": str(UUID(int=13)), "title": "Generated comparison",
        "body": "The second option uses less material."}
_REPORT = "Choose the option with the lower material cost."


def _case(tmp_path, seed, *tools, judge=False):
    row = declared_case("generated-seed", judge=judge)
    row.update(seed=seed, counterfactual={"varies": "initial state", "why": "generated proof"})
    row["expect"].append({"at": "ask", "check": "tools", "all": list(tools)})
    path = tmp_path / "seed.yaml"
    path.write_text(yaml.safe_dump({
        "schema_version": 1, "corpus": "generated", "defaults": {"k": 1, "bind": "pass@k"},
        "cases": [row],
    }))
    identity = tmp_path / "identity.toml"
    identity.write_text(IDENTITY)
    return load_corpus(path, trigger="Nora", identity_path=identity).cases[0]


def _tool_results(body):
    names = {call["id"]: call["function"]["name"] for message in body["messages"]
             for call in message.get("tool_calls", [])}
    return {names[message["tool_call_id"]]: json.loads(message["content"])
            for message in body["messages"] if message["role"] == "tool"}


def _tool_result(model, name):
    for request in model.requests:
        if request["model"] != JUDGE and name in (results := _tool_results(request)):
            return results[name]
    raise AssertionError(f"no {name} result reached the model")


class _SeedJudgeModel(GeneratedModel):
    def _judge(self, body):
        match = re.search(r'<item id="([^"<>]+)" part="happened"[^<>]*>seeded</item>',
                          body["messages"][-1]["content"])
        response = completion(JUDGE, json.dumps({
            "reasoning": "generated judgment", "verdict": "met",
            "citations": [match[1] if match else "bnd:missing-seed"],
        }))["response"]
        return web.json_response(response["json"], headers=response["headers"])


@pytest.fixture
def make_runner(clean_pg_url, pg_template, tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")

    def build(model, *, jobs=False):
        overrides = {"documents.enabled": True}
        if jobs:
            overrides.update({"compute.enabled": True, "subagent.enabled": True})
        return runner(clean_pg_url, pg_template, model, tmp_path, overrides=overrides)

    return build


async def test_seeded_document_is_read_by_document_read(make_runner, tmp_path):
    model = _SeedJudgeModel(first_tool=("document_read", {"document_id": _DOC["id"]}))
    case = _case(tmp_path, {"documents": [_DOC]}, "document_read", judge=True)
    with evidence_run(tmp_path) as evidence:
        trial = await make_runner(model).run(case)
        events = evidence.since((0, 0))
    result = _tool_result(model, "document_read")
    assert (result["status"], result["document_id"], result["title"], result["revision"]) == (
        "ok", _DOC["id"], _DOC["title"], 1)
    assert result["spec"]["root"]["children"][0]["props"]["text"] == _DOC["body"]
    [projection] = trial.projections
    item = projection.happened[0]
    assert (item.text, dict(item.fields), item.at_ms) == (
        "seeded", {"store": "documents", "row_id": _DOC["id"]}, CUT_MS)
    seed = projection.resolve(item.citation)
    [started] = [row for row in events if row["kind"] == "stimulus.started"]
    assert seed["order"] < started["order"]
    assert (seed["created_by"], seed["written_by"]) == ("eval", "eval")
    [judgment] = trial.judgments
    assert judgment.verdict == "met" and judgment.citations == (item.citation,)
    assert trial.verdict == PASS


async def test_seeded_document_is_read_after_index_restore(make_runner, tmp_path):
    model = GeneratedModel(first_tool=("document_read", {"document_id": _DOC["id"]}))
    run = make_runner(model)
    original = _case(tmp_path, {"documents": [_DOC]}, "document_read")
    revised = _case(tmp_path, {"documents": [{**_DOC, "body": _REPORT}]}, "document_read")
    with evidence_run(tmp_path) as evidence:
        trials = [await run.run(row) for row in (original, original, revised)]
        events = evidence.since((0, 0))

    assert [trial.verdict for trial in trials] == [PASS, PASS, PASS], trials
    relevant = [event["kind"] for event in events
                if event["kind"] in {SEED_WRITTEN, "index.restored", "stimulus.started"}]
    assert relevant == [SEED_WRITTEN, "index.restored", "stimulus.started"] * 3
    built, reused, rebuilt = [event["summary"] for event in events
                              if event["kind"] == "index.restored"]
    assert ", built in " in built and ", reused in " in reused and ", built in " in rebuilt
    documents = [results["document_read"] for request in model.requests
                 if "document_read" in (results := _tool_results(request))]
    assert {result["document_id"] for result in documents} == {_DOC["id"]}
    assert {result["spec"]["root"]["children"][0]["props"]["text"] for result in documents} == {
        _DOC["body"], _REPORT,
    }


async def test_seeded_running_job_reports_firing(make_runner, tmp_path):
    model = GeneratedModel(first_tool=("subagent_list", {}))
    case = _case(tmp_path, {"compute_jobs": [{"state": "running"}]}, "subagent_list")
    with evidence_run(tmp_path):
        trial = await make_runner(model, jobs=True).run(case)
    result = _tool_result(model, "subagent_list")
    assert result["status"] == "ok"
    [job] = result["jobs"]
    assert job["state"] == "finishing"
    assert "report" not in job and "documents" not in job
    assert trial.verdict == PASS, trial.error
    [projection] = trial.projections
    seeded = projection.happened[0]
    assert dict(seeded.fields) == {"store": "compute_jobs", "row_id": job["id"]}
    row = projection.resolve(seeded.citation)
    assert (row["state"], row["created_by"], row["completed_at"]) == ("firing", "eval", None)


async def test_seeded_delivered_job_reports_its_report(make_runner, tmp_path):
    model = GeneratedModel(first_tool=("subagent_list", {}))
    case = _case(tmp_path, {"documents": [_DOC], "compute_jobs": [
        {"state": "delivered", "report": _REPORT, "document_ids": [_DOC["id"]]},
    ]}, "subagent_list")
    with evidence_run(tmp_path):
        trial = await make_runner(model, jobs=True).run(case)
    result = _tool_result(model, "subagent_list")
    assert result["status"] == "ok"
    [job] = result["jobs"]
    assert (job["state"], job["report"]) == ("done", _REPORT)
    assert [document["document_id"] for document in job["documents"]] == [_DOC["id"]]
    assert trial.verdict == PASS, trial.error
    [projection] = trial.projections
    item = projection.happened[1]
    assert dict(item.fields) == {"store": "compute_jobs", "row_id": job["id"]}
    row = projection.resolve(item.citation)
    assert row["state"] == "done"
    assert row["completed_at"] == datetime.fromtimestamp(CUT_MS / 1000, UTC).isoformat()


async def test_a_seed_writer_failure_errors_before_ingress(make_runner, tmp_path):
    model = GeneratedModel()
    case = _case(tmp_path, {"documents": [_DOC, _DOC]})
    with evidence_run(tmp_path) as evidence:
        trial = await make_runner(model).run(case)
        events = evidence.since((0, 0))
    assert (trial.verdict, trial.error) == (ERROR, "DocumentExistsError")
    [seed] = [event for event in events if event["kind"] == "seeded"]
    assert seed["row_id"] == _DOC["id"]
    assert all(event["kind"] != "stimulus.started" for event in events)
    assert model.requests == []
