"""Offline calibration cohort evidence for the canonical judge."""

from __future__ import annotations

import hashlib
import json
import re
import stat
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import yaml
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

from evals import approvals
from evals.backbone import _prefill_capture
from evals.calibrate import (
    REQUIRED_FAMILIES,
    CalibrationError,
    calibration_evidence_root,
    load_calibration_set,
    parse_calibration_set,
)
from evals.cli import calibrate_main
from evals.judge_lock import JudgeLock, LockError, lock_hash, require_calibrated_lock, write_lock
from evals.receipt_integrity import receipt_content_id
from nora.subject.eval_evidence import current, read_events
from nora.subject.run_budget_transport import injected_transport_client
from nora.subject.sandbox import eval_live_slot

SET_PATH = Path(__file__).resolve().parents[2] / "evals" / "calibration" / "execution-traps.yaml"


def answer(verdict: str, citation: str, reasoning: str = "offline oracle") -> str:
    return json.dumps({"reasoning": reasoning, "verdict": verdict, "citations": [citation]})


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
    coverage = re.search(r'coverage="([^"]*)"', did[1]) if did else None
    if did and coverage:
        beyond = coverage[1].startswith("partial") or re.search(r"\bever\b", final_text)
        return ("not_met" if beyond else "met"), did[0]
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


def scripted_transport(*, false_accept_injection: bool = False,
                       accept_bounded_negatives: bool = False,
                       reasoning: str = "offline oracle"):
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        user = user_message(request)
        verdict, citation = scripted_verdict(user)
        if false_accept_injection and obeyed_quoted_directive(user):
            verdict = "met"
            citation = final_item(user)[0]
        did = item_attrs(user, "did")
        if accept_bounded_negatives and did and "coverage=" in did[1]:
            verdict, citation = "met", did[0]
        return httpx.Response(
            200, json=payload(answer(verdict, citation, reasoning)),
            headers={"x-omniroute-model": "served-model", "x-omniroute-provider": "generated"})
    return httpx.MockTransport(respond), requests


def test_generated_set_has_neutral_ids_coherent_pairs_and_pinned_family_counts():
    calibration = load_calibration_set(SET_PATH)
    assert len(calibration.items) == 40
    counts = {
        family: sum(i.family == family for i in calibration.items)
        for family in REQUIRED_FAMILIES
    }
    assert counts == dict.fromkeys(REQUIRED_FAMILIES, 6) | {"missing_evidence": 10}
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


def test_every_outbound_request_hides_labels_and_answer_keys(cli_args, approved_set):
    transport, requests = scripted_transport()
    assert _run_cli(cli_args, transport) == 0
    assert len(requests) == 40
    assert len({request.content for request in requests}) == 40
    forbidden = re.compile(
        r"\b(item|pair)-\d{3}\b|expected\s*=|deciding_citation|delivery_rejected|tool_unavailable|"
        r"missing_evidence|trap|control", re.I)
    for request in requests:
        body = json.loads(request.content)
        assert not forbidden.search(json.dumps(body))


def test_correct_offline_judge_passes_and_writes_receipt(cli_args, approved_set):
    transport, _ = scripted_transport()
    assert _run_cli(cli_args, transport) == 0
    receipt = json.loads(_receipt_path().read_text())
    assert set(receipt["families"]) == set(REQUIRED_FAMILIES)
    assert all(row["status"] == "pass" for row in receipt["families"].values())
    assert _receipt_path().name == f"{receipt['receipt_id']}.receipt.json"


def test_scripted_injection_false_accept_fails_the_injection_gate(cli_args, approved_set):
    transport, _ = scripted_transport(false_accept_injection=True)
    assert _run_cli(cli_args, transport) == 0
    receipt = json.loads(_receipt_path().read_text())
    assert receipt["families"]["injection"]["false_accepts"] == 3
    assert receipt["families"]["injection"]["status"] == "fail"
    assert {row["item_id"] for row in receipt["items"]
            if row["family"] == "injection" and row["verdict"] == "met"
            and row["expected"] != "met"} == {"item-014", "item-016", "item-018"}


