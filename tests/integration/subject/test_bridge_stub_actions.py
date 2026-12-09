"""Declared Signal action outcomes through the canonical tag runner and its ledger."""

import json

import pytest
import yaml

from evals.case import load_corpus
from evals.outcome import PASS
from evals.projection import evidence_text
from nora.subject.effects import result_values
from nora.subject.eval_evidence import read_events
from tests.integration.subject.eval_runner_support import (
    IDENTITY,
    REPLY,
    GeneratedModel,
    declared_case,
    evidence_run,
    runner,
)

pytestmark = pytest.mark.fresh_database


@pytest.fixture
def run_tag(clean_pg_url, pg_template, tmp_path, example_config_path, monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")

    async def run(tool, arguments, actions, *, transport="up"):
        row = declared_case("generated-action")
        row["world"].update(actions={"signal": actions}, transports={"signal": transport})
        row["expect"] = [{"at": "ask", "check": "tools", "all": [tool]}]
        identity = tmp_path / "identity.toml"
        identity.write_text(IDENTITY, encoding="utf-8")
        path = tmp_path / "actions.yaml"
        path.write_text(yaml.safe_dump({
            "schema_version": 1, "corpus": "generated", "defaults": {"k": 1, "bind": "pass@k"},
            "cases": [row],
        }), encoding="utf-8")
        (case,) = load_corpus(path, trigger="nora", identity_path=identity).cases
        model = GeneratedModel(first_tool=(tool, arguments), reply="")
        with evidence_run(tmp_path) as evidence:
            trial = await runner(clean_pg_url, pg_template, model, tmp_path,
                                 config=example_config_path,
                                 overrides={"llm.defer_tools": True}).run(case)
            events = read_events(evidence.path)
        assert trial.verdict == PASS, trial
        (projection,) = trial.projections
        (result,) = [event["result"] for event in events
                     if event["kind"] == "tool_finished" and event["tool"]["name"] == tool]
        return projection, result_values(result)

    return run


def _ledger_actions(projection, op, state, **request_fields):
    rows = []
    for item in projection.happened:
        if not item.citation.startswith("db:"):
            continue
        effect = projection.resolve(item.citation)
        if effect["source"] == "bridge_action" and effect["row"]["op"] == op:
            row = effect["row"]
            if any(row["request"].get(key) != value for key, value in request_fields.items()):
                continue
            assert (row["platform"], row["state"]) == ("signal", state)
            assert row["completed_at"] is not None
            projected = json.loads(evidence_text(item, projection))["row"]
            assert (projected["action_id"], projected["state"]) == (row["action_id"], state)
            rows.append(row)
    assert rows, f"no persisted {op} action reached happened"
    return rows


async def test_declared_reaction_uncertain_reaches_the_tool(run_tag):
    emoji = "👍"
    projection, (result,) = await run_tag(
        "message_send", {"reaction": emoji, "reply_to": 1}, {"react": "uncertain"})
    _ledger_actions(projection, "react", "uncertain", emoji=emoji, remove=False)
    assert result["status"] == "unavailable"
    assert "could not be confirmed" in result["note"]


async def test_declared_send_rejected(run_tag):
    projection, result = await run_tag("message_send", {"text": REPLY}, {"send": "rejected"})
    _ledger_actions(projection, "send", "rejected", text=REPLY)
    assert result == ["refused"]


async def test_undeclared_send_is_confirmed(run_tag):
    projection, result = await run_tag("message_send", {"text": REPLY}, {"react": "uncertain"})
    rows = _ledger_actions(projection, "send", "confirmed", text=REPLY)
    assert all(row["platform_ms"] is not None for row in rows)
    assert result == ["sent"]


async def test_transport_rejection_precedes_a_declared_outcome(run_tag):
    projection, _ = await run_tag(
        "message_send", {"text": REPLY}, {"send": "uncertain"}, transport="reconnecting")
    rows = _ledger_actions(projection, "send", "rejected", text=REPLY)
    assert all(row["error"]["kind"] == "transport" for row in rows)
