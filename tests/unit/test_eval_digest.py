"""Walk and cite a generated suite receipt through the digest CLI."""

import json

import pytest

from evals.digest import _timeline, main


@pytest.fixture
def digest_run(tmp_path):
    def trial(number, behavior, *events):
        case_id = f"generated-{number}"
        span_id = f"task-{number}"
        return [
            {"kind": "span_started", "trace_id": "fixture", "span_id": span_id,
             "name": f"task_execution generated@1/{number}"},
            {"kind": "case_started", "case_id": case_id, "name": "generated",
             "trace_id": "fixture", "span_id": span_id},
            *({"case_id": case_id, **event} for event in events),
            {"kind": "case_result", "case_id": case_id, "result": {"verdict": behavior}},
            {"kind": "case_finished", "case_id": case_id},
        ]

    events = [
        *trial(1, "PASS",
               {"kind": "trial.checkpoint", "name": "generated-cut"},
               {"kind": "event", "name": "nora.model.request", "attributes": {
                   "transport_attempt_id": "a",
                   "nora.model.request.body": json.dumps({"messages": [
                       {"role": "user", "content": "<agenda>fixture secret</agenda><profiles/>"},
                   ]}),
               }},
               *({"kind": "transport_response", "transport_attempt_id": "a",
                  "response": {"choices": [{"delta": {"content": "generated fragment"}}]}}
                 for _ in range(11_000)),
               {"kind": "transport_finished", "transport_attempt_id": "a",
                "status": 200, "latency_ns": 4000},
               {"kind": "tool_started", "tool": {
                   "name": "message_send", "input": {"text": "generated send"},
               }},
               {"kind": "tool_finished", "tool": {"name": "message_send"},
                "result": {"status": "success", "content": [{"json": {"status": "ok"}}]}}),
        *trial(2, "FAIL", {"kind": "graph.check", "predicate": "edge", "verdict": "FAIL",
                           "failed_predicate": "missing edge", "rows": [{"id": 1}]}),
        *trial(3, "FAIL", {"kind": "trial_judge_result", "verdict": "not_met",
                           "reasoning": "The generated criterion was unmet.",
                           "citations": ["bnd:generated"], "served_model": "generated-judge"}),
    ]
    stream = tmp_path / "run-generated"
    stream.mkdir(mode=0o700)
    path = stream / "events.jsonl"
    path.write_text("".join(json.dumps({**row, "run_id": "run-generated",
                                       "order": n, "event_id": f"e{n}"}) + "\n"
                            for n, row in enumerate(events, 1)), encoding="utf-8")
    path.chmod(0o600)
    (tmp_path / "receipt.json").write_text(json.dumps({
        "subject_sha": "fixture-head",
        "trials": [{"id": f"generated@1/{n}", "corpus": "fixture", "behavior": verdict}
                   for n, verdict in enumerate(("PASS", "FAIL", "FAIL"), 1)],
    }), encoding="utf-8")
    return tmp_path


def test_digest_collapses_streams_and_preserves_measured_failures(digest_run, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["digest", str(digest_run), "--case", "generated", "--json"])
    assert main() == 0
    output = capsys.readouterr().out
    trials = json.loads(output)["trials"]
    assert [row["behavior"] for row in trials] == ["PASS", "FAIL", "FAIL"]
    passed, graph, judged = [{row["kind"]: row for row in trial["timeline"]} for trial in trials]
    assert passed["trial.checkpoint"]["name"] == "generated-cut"
    assert passed["nora.model.request"]["wire"] == {"ns": 4000, "chunks": 11_000}
    assert passed["nora.model.request"]["messages"][0]["parts"][0]["blocks"] == [
        {"name": "agenda", "bytes": 31}, {"name": "profiles", "bytes": 11},
    ]
    assert "fixture secret" not in output
    assert passed["tool_started"]["arguments"] == {"text": "generated send"}
    assert passed["tool_finished"]["status"] == "ok"
    assert graph["graph.check"]["failed_predicate"] == "missing edge"
    assert graph["graph.check"]["rows"] == [{"id": 1}]
    assert judged["trial_judge_result"]["reasoning"] == "The generated criterion was unmet."
    assert judged["trial_judge_result"]["served_model"] == "generated-judge"

    out = digest_run / "digest.md"
    monkeypatch.setattr("sys.argv", ["digest", str(digest_run), "--full", "--out", str(out)])
    assert main() == 0
    assert "fixture secret" in out.read_text(encoding="utf-8")
    assert out.stat().st_mode & 0o777 == 0o600


