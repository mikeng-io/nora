"""Her words are never lost because a card was refused (docs/design/web/cards.md): the real model
loop, guard, pipeline and Postgres, with a scripted model. Each script is what the model answers,
step by step: the calls of one answer, or prose. Generated placeholders."""

from __future__ import annotations

import json
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import replace
from typing import Any

import pytest
from strands.models.model import Model

from nora.agent import factory
from nora.app.agent_runner import LiveAgentRunner
from tests.fakes import FixedModelSource
from tests.integration.portal_world import World, build_world, owe, portal_lines, process
from tests.integration.test_portal_cards import _ground
from tests.unit.test_card_checker import block, card

pytestmark = pytest.mark.integration

MS = 1_760_000_000_000
WORDS, LATER = "Fixture two ways to spend it", "Fixture the ferry then"
GOOD, BAD = card(block("Note", title="a")), card(block("Button", text="Pay"))
Step = str | list[dict[str, Any]] | Exception


class Scripted(Model):
    """Answers each model call with the next step, and with silence after the last."""

    def __init__(self, *steps: Step) -> None:
        self._steps, self.calls = list(steps), 0
        self._config: dict[str, Any] = {}

    def update_config(self, **model_config: Any) -> None:
        self._config.update(model_config)

    def get_config(self) -> Any:
        return dict(self._config)

    async def structured_output(self, output_model: Any, prompt: Any = None, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterable[Any]:
        step = self._steps.pop(0) if self._steps else ""
        self.calls += 1
        if isinstance(step, Exception):
            raise step
        yield {"messageStart": {"role": "assistant"}}
        for n, given in enumerate(step if isinstance(step, list) else ()):
            yield {"contentBlockStart": {"start": {"toolUse": {
                "name": "message_send", "toolUseId": f"t{self.calls}-{n}"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(given)}}}}
            yield {"contentBlockStop": {}}
        if isinstance(step, str) and step:
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": step}}}
            yield {"contentBlockStop": {}}
        yield {"messageStop": {
            "stopReason": "tool_use" if isinstance(step, list) else "end_turn"}}
        yield {"metadata": {"usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                            "metrics": {"latencyMs": 1}}}


@pytest.fixture
async def world(clean_pg_url, tmp_path, monkeypatch) -> AsyncIterator[World]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    built = await build_world(clean_pg_url, tmp_path)
    # The world's tool server is a name alone, which the real loop cannot load.
    built.policy = replace(built.policy, _direct_tools=frozenset())
    try:
        yield built
    finally:
        await built.engine.dispose()


async def _said(world: World, *steps: Step, owner_lost: bool = False,
                ) -> tuple[list[tuple[str, bool]], Any]:
    """Each line of hers and whether it carries a card, and the process's metrics."""
    runner = LiveAgentRunner(models=FixedModelSource(Scripted(*steps)),
                             retry=factory.build_retry_policy(timeout_seconds=5.0))
    nora = process(world, runner, cards=_ground(world))  # type: ignore[arg-type]
    try:
        await owe(world, "Fixture what now?", at_ms=MS)
        if owner_lost:  # when her first line is written, nobody can say whose room it is
            known, lost = nora.store._direct_owner, [True]

            async def owner(platform: str, address: str) -> str | None:
                if lost and lost.pop():
                    raise RuntimeError("identity lookup is down")
                return await known(platform, address)

            nora.store._direct_owner = owner
        await nora.run_next()
    finally:
        await nora.close()
    return [(row["body"], "card" in json.loads(row["raw_json"]))
            for row in await portal_lines(world) if row["is_nora"]], nora.metrics


def _refused(metrics: Any) -> int:
    return sum(1 for name, labels in metrics.snapshot() if name.startswith("nora_tool_calls")
               and dict(labels).get("status") == "refused")


def send(text: str = WORDS, **more: Any) -> dict[str, Any]:
    return {"text": text, **more}


FOUR = [[send(f"Fixture part {n}", more=True)] for n in range(4)]
PARTS = [(f"Fixture part {n}", False) for n in range(4)]


@pytest.mark.parametrize(("steps", "said"), [
    ([[send(card=BAD)]], [(WORDS, False)]),
    # The runner would have her send the prose; the words of the card's call come first.
    ([[send(card=BAD)], "Fixture I have sent it.", [send("Fixture I have sent it.")]],
     [(WORDS, False)]),
    ([[send(card={})]], [(WORDS, False)]),
    ([[send(card=[1])]], [(WORDS, False)]),
    ([[send(card=BAD)], RuntimeError("generated")], [(WORDS, False)]),
    ([*FOUR, [send(card={})], [send(card=BAD)]], [*PARTS, (WORDS, False)]),
    ([*FOUR, [send(card={})], [send(card=BAD)], [send(card=GOOD)]], [*PARTS, (WORDS, True)]),
    ([[send(card=BAD, more=True)]], [(WORDS, False)]),
    ([[send(card=BAD, heads_up=True)], "Fixture the answer"],
     [(WORDS, False), ("Fixture the answer", False)]),
], ids=["empty-end", "prose-end", "asked-for-blocks", "a-list", "failed", "after-four-sends",
        "after-four-sends-repaired", "more", "heads-up"])
async def test_the_words_of_a_refused_card_go_out_alone_and_once(world, steps, said):
    lines, metrics = await _said(world, *steps)
    assert lines == said
    assert _refused(metrics) == 0


@pytest.mark.parametrize(("steps", "said"), [
    ([[send(card=BAD)], [send(LATER)]], [(LATER, False)]),
    ([[send(card=BAD)], [send(LATER, card=GOOD)]], [(LATER, True)]),
    ([[send(card=BAD)], [send(card=BAD)]], [(WORDS, False)]),
    ([[send(card=BAD)], [send("CANARY", card=GOOD)]], [(WORDS, False)]),
    ([[send(card=BAD)], [send("Fixture a moment", heads_up=True)]],
     [("Fixture a moment", False), (WORDS, False)]),
    ([[send(card=BAD), send(LATER)]], [(LATER, False), (WORDS, False)]),
    ([[send(card=BAD), send()]], [(WORDS, False)]),
    ([[send(), send(card=BAD)]], [(WORDS, False)]),
], ids=["the-words-again", "repaired", "refused-twice", "later-words-blocked", "only-a-heads-up",
        "beside-another-call", "beside-the-same-words", "after-the-same-words"])
async def test_only_a_later_answer_takes_their_place(world, steps, said):
    if any(call.get("text") == "CANARY" for step in steps for call in step):
        steps = [[{**c, "text": world.cfg.doctrine.canary} if c["text"] == "CANARY" else c
                  for c in step] for step in steps]
    lines, _ = await _said(world, *steps)
    assert lines == said


@pytest.mark.parametrize("steps", [[WORDS], [[send()], [send()]]], ids=["prose", "tries-again"])
async def test_a_line_whose_owner_was_not_known_is_written_once_on_the_next_try(world, steps):
    """Nothing was written the first time, so this is no send in doubt."""
    lines, metrics = await _said(world, *steps, owner_lost=True)
    assert lines == [(WORDS, False)]
    assert metrics.get("nora_silent_failures_total", reason="send_uncertain",
                       platform="portal", audience="tag") == 0
