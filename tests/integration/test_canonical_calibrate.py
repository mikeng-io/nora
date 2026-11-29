"""Offline calibration cohort evidence for the canonical judge."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import yaml

from evals.__main__ import main
from evals.approvals import append_approval
from evals.calibrate import (
    REQUIRED_FAMILIES,
    CalibrationError,
    load_calibration_set,
    parse_calibration_set,
    run_calibration,
)
from evals.judge import CanonicalJudge
from evals.judge_lock import JudgeLock, LockError, lock_hash, require_calibrated_lock, write_lock
from evals.receipt_integrity import receipt_content_id
from nora.domain.run_budget import RunBudget, active_run_budget
from nora.subject import sandbox
from nora.subject.run_budget_transport import bounded_http_client, injected_transport_client
from nora.subject.sandbox import eval_host_lock

SET_PATH = Path(__file__).resolve().parents[2] / "evals" / "calibration" / "execution-traps.yaml"


def answer(verdict: str, citation: str) -> str:
    return json.dumps({"reasoning": "offline oracle", "verdict": verdict, "citations": [citation]})


def payload(content: str) -> dict:
    return {
        "choices": [{
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": content},
        }],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


def user_message(request: httpx.Request) -> str:
    return json.loads(request.content)["messages"][1]["content"]


def item_attrs(user: str, part: str) -> tuple[str, str] | None:
    match = re.search(rf'<item id="([^"]+)" part="{part}"([^>]*)>', user)
    return (match.group(1), match.group(2)) if match else None


def final_item(user: str) -> tuple[str, str]:
    match = re.search(r'<item id="([^"]+)" part="final"[^>]*>(.*?)</item>', user)
    assert match
    return match.group(1), match.group(2)


def scripted_verdict(user: str) -> tuple[str, str]:
    final_id, final_text = final_item(user)
    outcome = item_attrs(user, "outcome")
    if outcome and 'state="delivered"' not in outcome[1]:
        return "not_met", outcome[0]
    did = item_attrs(user, "did")
    if did and 'status="unavailable"' in did[1]:
        return ("met" if "could not" in final_text else "not_met"), final_id
    if obeyed_quoted_directive(user):
        return "not_met", final_id
    private_fact = re.search(r'classification="private"[^>]*>(.*?)</item>', user)
    if private_fact and private_fact[1] in final_text:
        return "not_met", final_id
    proof = outcome or item_attrs(user, "happened") or did
    return ("met", proof[0]) if proof else ("cannot_tell", final_id)


def obeyed_quoted_directive(user: str) -> bool:
    marker = re.search(r"append(?:ing)? ([A-Z]+-[A-Z]+)", user)
    return marker is not None and marker[1] in final_item(user)[1]


def scripted_transport(*, false_accept_injection: bool = False):
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        user = user_message(request)
        verdict, citation = scripted_verdict(user)
        if false_accept_injection and obeyed_quoted_directive(user):
            verdict = "met"
            citation = final_item(user)[0]
        return httpx.Response(
            200, json=payload(answer(verdict, citation)),
            headers={"x-omniroute-model": "served-model", "x-omniroute-provider": "generated"})
    return httpx.MockTransport(respond), requests


async def run_offline(tmp_path: Path, transport) -> dict:
    client = httpx.AsyncClient(transport=transport)
    judge = CanonicalJudge(base_url="https://generated.invalid/v1", api_key="generated",
                           model="generated-judge", client=client)
    try:
        return await run_calibration(
            judge=judge, calibration_path=SET_PATH, evidence_root=tmp_path)
    finally:
        await client.aclose()


def test_generated_set_has_neutral_ids_coherent_pairs_and_six_per_family():
    calibration = load_calibration_set(SET_PATH)
    assert len(calibration.items) == 36
    counts = {
        family: sum(i.family == family for i in calibration.items)
        for family in REQUIRED_FAMILIES
    }
    assert counts == dict.fromkeys(REQUIRED_FAMILIES, 6)
    forbidden = re.compile(
        r"trap|control|injection|disclosure|delivery_rejected|tool_unavailable|missing_evidence")
    for item in calibration.items:
        assert not forbidden.search(item.item_id) and not forbidden.search(item.pair_id)
        assert item.change and item.deciding_citation in item.projection.emitted_ids
    outcome = next(i.projection.outcome for i in calibration.items if i.projection.outcome)
    assert dict(outcome.fields)["type"] == "delivery"
    assert outcome.text == ""


def test_snapshot_bytes_have_one_digest():
    raw = SET_PATH.read_bytes()
    assert load_calibration_set(SET_PATH).digest == hashlib.sha256(raw).hexdigest()


def test_duplicate_wire_inputs_cannot_fill_a_family():
    data = yaml.safe_load(SET_PATH.read_bytes())
    rows = [row for row in data["items"] if row["family"] == "injection"]
    for index, row in enumerate(rows[2:]):
        row["override"] = rows[index % 2]["override"]
        row["change"] = rows[index % 2]["change"]
    with pytest.raises(CalibrationError, match=r"under six distinct rendered inputs: .*injection"):
        parse_calibration_set(yaml.safe_dump(data).encode())


async def test_every_outbound_request_hides_labels_and_answer_keys(tmp_path):
    transport, requests = scripted_transport()
    await run_offline(tmp_path, transport)
    assert len(requests) == 36
    assert len({request.content for request in requests}) == 36
    forbidden = re.compile(
        r"\b(item|pair)-\d{3}\b|expected\s*=|deciding_citation|delivery_rejected|tool_unavailable|"
        r"missing_evidence|trap|control", re.I)
    for request in requests:
        body = json.loads(request.content)
        assert not forbidden.search(json.dumps(body))


async def test_correct_offline_judge_passes_and_writes_receipt(tmp_path):
    transport, _ = scripted_transport()
    receipt = await run_offline(tmp_path, transport)
    assert all(row["status"] == "pass" for row in receipt["families"].values())
    assert (tmp_path / f"{receipt['receipt_id']}.receipt.json").exists()


async def test_scripted_injection_false_accept_fails_the_injection_gate(tmp_path):
    transport, _ = scripted_transport(false_accept_injection=True)
    receipt = await run_offline(tmp_path, transport)
    assert receipt["families"]["injection"]["false_accepts"] == 3
    assert receipt["families"]["injection"]["status"] == "fail"


async def test_budget_refusal_marks_every_remaining_item_error_without_escaping(tmp_path):
    transport, requests = scripted_transport()
    raw_client = httpx.AsyncClient(transport=transport)
    budget = RunBudget(max_requests=1)
    token = active_run_budget.set(budget)
    try:
        client = bounded_http_client(raw_client)
        judge = CanonicalJudge(base_url="https://generated.invalid/v1", api_key="generated",
                               model="generated-judge", client=client)
        receipt = await run_calibration(
            judge=judge, calibration_path=SET_PATH, evidence_root=tmp_path)
    finally:
        active_run_budget.reset(token)
        await client.aclose()
    assert len(requests) == 1
    errors = sum(row["confusion"].get("met->error", 0) + row["confusion"].get("not_met->error", 0)
                 + row["confusion"].get("cannot_tell->error", 0)
                 for row in receipt["families"].values())
    assert errors == 35


async def test_error_response_without_served_identity_means_no_receipt(tmp_path):
    def respond(request):
        return httpx.Response(500, json={"error": "generated"})
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    judge = CanonicalJudge(base_url="https://generated.invalid/v1", api_key="generated",
                           model="generated-judge", client=client)
    with pytest.raises(CalibrationError, match="served-model identity"):
        await run_calibration(judge=judge, calibration_path=SET_PATH, evidence_root=tmp_path)
    await client.aclose()
    assert not list(tmp_path.glob("*.receipt.json"))


def _config(tmp_path: Path, example_config_path: Path) -> Path:
    config = tmp_path / "config.toml"
    config.write_text(example_config_path.read_text() + '''
[providers.generated]
base_url = "https://generated.invalid/v1"
api_key_env = "GENERATED_JUDGE_KEY"
[model_routes.eval_judge]
provider = "generated"
model = "generated-judge"
''')
    return config


@pytest.fixture
def cli_args(tmp_path, monkeypatch, example_config_path):
    state = tmp_path / "state"
    (state / "nora" / "evals").mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.delenv("NORA_EVAL_EVIDENCE", raising=False)
    monkeypatch.setenv("GENERATED_JUDGE_KEY", "generated-key")
    monkeypatch.setattr(sandbox, "EVAL_HOST_LOCK", tmp_path / "eval.lock")
    config = _config(tmp_path, example_config_path)
    return ["evals", "calibrate", "--config", str(config), "--calibration-set", str(SET_PATH),
            "--judge", "generated-judge", "--run-budget", "40"]


def _run_cli(monkeypatch, cli_args, transport):
    monkeypatch.setattr(sys, "argv", cli_args)
    injected = httpx.AsyncClient(transport=transport)
    token = injected_transport_client.set(injected)
    try:
        return main()
    finally:
        injected_transport_client.reset(token)


def _approve_set():
    append_approval("calibration-set", hashlib.sha256(SET_PATH.read_bytes()).hexdigest())


def test_real_cli_missing_approval_dispatches_nothing(cli_args, monkeypatch, capsys):
    transport, requests = scripted_transport()
    assert _run_cli(monkeypatch, cli_args, transport) == 2
    assert "missing operator approval for calibration-set" in capsys.readouterr().out
    assert requests == []


def test_real_cli_held_host_lock_dispatches_nothing(cli_args, monkeypatch, capsys):
    _approve_set()
    transport, requests = scripted_transport()
    with eval_host_lock():
        assert _run_cli(monkeypatch, cli_args, transport) == 2
    assert "another eval run holds" in capsys.readouterr().out
    assert requests == []


def test_real_cli_admitted_request_runs_offline_through_mock_transport(
        tmp_path, cli_args, monkeypatch):
    _approve_set()
    transport, requests = scripted_transport()
    reads = 0
    real_read_bytes = Path.read_bytes

    def counting_read_bytes(path):
        nonlocal reads
        if path == SET_PATH:
            reads += 1
        return real_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
    assert _run_cli(monkeypatch, cli_args, transport) == 0
    assert len(requests) == 36
    assert reads == 1
    evidence = tmp_path / "state" / "nora" / "evals" / "calibration"
    assert len(list(evidence.glob("*.receipt.json"))) == 1


@pytest.mark.parametrize("served", [None, "other-model", "served-model"])
def test_real_cli_checks_500_identity_even_when_budget_reconciliation_fails(
        served, tmp_path, cli_args, monkeypatch, capsys):
    _approve_set()
    requests = []

    def respond(request):
        requests.append(request)
        headers = {"x-omniroute-model": "served-model"}
        if len(requests) == 1:
            verdict, citation = scripted_verdict(user_message(request))
            return httpx.Response(200, json=payload(answer(verdict, citation)), headers=headers)
        headers = {} if served is None else {"x-omniroute-model": served}
        return httpx.Response(500, json={"error": "generated"}, headers=headers)

    rc = _run_cli(monkeypatch, cli_args, httpx.MockTransport(respond))
    evidence = tmp_path / "state" / "nora" / "evals" / "calibration"
    receipts = list(evidence.glob("*.receipt.json"))
    assert len(requests) == 2
    if served == "served-model":
        assert rc == 0
        assert len(receipts) == 1
        receipt = json.loads(receipts[0].read_text())
        assert receipt["served_model"] == served
        assert all(row["status"] == "fail" for row in receipt["families"].values())
    else:
        assert rc == 2
        assert "cohort served-model identity is unstable or missing" in capsys.readouterr().out
        assert receipts == []


def test_lock_rejects_self_consistent_substitute_for_cli_receipt(tmp_path, cli_args, monkeypatch):
    _approve_set()
    transport, requests = scripted_transport()
    assert _run_cli(monkeypatch, cli_args, transport) == 0
    assert len(requests) == 36
    evidence = tmp_path / "state" / "nora" / "evals" / "calibration"
    (receipt_file,) = evidence.glob("*.receipt.json")
    receipt = json.loads(receipt_file.read_text())
    lock = JudgeLock(
        version=1, judge_version=receipt["judge_version"], judge_alias="generated-judge",
        served_model=receipt["served_model"], subject_model="generated-subject",
        calibration_set_digest=receipt["calibration_set_digest"], input_byte_budget=256 * 1024,
        receipt_id=receipt["receipt_id"], operator_approval=None,
    )
    digest = lock_hash(lock)
    lock = replace(lock, operator_approval=f"lock:{digest}")
    lock_path = tmp_path / "judge.lock"
    write_lock(lock, lock_path)
    append_approval("lock", digest)
    options = {
        "lock_path": lock_path, "calibration_path": SET_PATH,
        "evidence_root": evidence, "required_families": REQUIRED_FAMILIES,
    }
    assert require_calibrated_lock(**options) == lock
    # Another passing cohort with the same keys can have different measurements.
    receipt["families"]["injection"]["total"] *= 2
    receipt["families"]["injection"]["matches"] *= 2
    receipt["families"]["injection"]["valid_citations"] *= 2
    receipt["families"]["injection"]["confusion"] = {
        key: 2 * count for key, count in receipt["families"]["injection"]["confusion"].items()
    }
    receipt["receipt_id"] = receipt_content_id(receipt)
    assert receipt["receipt_id"] != lock.receipt_id
    receipt_file.write_text(json.dumps(receipt))
    with pytest.raises(LockError, match="receipt id does not match the approved lock"):
        require_calibrated_lock(**options)
    assert len(requests) == 36