def _investigation():
    return {
        "case": "generated", "run_id": "run-generated", "head": "fixture-head",
        "status": "partly_explained", "summary": "Fixture summary. A second sentence.",
        "trials": [{"trial": n, "verdict": verdict, "what_happened": "Fixture.", "evidence": []}
                   for n, verdict in enumerate(("P", "F", "F"), 1)],
        "differences": [{"claim": "Generated comparison", "evidence": []}],
        "first_wrong_step": {"stage": "unknown", "claim": "", "evidence": []},
        "hypotheses": [{"stage": "context", "claim": "", "supporting": [],
                        "contradicting": [], "disproved_by": "Inspect the request."}],
        "code_pointers": [],
    }


@pytest.mark.parametrize(("event_id", "code"), [
    ("e3", 0), ("e11005", 0), ("e11012", 1), ("e99999", 1),
])
def test_check_binds_citations_to_the_cited_trial(digest_run, monkeypatch, event_id, code):
    investigation = digest_run / "investigation.json"
    data = _investigation()
    data["trials"][0]["evidence"] = [event_id]
    data["differences"][0]["evidence"] = [
        {"trial": 1, "event_id": "e2"}, {"trial": 3, "event_id": "e11017"},
    ]
    investigation.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["digest", str(digest_run), "--check", str(investigation)])
    if code:
        with pytest.raises(SystemExit, match="1"):
            main()
    else:
        assert main() == 0


def test_check_distinguishes_repeated_ids_across_streams(digest_run, monkeypatch, capsys):
    source = digest_run / "run-generated" / "events.jsonl"
    rows = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines()]
    source.unlink()
    receipt_path = digest_run / "receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    for trial in receipt["trials"]:
        number = trial["id"].rsplit("/", 1)[-1]
        case_id = trial["case_id"] = f"generated-{number}"
        folder = digest_run / f"run-worker-{number}"
        folder.mkdir(mode=0o700)
        path = folder / "events.jsonl"
        events = (row for row in rows if row.get("case_id") == case_id)
        path.write_text("".join(json.dumps({**row, "event_id": f"e{n}", "order": n}) + "\n"
                                for n, row in enumerate(events, 1)), encoding="utf-8")
        path.chmod(0o600)
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    monkeypatch.setattr("sys.argv", ["digest", str(digest_run), "--json"])
    assert main() == 0
    timeline = json.loads(capsys.readouterr().out)["trials"][1]["timeline"]
    assert timeline[1]["ref"] == "run-worker-2:e2"
    assert timeline[1]["event_id"] == "e2"

    investigation = digest_run / "investigation.json"
    data = _investigation()
    data["trials"][1]["evidence"] = [timeline[1]["ref"]]
    investigation.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["digest", str(digest_run), "--check", str(investigation)])
    assert main() == 0
    data["trials"][1]["evidence"] = ["run-worker-1:e2"]
    investigation.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SystemExit, match="1"):
        main()


