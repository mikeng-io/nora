"""The text completion that reactions and spoken replies are composed on."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from nora.app import raw_clients

pytestmark = pytest.mark.anyio


async def test_it_asks_with_its_own_limits_and_reports_a_cut_answer(monkeypatch):
    asked = {}

    async def ask_text(**kwargs):
        asked.update(kwargs)
        return SimpleNamespace(content="half an ans", finish_reason="length")

    monkeypatch.setattr(raw_clients, "ask_text", ask_text)
    client = raw_clients._AgentCompletionClient(
        base_url="http://model.invalid/v1", api_key="generated", model="generated-model",
        timeout_seconds=7, reasoning_effort="low", max_tokens=20, temperature=0,
        agent_name="generated-agent",
    )
    answer = await client.complete(system="Be brief.", prompt="Why?")

    assert (answer.content, answer.finish_reason) == ("half an ans", "length")
    assert client.model == "generated-model"
    assert (asked["system_prompt"], asked["prompt"]) == ("Be brief.", "Why?")
    assert (asked["timeout_seconds"], asked["agent_name"]) == (7, "generated-agent")
