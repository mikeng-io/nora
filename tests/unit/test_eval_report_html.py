"""E6 reports read the receipt and wire evidence an operator has on disk."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from evals.report_html import main

CASE = "case@1"
TRY = CASE + "/1"
TASK = {"trace_id": "trace", "span_id": "task", "parent_span_id": "sdk-case",
        "name": f"task_execution {TRY}"}
CASE_EVENT = {"trace_id": "trace", "span_id": "case", "case_id": "generated-uuid"}


def _trial(behavior: str = "PASS", *, execution: str = "PASS",
           validity: str = "PASS") -> dict[str, Any]:
    return {"behavior": behavior, "execution": execution, "validity": validity,
            "usage": {"requests": 2, "latency_ms": 34}}


def _run(
    directory: Path, *, cases: dict[str, list[dict[str, Any]]],
    events: list[dict[str, Any]] | None = None, judge: dict[str, Any] | None = None,
) -> Path:
    directory.mkdir()
    (directory / "receipt.json").write_text(json.dumps({
        "subject_sha": "<subject>",
        "template_reuse": {"commit": "template-commit"},
        "usage": {"requests": 2, "input_tokens": 0, "output_tokens": 19},
        "cases": [
            {"id": case, "corpus": "journey",
             "pass_at_k": any(row["behavior"] == "PASS" for row in rows),
             "pass_hat_k": all(row["behavior"] == "PASS" for row in rows), **(judge or {})}
            for case, rows in cases.items()
        ],
        "trials": [
            {"id": f"{case}/{number}", "corpus": "journey", **row}
            for case, rows in cases.items()
            for number, row in enumerate(rows, 1)
        ],
        "corpora": [{"corpus": "journey", "k": 1, "bind": "pass@k", "bound": True}],
        "stopped": None,
    }), encoding="utf-8")
    if events is not None:
        evidence = directory / f"{directory.name}-capture"
        evidence.mkdir()
        start = {"kind": "run_started", "time_ns": 1_760_000_000_000_000_000}
        (evidence / "events.jsonl").write_text("".join(
            json.dumps({"run_id": directory.name, "order": index, **row},
                       ensure_ascii=False) + "\n"
            for index, row in enumerate([start, *events], 1)
        ), encoding="utf-8")
    return directory


def _wire(attempt: str, messages: list[dict[str, str]]) -> dict[str, Any]:
    return {**CASE_EVENT, "kind": "event", "name": "nora.model.request",
            "attributes": {"transport_attempt_id": attempt,
                           "nora.model.request.body": json.dumps({"messages": messages})}}


def _captured_try() -> list[dict[str, Any]]:
    return [
        {"trace_id": "trace", "span_id": "sdk-case", "kind": "span_started",
         "name": f"execute_case {TRY}"},
        {**TASK, "kind": "span_started", "start_time": 100_000_000},
        {**CASE_EVENT, "kind": "span_started", "parent_span_id": "task", "name": "eval.case"},
        {**CASE_EVENT, "kind": "case_started", "parent_span_id": "task", "name": "case",
         "input": {"version": 1}, "metadata": {}},
        {**CASE_EVENT, "kind": "stimulus.started", "stimulus_id": "first",
         "input": {"from": "<sender>", "text": "hello\u2028<script>", "mention": True}},
        {**CASE_EVENT, "kind": "stimulus.advanced", "stimulus_id": "first", "rule": "<rule>",
         "seconds": 30, "at_ms": 1_760_000_000_000},
        _wire("subject", [{"role": "system", "content": "<instructions>"}]),
        {**CASE_EVENT, "kind": "tool_started",
         "tool": {"toolUseId": "a", "name": "<lookup>",
                  "input": {"<key>": "<hidden argument>", "long": "x" * 400}}},
        {**CASE_EVENT, "kind": "tool_started", "tool": {"toolUseId": "b", "name": "second"}},
        {**CASE_EVENT, "kind": "tool_finished", "tool": {"toolUseId": "b", "name": "second"},
         "result": {"status": "success", "content": [{"text": "plain result"}]}},
        {**CASE_EVENT, "kind": "tool_finished", "tool": {"toolUseId": "a", "name": "<lookup>"},
         "result": {"status": "success", "content": [{"json": {
             "status": "unavailable", "reason": "<tool reason>", "body": "<tool result>",
             "note": "<tool note>",
         }}]}},
        {**CASE_EVENT, "kind": "stimulus.settled", "stimulus_id": "first",
         "state": "delivered", "text": "<delivered reply>", "receipt": {"actions": ["fake"]}},
        _wire("judge", [{"role": "system", "content": "<judge system>"},
                        {"role": "user", "content":
                         '<expectation description="criterion">\nRubric &lt;rule&gt;\n'
                         '</expectation>\n<given>judge-only evidence</given>\n'}]),
        {**CASE_EVENT, "kind": "transport_response", "transport_attempt_id": "judge",
         "model_role": "judge", "served_model": "<served>",
         "response": {"choices": [{"message": {"content": json.dumps({
             "reasoning": "<judgement>", "verdict": "cannot_tell", "citations": [],
         })}}]}},
        {**CASE_EVENT, "kind": "world.unavailable", "service": "url_world",
         "path": "https://example.test/private-path?key=private-query", "reason": "private reason"},
        {**CASE_EVENT, "kind": "trial.cut", "status": "ERROR", "phase": "<cut>"},
        {**CASE_EVENT, "kind": "projection.budget_exceeded", "reason": "<evidence budget>"},
        {**CASE_EVENT, "kind": "case_result", "result": {"verdict": "ERROR", "error": "<error>"}},
        {**TASK, "kind": "span_finished", "start_time": 100_000_000, "end_time": 123_000_000},
        {"trace_id": "trace", "span_id": "eval", "parent_span_id": "sdk-case",
         "kind": "span_finished", "name": "evaluator TrialVerdict",
         "attributes": {"gen_ai.evaluation.case.name": TRY,
                        "gen_ai.evaluation.explanation": "roll-up verdict ERROR"}},
    ]


def test_report_escapes_captured_trajectory_and_restricts_world_items_to_host(tmp_path: Path):
    run = _run(tmp_path / "run-example", cases={CASE: [_trial("ERROR")]}, events=_captured_try())
    (run / "leak.txt").write_text("zero <leaks>", encoding="utf-8")
    output = tmp_path / "report.html"

    assert main([str(output), str(run)]) == 0
    page = output.read_text(encoding="utf-8")

    for value in ("subject", "leaks", "sender", "script", "rule", "lookup", "key",
                  "instructions", "tool reason", "tool result", "tool note",
                  "hidden argument", "judge system", "delivered reply",
                  "judgement", "served", "cut", "evidence budget", "error"):
        assert f"&lt;{value}&gt;" in page
        assert f"<{value}>" not in page
    assert "Rubric &lt;rule&gt;" in page
    assert "cannot_tell" in page
    assert "roll-up verdict ERROR" in page
    assert "template-commit" in page
    assert "2025-10-09 08:53:20 UTC" in page
    assert "example.test" in page
    assert "private-path" not in page and "private-query" not in page
    assert "judge-only evidence" in page
    assert "tool-unavailable" in page
    assert "<th>result status</th><td>success</td>" in page
    assert "402 characters" in page
    assert page.index("&lt;lookup&gt;") < page.index("2. second")
    assert "<th>model latency (ms)</th><td>34</td>" in page
    assert "<th>trial elapsed (ms)</th><td>23.0</td>" in page
    assert output.stat().st_mode & 0o777 == 0o600


def test_report_shows_tool_inputs_and_what_the_judge_was_handed(tmp_path: Path):
    run = _run(tmp_path / "run-audit", cases={CASE: [_trial()]}, events=_captured_try())
    output = tmp_path / "report.html"

    assert main([str(output), str(run)]) == 0
    page = output.read_text(encoding="utf-8")

    # The trial section carries each argument's value, the result's status and note.
    assert "<th>&lt;key&gt;</th><td>&quot;&lt;hidden argument&gt;&quot;</td>" in page
    assert "<th>result status</th><td>success</td>" in page
    assert "<th>note</th><td>&lt;tool note&gt;</td>" in page
    # The judge section carries the request messages exactly as sent.
    assert "Request messages" in page
    assert "<h6>system</h6><pre>&lt;judge system&gt;</pre>" in page
    assert "judge-only evidence" in page
    # HTML inside a rendered value stays escaped, long values collapse.
    assert "<hidden argument>" not in page
    assert "<judge system>" not in page
    assert "402 characters" in page


def test_report_shows_missing_evidence_and_usage_without_turning_zero_into_a_gap(tmp_path: Path):
    run = _run(tmp_path / "run-receipt-only", cases={CASE: [_trial()]})
    output = tmp_path / "report.html"

    assert main([str(output), str(run)]) == 0
    page = output.read_text(encoding="utf-8")

    assert "<th>input tokens</th><td>0</td>" in page
    assert "<th>date</th><td>not recorded</td>" in page
    assert "<th>trial elapsed (ms)</th><td>not recorded</td>" in page
    assert "<th>not replayed</th>" not in page
    for label in ("Stimulus", "Tool calls", "Judges", "Errors"):
        assert f'<h4>{label}</h4><p class="not-recorded">not recorded</p>' in page
    assert "<h3>run-receipt-only</h3>" in page and TRY in page


def test_later_run_supersedes_same_case_in_summary_and_keeps_earlier_tries(tmp_path: Path):
    old = _run(tmp_path / "run-old", cases={CASE: [_trial(), _trial()], "retained@1": [_trial()]})
    new = _run(tmp_path / "run-new", cases={
        CASE: [_trial("FAIL"), _trial("PASS", validity="UNKNOWN"),
               _trial("ERROR", execution="ERROR", validity="UNKNOWN")],
    })
    output = tmp_path / "report.html"

    assert main([str(output), str(old), str(new)]) == 0
    page = output.read_text(encoding="utf-8")
    summary, history = page.split("<h2>Run details</h2>")

    assert ("<td>journey</td><td>1</td><td>1</td><td>1</td><td>1</td>"
            "<td>50.0%</td>") in summary
    assert (f'<td>{CASE}</td><td><a href="#run-1-case-0">run-new</a></td>'
            "<td>True</td><td>False</td>") in summary
    assert ('<td>retained@1</td><td><a href="#run-0-case-1">run-old</a></td>'
            "<td>True</td><td>True</td>") in summary
    assert "run-old" in history and "run-new" in history
    assert history.count(f"{CASE}/2 —") == 2


def test_each_case_names_its_judge_model_and_where_it_stopped(tmp_path: Path):
    reason = "judge_unavailable:served_model_mismatch"
    run = _run(tmp_path / "run-stopped", judge={
        "pass_at_k": None, "pass_hat_k": None, "judge_served_models": ["<locked>"],
        "stopped": {"reason": reason, "trial": f"{CASE}/2", "served_model": "<fallback>"},
    }, cases={CASE: [
        _trial(),
        {**_trial("UNKNOWN", validity="UNKNOWN"), "validity_reason": reason},
        {**_trial("UNKNOWN", execution="UNKNOWN", validity="UNKNOWN"), "validity_reason": reason},
    ]})
    output = tmp_path / "report.html"

    assert main([str(output), str(run)]) == 0
    page = output.read_text(encoding="utf-8")

    assert ("<tr><th>judge served model</th><td>&lt;locked&gt;</td></tr>"
            f"<tr><th>stopped because</th><td>{reason}</td></tr>"
            f"<tr><th>stopped at trial</th><td>{CASE}/2</td></tr>"
            "<tr><th>served model at the stop</th><td>&lt;fallback&gt;</td></tr>") in page
    assert "<td>journey</td><td>1</td><td>0</td><td>2</td><td>0</td>" in page
    assert (f'<td>{CASE}</td><td><a href="#run-0-case-0">run-stopped</a></td>'
            "<td>UNKNOWN</td><td>UNKNOWN</td>") in page


def test_report_shows_index_coverage_beside_an_ungradeable_media_verdict(tmp_path: Path):
    short = {**_trial("UNKNOWN", validity="UNKNOWN"),
             "validity_reason": "media_input_unreachable",
             "index_coverage": {
                 "graph_exchange": {"embedded": 3, "owed": 0, "given_up": 1,
                                    "input_unreachable": 0, "input_unusable": 0},
                 "media_item": {"embedded": 0, "owed": 0, "given_up": 0,
                                "input_unreachable": 2, "input_unusable": 5}}}
    run = _run(tmp_path / "run-media", cases={CASE: [short], "other@1": [_trial()]})
    output = tmp_path / "report.html"

    assert main([str(output), str(run)]) == 0
    page = output.read_text(encoding="utf-8")

    assert " · index short of input: media_item</summary>" in page
    assert "<th>validity reason</th><td>media_input_unreachable</td>" in page
    assert ("<tr><td>media_item</td><td>0</td><td>0</td><td>0</td><td>2</td><td>5</td>"
            "<td>short of input</td></tr>") in page
    assert ("<tr><td>graph_exchange</td><td>3</td><td>0</td><td>1</td><td>0</td><td>0</td>"
            "<td></td></tr>") in page
    assert "<th>input unusable</th>" in page
    # The other trial carries no coverage and says so, never an empty table.
    assert page.count('<h4>Index coverage</h4><p class="not-recorded">not recorded</p>') == 1


def test_report_shows_not_replayed_kinds_for_window_trials(tmp_path: Path):
    from evals.receipt import RecordedTrial, _trial_row, not_replayed_kinds
    from evals.runner import Trial

    events = [
        {"trace_id": "trace", "span_id": "sdk-case", "kind": "span_started",
         "name": f"execute_case {TRY}"},
        {**TASK, "kind": "span_started", "start_time": 100_000_000},
        {**CASE_EVENT, "kind": "span_started", "parent_span_id": "task", "name": "eval.case"},
        {**CASE_EVENT, "kind": "case_started", "parent_span_id": "task", "name": "case",
         "input": {"version": 1}, "metadata": {}},
        {**CASE_EVENT, "kind": "window.marked", "stimulus_id": "win",
         "not_replayed": ["aggregate_crossing", "absence"], "counts": {"messages": 1}},
        {**CASE_EVENT, "kind": "case_result",
         "result": {"verdict": "PASS", "not_replayed": ["aggregate_crossing", "absence"]}},
    ]
    assert not_replayed_kinds(events) == ("aggregate_crossing", "absence")
    row = _trial_row(RecordedTrial(
        TRY, "journey", None,  # type: ignore[arg-type]
        Trial("PASS", not_replayed=("aggregate_crossing", "absence")),
    ))
    assert row["not_replayed"] == ["aggregate_crossing", "absence"]

    trial = {**_trial("PASS"), "not_replayed": ["aggregate_crossing", "absence"]}
    run = _run(tmp_path / "run-window", cases={CASE: [trial]}, events=events)
    output = tmp_path / "report.html"

    assert main([str(output), str(run)]) == 0
    page = output.read_text(encoding="utf-8")

    assert " · not replayed: aggregate_crossing, absence</summary>" in page
    assert page.count("<th>not replayed</th><td>aggregate_crossing, absence</td>") == 3
    assert "<th>window marked</th><td>win</td>" in page
