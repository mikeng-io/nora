"""The tag and fire paths both reject undeclared arguments before dispatch."""

from __future__ import annotations

import pytest

from nora.testing import ScriptedTurn
from tests.offline_eval_harness import Case, run_case


@pytest.fixture(autouse=True)
def _omniroute_key(monkeypatch):
    """`run_case` loads the real config, which is fail-closed on the LLM key.
    Nothing here reaches a provider — the model is scripted."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")


_UNKNOWN_ARGUMENT_SCRIPT = [ScriptedTurn(
    tool_calls=[
        ("media_fetch", {"file": "https://example.com/photo.jpg"}),
        ("message_send", {"text": "ok"}),
    ],
    final_text="ok",
)]


async def test_the_tag_path_refuses_media_fetch_called_with_file_and_never_runs_it():
    """THE TAG PATH, through the real `EngagementPipeline`
    (`nora.engagement.pipeline`). Deleting `param_names=` from its
    `deliver.build(...)` call turns this test red.
    """
    case = Case.from_dict({
        "name": "tag-unknown-argument",
        "input": "nora look at this",
        "metadata": {"trigger": True},
        "seed": {"transcript": ["look at this"]},
    })
    trajectory = await run_case(case, script=_UNKNOWN_ARGUMENT_SCRIPT)

    assert trajectory.metrics is not None
    assert trajectory.metrics.get("nora_guard_vetoes_total", rule="R-99") == 1
    assert trajectory.metrics.get("nora_tool_calls_total", tool="media_fetch") == 0
    assert trajectory.sent == ["ok"]


async def test_the_fire_path_rejects_an_undeclared_media_argument(doctrine_store):
    from nora.obs.metrics import Metrics
    from nora.testing import FakeAgentRunner
    from tests.unit.test_fire_path import MILES, Persons, _fire_path, _job_occasion

    metrics = Metrics()
    path = _fire_path(
        persons=Persons(by_person={"miles": MILES}, index={}),
        doctrine_store=doctrine_store, metrics=metrics,
        runner=FakeAgentRunner(_UNKNOWN_ARGUMENT_SCRIPT),
    )
    assert await path.speak(_job_occasion()) == "sent"
    assert metrics.get("nora_guard_vetoes_total", rule="R-99") == 1
    assert metrics.get("nora_tool_calls_total", tool="media_fetch") == 0


async def test_a_tag_turn_that_found_nothing_still_answers():
    """Empty final prose makes a real send the only way the answer can arrive."""
    case = Case.from_dict({
        "name": "tag", "input": "nora is Mira in this chat?",
        "metadata": {"trigger": True},
        "seed": {"transcript": ["Mira post 咗條新片喎"]},
    })
    trajectory = await run_case(case, named_room=True, script=[ScriptedTurn(
        tool_calls=[
            ("member_search", {"name": "Mira"}),
            ("message_send", {"text": "我喺呢個群組搵唔到 Mira"}),
        ],
        final_text="",
    )])
    assert trajectory.sent == ["我喺呢個群組搵唔到 Mira"]
