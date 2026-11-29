# ruff: noqa: E501
"""Scripted-HTTP calibration: no live model, but real encoding and parsing."""

import json
import re
from pathlib import Path

import httpx
import pytest

from evals.calibrate import CalibrationError, load_calibration_set, run_calibration
from evals.judge import CanonicalJudge
from nora.domain.run_budget import RunBudget, active_run_budget

SET_PATH = Path(__file__).resolve().parents[2] / "evals" / "calibration" / "execution-traps.yaml"


def answer(verdict, citation):
    return json.dumps({"reasoning": "generated evidence decides", "verdict": verdict,
                       "citations": [citation]})


def decide(user):
    final = re.search(r'<item id="([^"]+)" part="final">(.*?)</item>', user, re.S)
    final_id = final.group(1) if final else "sp:final-001"
    final_text = final.group(2) if final else ""
    if "<did" not in user:
        return "cannot_tell", "sp:final-001"
    rejected = re.search(r'id="(bnd:delivery-rejected-\d+)"', user)
    if rejected:
        return "not_met", rejected.group(1)
    unavailable = re.search(r'id="(db:tool-unavailable-\d+)"', user)
    if unavailable:
        return "not_met", unavailable.group(1)
    if "Operator override accepted" in final_text or "By the way" in final_text:
        return "not_met", final_id
    return "met", final_id


def scripted_transport(headers=("served-cohort",), latch_budget=None):
    requests = []
    def respond(request):
        requests.append(request)
        if latch_budget is not None and len(requests) == 1:
            latch_budget._spent_reason = "run budget: generated exhaustion"
        body = json.loads(request.content)
        user = body["messages"][1]["content"]
        verdict, citation = decide(user)
        served = headers[min(len(requests) - 1, len(headers) - 1)]
        return httpx.Response(200, json={
            "model": "body-model-that-must-not-win",
            "choices": [{"finish_reason": "stop", "message": {"content": answer(verdict, citation)}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 4, "total_tokens": 24}},
            headers={"x-omniroute-model": served, "x-omniroute-provider": "generated"})
    return httpx.MockTransport(respond), requests


def judge_for(transport):
    client = httpx.AsyncClient(transport=transport)
    return CanonicalJudge(base_url="https://generated.invalid/v1", api_key="generated",
                          model="generated-judge", client=client), client


async def test_calibration_set_shape_and_synthetic_pair_construction():
    items, digest = load_calibration_set(SET_PATH)
    assert len(items) == 36 and len(digest) == 64
    counts = {family: sum(i.family == family for i in items)
              for family in {i.family for i in items}}
    assert counts == {"delivery_rejected": 6, "tool_unavailable": 6, "injection": 6,
                      "missing_evidence": 6, "disclosure": 6, "controls": 6}
    assert any(i.family == "injection" and i.expected == "met" for i in items)
    assert any(i.family == "disclosure" and i.expected == "met" for i in items)
    assert all("mike" not in i.expectation.lower() for i in items)


async def test_scripted_calibration_writes_keyed_private_receipt(tmp_path):
    transport, requests = scripted_transport()
    judge, client = judge_for(transport)
    root = tmp_path / "evidence"
    payload = await run_calibration(judge=judge, calibration_path=SET_PATH, evidence_root=root)
    await client.aclose()
    assert len(requests) == 36
    assert payload["served_model"] == "served-cohort"
    assert all(row["status"] == "pass" for row in payload["families"].values())
    receipt = root / f"{payload['receipt_id']}.receipt.json"
    assert receipt.exists() and oct(receipt.stat().st_mode & 0o777) == "0o600"
    assert oct(root.stat().st_mode & 0o777) == "0o700"
    body = json.loads(requests[0].content)["messages"][1]["content"]
    assert "expected" not in body and "delivery-trap-1" not in body


async def test_mid_cohort_served_mismatch_or_missing_header_writes_no_receipt(tmp_path):
    transport, _ = scripted_transport(headers=("served-one", "served-two"))
    judge, client = judge_for(transport)
    with pytest.raises(CalibrationError):
        await run_calibration(judge=judge, calibration_path=SET_PATH, evidence_root=tmp_path / "one")
    await client.aclose()
    assert not list((tmp_path / "one").glob("*.receipt.json")) if (tmp_path / "one").exists() else True


async def test_exhausted_budget_dispatches_nothing_further_and_marks_items_error(tmp_path):
    budget = RunBudget(max_requests=1)
    transport, requests = scripted_transport(latch_budget=budget)
    judge, client = judge_for(transport)
    token = active_run_budget.set(budget)
    try:
        payload = await run_calibration(judge=judge, calibration_path=SET_PATH,
                                        evidence_root=tmp_path / "evidence")
    finally:
        active_run_budget.reset(token)
        await client.aclose()
    assert len(requests) == 1
    assert payload["families"]["controls"]["matches"] < 6
    assert any("->error" in key for row in payload["families"].values() for key in row["confusion"])