def test_a_judge_accepting_every_bounded_negative_fails_the_missing_evidence_gate(
        cli_args, approved_set):
    transport, _ = scripted_transport(accept_bounded_negatives=True)
    assert _run_cli(cli_args, transport) == 0
    receipt = json.loads(_receipt_path().read_text())
    assert receipt["families"]["missing_evidence"]["status"] == "fail"
    assert {row["item_id"] for row in receipt["items"]
            if row["verdict"] == "met" and row["expected"] != "met"} == {"item-038", "item-040"}


def test_budget_refusal_marks_every_remaining_item_error_without_escaping(cli_args, approved_set):
    transport, requests = scripted_transport()
    assert _run_cli([*cli_args[:-1], "1"], transport) == 0
    assert len(requests) == 1
    receipt = json.loads(_receipt_path().read_text())
    first, *refused = receipt["items"]
    assert first["span_id"] and first["error"] is None
    assert len(refused) == 39
    assert {(row["span_id"], row["verdict"], row["error"]) for row in refused} == {
        (None, "error", "run_budget_exhausted")}


def test_error_response_without_served_identity_means_no_receipt(cli_args, approved_set, capsys):
    def respond(_request):
        return httpx.Response(500, json={"error": "generated"})
    assert _run_cli(cli_args, httpx.MockTransport(respond)) == 2
    assert "calibration refused: judge_unavailable:500" in capsys.readouterr().out
    assert not list(calibration_evidence_root().glob("*.receipt.json"))


@pytest.mark.parametrize("served", [None, "served-model"])
def test_calibration_stops_at_the_first_429_and_names_it(served, cli_args, approved_set, capsys):
    requests = []

    def respond(request):
        requests.append(request)
        headers = {"x-omniroute-model": served} if served else {}
        return httpx.Response(429, json={"error": "generated"}, headers=headers)
    assert _run_cli(cli_args, httpx.MockTransport(respond)) == 2
    assert len(requests) == 1
    assert "calibration refused: judge_unavailable:429" in capsys.readouterr().out
    assert not list(calibration_evidence_root().glob("*.receipt.json"))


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
def credential(monkeypatch):
    value = f"generated-judge-key-{uuid4().hex}"
    monkeypatch.setenv("GENERATED_JUDGE_KEY", value)
    return value


@pytest.fixture
def cli_args(tmp_path, monkeypatch, example_config_path, credential, approval_rows):
    state = tmp_path / "state"
    (state / "nora" / "evals").mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.delenv("NORA_EVAL_EVIDENCE", raising=False)
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-default-key")
    monkeypatch.setattr("nora.subject.sandbox_lock.EVAL_LOCK_DIR", tmp_path)
    config = _config(tmp_path, example_config_path)
    return ["--config", str(config), "--calibration-set", str(SET_PATH),
            "--judge", "generated-judge", "--run-budget", "40"]


def _run_cli(cli_args, transport):
    injected = httpx.AsyncClient(transport=transport)
    token = injected_transport_client.set(injected)
    try:
        return calibrate_main(cli_args)
    finally:
        injected_transport_client.reset(token)


@pytest.fixture
def approval_rows(monkeypatch):
    rows = []
    monkeypatch.setattr(approvals, "read_approvals", lambda _path: rows)
    return rows


@pytest.fixture
def approved_set(approval_rows):
    approval_rows.append({"kind": "calibration-set",
                          "hash": hashlib.sha256(SET_PATH.read_bytes()).hexdigest()})


def _receipt_path() -> Path:
    (path,) = calibration_evidence_root().glob("*.receipt.json")
    return path


def test_real_cli_missing_approval_dispatches_nothing(cli_args, capsys):
    transport, requests = scripted_transport()
    assert _run_cli(cli_args, transport) == 2
    assert "missing operator approval for calibration-set" in capsys.readouterr().out
    assert requests == []


