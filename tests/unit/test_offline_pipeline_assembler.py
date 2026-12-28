"""The offline called pass reports unavailable open intentions and avoids legacy memory.
legacy notes, as the model-visible prompt.

Drives one real message through a real `Dispatcher` with in-memory doubles and reads the
`tag_message` that `FakeAgentRunner`'s `on_call` log recorded."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from nora.access import IdentityAccess
from nora.doctrine.loader import DoctrineStore
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.policy import permissive_policy
from nora.testing import (
    FakeAdapter,
    FakeAgentRunner,
    FakeRecordStore,
    ScriptedTurn,
    group_event,
)
from tests.offline_eval_support import TOOL_NAMES
from tests.offline_pipeline import build_offline_pipeline

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCTRINE_DIR = REPO_ROOT / "nora" / "doctrine"

_IDENTITY_TOML = (
    '[persons.miles_novak]\nname = "Miles"\n'
    '[[persons.miles_novak.signal]]\nphone = "+852111"\n'
)


def _flatten(prefill: list[dict]) -> str:
    return "\n".join(
        block["text"] for message in prefill for block in message["content"]
    )



@pytest.fixture(autouse=True)
def _omniroute_key(monkeypatch):
    """Loading a config is fail-closed on the LLM key — the same refusal that
    protects production (`nora/config.py`: "refusing to start").

    Tests take the `example_config` fixture (R-B), which sets the placeholder itself, so they do not
    depend on the developer's shell exporting the real key; this autouse fixture covers the tests
    that build the pipeline without it.

    Nothing here reaches a provider — the model is scripted — so a placeholder
    is the honest value.
    """
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")

async def test_offline_called_pass_uses_the_graph_floor(
    tmp_path, example_config,
):
    cfg = example_config
    identity_path = tmp_path / "identity.toml"
    identity_path.write_text(_IDENTITY_TOML)
    persons = load_persons(identity_path)
    metrics = Metrics()
    doctrine_store = DoctrineStore(
        DOCTRINE_DIR, strict=cfg.doctrine.strict, reload=cfg.doctrine.reload,
        canary=cfg.doctrine.canary, display_name=cfg.doctrine.display_name,
        trigger=cfg.engagement.trigger.text, language_hint=cfg.doctrine.language_hint,
        tool_names=TOOL_NAMES, metrics=metrics,
    )


    record_store = FakeRecordStore()
    adapter = FakeAdapter()
    calls: list[dict] = []
    runner = FakeAgentRunner(
        [ScriptedTurn(final_text="ok")], on_call=calls.append,
    )

    try:
        dispatcher, _, background = build_offline_pipeline(
            cfg, adapter=adapter, record_store=record_store,
            access=IdentityAccess.for_files(persons, permissive_policy()),
            doctrine_store=doctrine_store, runner=runner, metrics=metrics,
        )
        message = await adapter.parse(group_event(body="nora.000 hi"))
        assert message is not None
        await dispatcher.on_message(message)
        # Mirrors `evals.harness._drain`: a task's own coroutine can report
        # `done()` before its `add_done_callback` discard runs, so drain until
        # the set is genuinely empty rather than gathering once.
        while background._tasks:
            await asyncio.gather(*list(background._tasks), return_exceptions=True)
            await asyncio.sleep(0)
    finally:
        await record_store.aclose()

    assert calls, "the scripted runner was never invoked"
    rendered = calls[0]["pre_fill"][0]["content"][0]["text"] + calls[0]["tag_message"]
    assert rendered.count("<intentions_and_situations ") == 1
    opening = rendered.split("<intentions_and_situations ", 1)[1].split(">", 1)[0]
    assert 'status="unavailable"' in opening
    assert "<transcript " in rendered and "<message_to_consider " in rendered
    assert "nora.000 hi" in rendered
    assert "<notes " not in rendered
    assert "the group is planning a weekend trip" not in rendered
    assert "a tracked uncertainty" not in rendered
