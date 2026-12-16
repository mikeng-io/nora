"""Walk and cite a generated suite receipt through the digest CLI."""

import json

import pytest

from evals.digest import main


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
               {"kind": "transport_finished", "transport_attempt_id": "a"},
               {"kind": "tool_started", "tool": {
                   "name": "message_send", "input": {"text": "generated send"},
               }},
               {"kind": "tool_finished", "tool": {"name": "message_send"},
                "result": {"status": "success", "content": [{"json": {"status": "ok"}}]}}),
        *trial(2, "FAIL", {"kind": "graph.check", "predicate": "edge", "verdict": "FAIL",
                           "failed_predicate": "missing edge", "rows": [{"id": 1}]}),
        *trial(3, "FAIL", {"kind": "judge_result", "verdict": "not_met",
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
    assert passed["transport_finished"]["response_chunks"] == 11_000
    assert passed["nora.model.request"]["messages"][0]["parts"][0]["blocks"] == [
        {"name": "agenda", "bytes": 31}, {"name": "profiles", "bytes": 11},
    ]
    assert "fixture secret" not in output
    assert passed["tool_started"]["arguments"] == {"text": "generated send"}
    assert passed["tool_finished"]["status"] == "ok"
    assert graph["graph.check"]["failed_predicate"] == "missing edge"
    assert graph["graph.check"]["rows"] == [{"id": 1}]
    assert judged["judge_result"]["reasoning"] == "The generated criterion was unmet."
    assert judged["judge_result"]["served_model"] == "generated-judge"

    out = digest_run / "digest.md"
    monkeypatch.setattr("sys.argv", ["digest", str(digest_run), "--full", "--out", str(out)])
    assert main() == 0
    assert "fixture secret" in out.read_text(encoding="utf-8")
    assert out.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(("event_id", "code"), [("e3", 0), ("e11012", 1), ("e99999", 1)])
def test_check_binds_citations_to_the_cited_trial(digest_run, monkeypatch, event_id, code):
    investigation = digest_run / "investigation.json"
    investigation.write_text(json.dumps({
        "case": "generated", "run_id": "run-generated", "head": "fixture-head",
        "trials": [{"trial": 1, "evidence": [event_id]}],
        "differences": [{"claim": "Generated comparison", "evidence": [
            {"trial": 1, "event_id": "e2"}, {"trial": 3, "event_id": "e11017"},
        ]}],
    }), encoding="utf-8")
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
    data = {"case": "generated", "run_id": "run-generated", "head": "fixture-head",
            "trials": [{"trial": 2, "evidence": [timeline[1]["ref"]]}]}
    investigation.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["digest", str(digest_run), "--check", str(investigation)])
    assert main() == 0
    data["trials"][0]["evidence"] = ["run-worker-1:e2"]
    investigation.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SystemExit, match="1"):
        main()