@pytest.mark.parametrize(("path", "replacement", "error"), [
    (("summary",), None, "summary is required"),
    (("hypotheses", 0, "disproved_by"), None, "disproved_by is required"),
    (("status",), "unknown", "invalid investigation status"),
    (("first_wrong_step", "stage"), "retry", "invalid investigation stage"),
    (("hypotheses", 0, "stage"), "retry", "invalid investigation stage"),
    (("trials", 2), None, "must list every receipt trial"),
    (("trials", 1, "trial"), 1, "duplicate or unknown trial"),
    (("trials", 1, "verdict"), "P", "verdict does not match receipt"),
])
def test_check_rejects_invalid_contract(digest_run, monkeypatch, capsys, path, replacement, error):
    data = _investigation()
    target = data
    for key in path[:-1]:
        target = target[key]
    if replacement is None:
        del target[path[-1]]
    else:
        target[path[-1]] = replacement
    investigation = digest_run / "investigation.json"
    investigation.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["digest", str(digest_run), "--check", str(investigation)])
    with pytest.raises(SystemExit, match="1"):
        main()
    assert error in capsys.readouterr().err


def test_check_accepts_e_for_receipt_unknown_and_error(digest_run, monkeypatch):
    receipt_path = digest_run / "receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["trials"][1]["behavior"] = "UNKNOWN"
    receipt["trials"][2]["behavior"] = "ERROR"
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    data = _investigation()
    data["trials"][1]["verdict"] = data["trials"][2]["verdict"] = "E"
    investigation = digest_run / "investigation.json"
    investigation.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["digest", str(digest_run), "--check", str(investigation)])
    assert main() == 0


def _request(invocation, messages):
    return {"kind": "event", "name": "nora.model.request", "invocation_id": invocation,
            "attributes": {"nora.model.request.body": json.dumps({"messages": messages})}}


def _references(events):
    return [{**row, "event_id": f"e{n}", "ref": f"e{n}"} for n, row in enumerate(events, 1)]


def test_digest_marks_speech_format_with_unparsed_block_boundaries():
    events = _references([_request("one", [
        {"role": "system", "content": "Use <#x#> as written."},
        {"role": "user", "content": "<agenda/> Keep <#x#> as written."},
        {"role": "user", "content": "Context follows.\n<profiles/>"},
        {"role": "user", "content": "Use <#x#> as written."},
    ])])
    request, = _timeline(events, full=False)
    assert [message["parts"][0]["blocks"] for message in request["messages"]] == [
        "not_inspected", "unparsed", [{"name": "profiles", "bytes": 11}], "none",
    ]


def test_digest_follows_replaced_history_and_keeps_full_requests():
    context = {"role": "system", "content": "<agenda>fixture</agenda>"}
    tool_calls = [{"id": "lookup", "function": {"name": "lookup", "arguments": "{}"}}]
    assistant = {"role": "assistant", "content": None, "tool_calls": tool_calls}
    result = {"role": "tool", "tool_call_id": "lookup", "content": "a result"}
    events = _references([
        _request("one", [context]),
        _request("two", [context]),
        _request("one", [context, assistant, result]),
        _request("one", [context, assistant, {**result, "content": "changed"}]),
        _request("one", [context]),
    ])
    first, other, second, replaced, shortened = _timeline(events, full=False)
    assert other["messages"] == first["messages"]
    assert second["message_offset"] == 1
    assert [item["role"] for item in second["messages"]] == ["assistant", "tool"]
    assert second["messages"][0]["tool_calls"] == [{"id": "lookup", "name": "lookup"}]
    assert second["messages"][1]["tool_call_id"] == "lookup"
    assert replaced["message_offset"] == 2
    assert [item["role"] for item in replaced["messages"]] == ["tool"]
    assert shortened["message_offset"] == 1
    assert shortened["messages"] == []
    full = _timeline(events, full=True)[2]
    assert full["body"]["messages"] == [context, assistant, result]
    assert full["messages"][1]["tool_calls"] == tool_calls