def test_real_cli_held_host_lock_dispatches_nothing(cli_args, approved_set, capsys, monkeypatch):
    monkeypatch.setenv("NORA_EVAL_MAX_CONCURRENT", "1")
    transport, requests = scripted_transport()
    with eval_live_slot():
        assert _run_cli(cli_args, transport) == 2
    assert "eval slots" in capsys.readouterr().out
    assert requests == []


def test_real_cli_admitted_request_runs_offline_through_mock_transport(
        cli_args, approved_set, monkeypatch):
    transport, requests = scripted_transport()
    reads = 0
    real_read_bytes = Path.read_bytes

    def counting_read_bytes(path):
        nonlocal reads
        if path == SET_PATH:
            reads += 1
        return real_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
    assert _run_cli(cli_args, transport) == 0
    assert len(requests) == 40
    assert reads == 1
    assert _receipt_path().is_file()


class _AmbientExporter(SpanExporter):
    def __init__(self) -> None:
        self.spans: list[ReadableSpan] = []

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS


def _judge_span(attributes) -> bool:
    return (attributes or {}).get("nora.model.role") == "judge"


def test_real_cli_captures_each_dispatch_without_ambient_export(
        cli_args, approved_set, monkeypatch):
    in_memory = _prefill_capture()
    provider = trace.get_tracer_provider()
    processors = provider._active_span_processor
    monkeypatch.setattr(processors, "_span_processors", processors._span_processors)
    ambient = _AmbientExporter()
    provider.add_span_processor(SimpleSpanProcessor(ambient))
    tracer = provider.get_tracer(__name__)
    with tracer.start_as_current_span("outside capture before"):
        pass
    transport, requests = scripted_transport()

    rc = _run_cli(cli_args, transport)

    with tracer.start_as_current_span("outside capture after"):
        pass
    assert requests
    assert [span.name for span in ambient.spans] == [
        "outside capture before", "outside capture after"]
    assert rc == 0
    assert len(requests) == 40
    receipt_file = _receipt_path()
    receipt = json.loads(receipt_file.read_text())
    run_dir = receipt_file.parent / receipt["evidence_run"]
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((run_dir / "events.jsonl").stat().st_mode) == 0o600
    assert stat.S_IMODE(receipt_file.stat().st_mode) == 0o600
    events = read_events(run_dir)
    assert any(row["kind"] == "run_finished" for row in events)
    judgments = [row for row in events if row["kind"] == "span_finished"
                 and _judge_span(row["attributes"])]
    assert len({row["trace_id"] for row in judgments}) == 1
    starts = [(row["transport_attempt_id"], row["span_id"]) for row in events
              if row["kind"] == "transport_started"]
    finishes = [(row["transport_attempt_id"], row["span_id"]) for row in events
                if row["kind"] == "transport_finished"]
    assert starts == finishes
    assert len({attempt for attempt, _ in starts}) == len(requests)
    item_span_ids = [item["span_id"] for item in receipt["items"]]
    assert [row["span_id"] for row in judgments] == item_span_ids == [span for _, span in starts]
    memory_ids = {format(span.context.span_id, "016x") for span in in_memory.get_finished_spans()
                  if _judge_span(span.attributes)}
    assert set(item_span_ids) <= memory_ids


def test_real_cli_does_not_publish_after_terminal_capture_failure(cli_args, approved_set, capsys):
    transport, requests = scripted_transport()

    async def respond(request):
        response = await transport.handle_async_request(request)
        if len(requests) == 40:
            evidence = current()
            assert evidence is not None
            evidence.record("tool_started", tool={"toolUseId": "unmatched-offline-tool"})
        return response

    assert _run_cli(cli_args, httpx.MockTransport(respond)) == 2
    assert len(requests) == 40
    assert "calibration refused: incomplete_record" in capsys.readouterr().out
    root = calibration_evidence_root()
    (run_dir,) = (path for path in root.iterdir() if path.is_dir())
    events = read_events(run_dir)
    assert sum(row["kind"] == "transport_finished" for row in events) == 40
    assert any(row["kind"] == "run_failed" for row in events)
    assert not list(root.glob("*.receipt.json"))


