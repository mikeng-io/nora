"""The generated commitment journey: a reminder comes due and the proactive pass settles it."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from evals.outcome import PASS
from nora.subject.eval_evidence import read_events
from tests.integration.subject.eval_runner_support import (
    IDENTITY,
    ROOM,
    evidence_run,
)
from tests.integration.subject.test_eval_journey_runner import (
    _DELIVERY,
    _DUE,
    _CognitionModel,
    _load,
    _proactive_runner,
    _receipt,
    _reminder_case,
    frequent_observe,  # noqa: F401 — imported fixture
)


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")


@pytest.mark.parametrize("platform,with_url", [
    ("signal", False), ("signal", True), ("discord", True),
])
async def test_commitment_comes_due_and_the_proactive_pass_settles(
    clean_pg_url, pg_template, tmp_path, frequent_observe,  # noqa: F811
    platform, with_url,
):
    row = _reminder_case()
    row["stimuli"] += [
        {"id": "delivery", "wait": "proactive_settled", "of": "reminder",
         "capture": {"delivery_pass": "pass", "delivery_outcome": "witness"}},
        {"id": "closed", "wait": "intention_ended", "of": "reminder"},
    ]
    row["expect"] = [{"at": "closed", "check": "graph", "intention": {
        "ref": "reminder", "state": "ended", "ending": "achieved", "witness": "delivery_outcome",
    }}]
    row["anchor"]["platform"] = platform
    room = ROOM[1] if platform == "signal" else "1234567890100/1234567890200"
    row["anchor"]["conversation_id"] = room
    identities = IDENTITY + '[[persons.miles_novak.discord]]\nuser_id = "1234567890300"\n'
    _, case = _load(tmp_path, row, identity=identities)

    class WithPreview(_CognitionModel):
        async def _proactive(self, request, body):
            return await self._tool_call(request, body, "message_send", {
                "text": f"{_DELIVERY} https://preview.example.test/due?key=generated",
            })

    model = (WithPreview if with_url else _CognitionModel)(room=(platform, room))
    run = _proactive_runner(clean_pg_url, pg_template, model, tmp_path)
    if with_url:
        run.spec = replace(
            run.spec,
            policy=run.spec.policy.replace('platform = "signal"', f'platform = "{platform}"')
            .replace(ROOM[1], room),
            identity=identities,
            overrides={**run.spec.overrides, "preview.enabled": True,
                       f"platforms.{platform}.enabled": True,
                       f"platforms.{platform}.mode": "bridge"},
        )
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(case)
    assert trial.verdict == PASS, (trial.error, trial.checks)
    request, due, delivery, closed = map(_receipt, trial.projections)
    assert request["captures"]["reminder"] == model.reminder
    assert due["advanced_to"] == _DUE.isoformat()
    events = read_events(evidence.path)
    preview = [event for event in events if event["kind"] == "world.unavailable"]
    assert bool(preview) == with_url
    advanced, = [event for event in events if event["kind"] == "stimulus.advanced"]
    assert (advanced["stimulus_id"], advanced["rule"]) == ("delivery", "intention_due_tick")
    assert datetime.fromtimestamp(advanced["at_ms"] / 1000, UTC) >= _DUE + timedelta(seconds=30)
    assert delivery["state"] == "closed"
    assert [item["verdict"] for item in delivery["acts"]] == ["done"]
    assert closed["state"] == "ended" and closed["ending"] == "achieved"
    assert closed["witness"] == delivery["captures"]["delivery_outcome"]

