"""What the tools that deliver say once a pass acted and nobody waits for words."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from nora.agent.toolkit.results import NOBODY_WAITS, unsent_note
from nora.conversation.adapters.tools.polls import _make_poll_create
from nora.media.adapters.tools.search import _deliver_gif
from nora.memory import ACTED_INSTEAD
from nora.obs.metrics import Metrics


def _deliverer(outcome: str) -> SimpleNamespace:
    return SimpleNamespace(
        last_outcome=outcome, held_count=0,
        poll=AsyncMock(return_value=outcome), deliver=AsyncMock(return_value=False))


async def _poll(deliverer: SimpleNamespace) -> dict:
    create = _make_poll_create(SimpleNamespace(
        deliverer=deliverer, metrics=Metrics(), conversation_type="group",
        room=SimpleNamespace(platform="signal")))
    return await create("Which day?", ["Monday", "Tuesday"])


async def _gif(deliverer: SimpleNamespace) -> dict:
    return await _deliver_gif(
        AsyncMock(), SimpleNamespace(title="a wave", provider="fixture", id="1"), "wave", "",
        deliverer)


async def test_a_poll_or_gif_after_an_act_of_her_own_ends_the_pass_and_offers_no_words() -> None:
    ending = {"status": "refused", "note": NOBODY_WAITS}
    assert await _poll(_deliverer(ACTED_INSTEAD)) == ending
    assert await _gif(_deliverer(ACTED_INSTEAD)) == ending


async def test_a_poll_or_gif_that_failed_otherwise_still_asks_for_words() -> None:
    assert "Say so" in (await _poll(_deliverer("send_failed")))["note"]
    with pytest.raises(RuntimeError, match="reply in words"):
        await _gif(_deliverer("send_failed"))


def test_a_file_or_picture_that_did_not_go_is_told_only_where_somebody_waits() -> None:
    assert unsent_note(_deliverer(ACTED_INSTEAD), "Say so.") == NOBODY_WAITS
    assert unsent_note(_deliverer("send_failed"), "Say so.") == "Say so."