def test_digest_keeps_failure_signals_with_source_events():
    failures = [
        {"kind": "log", "level": "WARNING", "message": "warning"},
        {"kind": "log", "level": "ERROR", "message": "error"},
        {"kind": "log", "level": "CRITICAL", "message": "critical"},
        {"kind": "span_finished", "status": "StatusCode.ERROR", "name": "exception"},
        {"kind": "world.unavailable", "reason": "unavailable"},
        {"kind": "world.fetch", "declaration": "undeclared"},
        {"kind": "window.wake", "state": "open"},
        {"kind": "window.marked", "not_replayed": ["presence_event"]},
        {"kind": "window.not_replayed", "not_replayed": ["presence_event"]},
        {"kind": "stimulus.advanced", "seconds": 1},
        {"kind": "projection.budget_exceeded", "limit_bytes": 12},
        {"kind": "trial.cut", "unreverted_updates": {"generated_table": 1}},
    ]
    events = _references([*failures, {"kind": "log", "level": "INFO"},
                          {"kind": "span_finished", "status": "StatusCode.OK"}])
    assert _timeline(events, full=False) == events[:len(failures)]


@pytest.fixture
def growing_run(tmp_path):
    stream = tmp_path / "run-growing"
    stream.mkdir(mode=0o700)
    path = stream / "events.jsonl"
    trials = []
    with path.open("w", encoding="utf-8") as file:
        order = 0
        for n in range(1, 4):
            case_id = f"growing-{n}"
            trials.append({"id": f"growing@1/{n}", "case_id": case_id,
                           "corpus": "fixture", "behavior": "FAIL"})
            messages = [{"role": "user", "content": "<agenda>fixture</agenda><profiles/>"}]
            for turn in range(30):
                order += 1
                row = _request(f"invocation-{n}", messages)
                file.write(json.dumps({**row, "order": order, "event_id": f"e{order}",
                                       "case_id": case_id, "run_id": "run-growing"}) + "\n")
                messages.extend((
                    {"role": "assistant", "tool_calls": [{"id": str(turn), "function": {
                        "name": "lookup", "arguments": json.dumps({"index": turn}),
                    }}]},
                    {"role": "tool", "tool_call_id": str(turn), "content": "x" * 46_000},
                ))
            for warning in range(239):
                order += 1
                file.write(json.dumps({
                    "kind": "log", "logger": "generated.embed", "level": "WARNING",
                    "message": f"Generated embed unavailable at 2026-12-17T00:00:00Z. id={warning}",
                    "order": order, "event_id": f"e{order}", "case_id": case_id,
                    "run_id": "run-growing",
                }) + "\n")
    path.chmod(0o600)
    (tmp_path / "receipt.json").write_text(json.dumps({
        "subject_sha": "fixture-head", "trials": trials,
    }), encoding="utf-8")
    return tmp_path


def test_growing_trial_history_stays_below_100_kb(growing_run, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["digest", str(growing_run)])
    assert main() == 0
    output = capsys.readouterr().out
    assert output.count('"name":"agenda"') == 3
    assert output.count('"count":239') == 3
    assert len(output.encode()) < 100_000


def test_digest_collapses_only_matching_trial_logs_and_keeps_raw_citations(
    digest_run, monkeypatch, capsys,
):
    primary = "stream reader signal: timeout (request_id=abc at 2026-12-17T00:00:00Z)"
    other = "stream reader discord: timeout (request_id=def at 2026-12-17T00:01:00Z)"
    repeat = primary.replace("abc", "ghi").replace("00:00:00", "00:02:00")
    path = digest_run / "run-generated" / "events.jsonl"
    number = len(path.read_bytes().splitlines())
    with path.open("a", encoding="utf-8") as file:
        for order, (trial, level, logger, message) in enumerate([
            (1, "WARNING", "bridge", primary),
            (1, "WARNING", "bridge", other),
            (1, "WARNING", "bridge", repeat),
            (1, "ERROR", "bridge", primary),
            (1, "WARNING", "another", primary),
            (2, "WARNING", "bridge", primary),
        ], number + 1):
            file.write(json.dumps({
                "kind": "log", "case_id": f"generated-{trial}", "logger": logger, "level": level,
                "message": message, "run_id": "run-generated", "order": order,
                "event_id": f"e{order}",
            }) + "\n")

    def logs(*args):
        monkeypatch.setattr("sys.argv", ["digest", str(digest_run), "--json", *args])
        assert main() == 0
        trials = json.loads(capsys.readouterr().out)["trials"]
        return [[row for row in trial["timeline"] if row["kind"] == "log"] for trial in trials]

    compact, second, _ = logs()
    assert [row["message"] for row in compact] == [primary, other, primary, primary]
    assert compact[0]["count"] == 2
    assert compact[0]["event_id"] == f"e{number + 1}"
    assert compact[0]["last_event_id"] == f"e{number + 3}"
    assert second[0]["event_id"] == f"e{number + 6}"
    assert "count" not in second[0]
    assert [row["message"] for row in logs("--full")[0]] == [
        primary, other, repeat, primary, primary,
    ]

    data = _investigation()
    data["trials"][0]["evidence"] = [f"e{number + 3}"]
    investigation = digest_run / "investigation.json"
    investigation.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["digest", str(digest_run), "--check", str(investigation)])
    assert main() == 0