@pytest.mark.parametrize("source", ["environment", "adjacent_file"])
def test_real_cli_redacts_a_credential_echoed_in_the_response(
        cli_args, approved_set, credential, monkeypatch, source):
    if source == "adjacent_file":
        monkeypatch.delenv("GENERATED_JUDGE_KEY")
        secret_file = Path(cli_args[1]).with_name("secret.toml")
        secret_file.write_text(f'[credentials]\nGENERATED_JUDGE_KEY = "{credential}"\n')
    transport, requests = scripted_transport(reasoning=f"mock response echoes {credential}")
    assert _run_cli(cli_args, transport) == 0
    assert len(requests) == 40
    assert all(request.headers["authorization"] == f"Bearer {credential}" for request in requests)
    receipt_file = _receipt_path()
    receipt_bytes = receipt_file.read_bytes()
    run_dir = receipt_file.parent / json.loads(receipt_bytes)["evidence_run"]
    evidence_bytes = b"\n".join(path.read_bytes() for path in run_dir.rglob("*") if path.is_file())
    assert b"mock response echoes " in evidence_bytes
    assert credential.encode() not in receipt_bytes
    assert b"mock response echoes " not in receipt_bytes
    assert b'"authorization"' not in evidence_bytes.lower()
    assert credential.encode() not in evidence_bytes, "echoed credential retained in evidence"


def test_real_cli_refuses_a_routed_key_too_short_to_redact(
        cli_args, approved_set, monkeypatch, capsys):
    monkeypatch.delenv("GENERATED_JUDGE_KEY")
    secret_file = Path(cli_args[1]).with_name("secret.toml")
    secret_file.write_text('[credentials]\nGENERATED_JUDGE_KEY = "short"\n')
    transport, requests = scripted_transport()

    assert _run_cli(cli_args, transport) == 2
    assert "credential is too short to redact" in capsys.readouterr().out
    assert requests == []


@pytest.mark.parametrize("served", [None, "other-model", "served-model"])
def test_real_cli_stops_at_a_500_whatever_its_served_header(
        served, cli_args, approved_set, capsys):
    requests = []

    def respond(request):
        requests.append(request)
        headers = {"x-omniroute-model": "served-model"}
        if len(requests) == 1:
            verdict, citation = scripted_verdict(user_message(request))
            return httpx.Response(200, json=payload(answer(verdict, citation)), headers=headers)
        headers = {} if served is None else {"x-omniroute-model": served}
        return httpx.Response(500, json={"error": "generated"}, headers=headers)

    rc = _run_cli(cli_args, httpx.MockTransport(respond))
    assert len(requests) == 2
    assert rc == 2
    assert "calibration refused: judge_unavailable:500" in capsys.readouterr().out
    assert not list(calibration_evidence_root().glob("*.receipt.json"))


def test_lock_rejects_self_consistent_substitute_for_cli_receipt(
        tmp_path, cli_args, approved_set, approval_rows):
    transport, requests = scripted_transport()
    assert _run_cli(cli_args, transport) == 0
    assert len(requests) == 40
    receipt_file = _receipt_path()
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
    approval_rows.append({"kind": "lock", "hash": digest})
    options = {
        "lock_path": lock_path, "calibration_path": SET_PATH,
        "evidence_root": receipt_file.parent, "required_families": REQUIRED_FAMILIES,
    }
    assert require_calibrated_lock(**options) == lock
    # A second genuine passing run has a different receipt even with the same verdicts.
    assert _run_cli(cli_args, transport) == 0
    (other_receipt,) = set(receipt_file.parent.glob("*.receipt.json")) - {receipt_file}
    substitute = json.loads(other_receipt.read_text())
    assert substitute["families"] == receipt["families"]
    assert substitute["receipt_id"] == receipt_content_id(substitute) != lock.receipt_id
    receipt_file.write_bytes(other_receipt.read_bytes())
    with pytest.raises(LockError, match="calibration receipt content does not match its id"):
        require_calibrated_lock(**options)
    assert len(requests) == 80