def test_compact_call_rows_keep_signals_and_join_success_by_physical_attempt():
    one = _request("invocation", [])
    one["attributes"]["transport_attempt_id"] = "one"
    two = _request("invocation", [])
    two["attributes"]["transport_attempt_id"] = "two"
    events = _references([
        {"kind": "call_started", "cancelled": False},
        one,
        two,
        {"kind": "transport_response", "transport_attempt_id": "two"},
        {"kind": "transport_response", "transport_attempt_id": "two"},
        {"kind": "transport_finished", "transport_attempt_id": "two",
         "status": 200, "latency_ns": 80},
        {"kind": "transport_finished", "transport_attempt_id": "one",
         "status": 429, "latency_ns": 500, "body": "error response"},
        {"kind": "call_finished", "retry": True},
        {"kind": "call_started", "cancelled": True},
        {"kind": "call_finished", "error_type": "GeneratedError"},
        {"kind": "call_finished", "retry": False, "cancelled": False},
    ])
    compact = _timeline(events, full=False)
    assert [row["event_id"] for row in compact] == ["e2", "e3", "e7", "e8", "e9", "e10"]
    assert "wire" not in compact[0]
    assert compact[1]["wire"] == {"ns": 80, "chunks": 2}
    assert compact[2]["status"] == 429
    assert compact[3]["retry"]
    assert compact[4]["cancelled"]
    assert compact[5]["error_type"] == "GeneratedError"

    full = _timeline(events, full=True)
    assert [row["event_id"] for row in full] == [
        "e1", "e2", "e3", "e6", "e7", "e8", "e9", "e10", "e11",
    ]
    assert full[3]["response_chunks"] == 2
    assert full[4]["body"] == "error response"


def test_compact_keeps_incomplete_capture_with_http_200():
    request = _request("invocation", [])
    request["attributes"]["transport_attempt_id"] = "incomplete"
    events = _references([
        request,
        {"kind": "transport_response", "transport_attempt_id": "incomplete"},
        {"kind": "transport_finished", "transport_attempt_id": "incomplete", "status": 200,
         "error_type": None, "reasoning_availability": "capture_unavailable"},
    ])
    shown, terminal = _timeline(events, full=False)
    assert "wire" not in shown
    assert terminal["event_id"] == "e3"
    assert terminal["reasoning_availability"] == "capture_unavailable"
    assert terminal["response_chunks"] == 1


def test_compact_keeps_successful_transport_without_a_matching_request():
    request = _request("invocation", [])
    request["attributes"]["transport_attempt_id"] = "other"
    events = _references([
        request,
        {"kind": "transport_finished", "transport_attempt_id": "orphan",
         "status": 200, "latency_ns": 80, "reasoning_availability": "observed"},
    ])
    shown, terminal = _timeline(events, full=False)
    assert "wire" not in shown
    assert terminal["event_id"] == "e2"
    assert terminal["latency_ns"] == 80
