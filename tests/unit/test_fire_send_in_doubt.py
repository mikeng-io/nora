"""A scheduled turn never says its words again when a send may already have arrived."""

from __future__ import annotations

import pytest

from nora.app import fire as fire_module
from nora.domain.ports import SendResult
from nora.testing import FakeAgentRunner, ScriptedTurn
from tests.unit.test_fire_path import _fire_path, _FireAdapter, _job_occasion
from tests.unit.test_fire_path import metrics as metrics
from tests.unit.test_fire_path import persons as persons


class _InDoubtOnce(_FireAdapter):
    """The platform has the first message, but how it ended is not known; the next would go out."""

    def __init__(self, ending: SendResult | Exception) -> None:
        super().__init__()
        self._ending = ending

    async def send(self, **kwargs) -> SendResult:
        await super().send(**kwargs)
        if len(self.sent) > 1:
            return SendResult(ok=True)
        if isinstance(self._ending, Exception):
            raise self._ending
        return self._ending


@pytest.mark.parametrize("ending", [SendResult(ok=False, uncertain=True), RuntimeError("lost")],
                         ids=["uncertain", "raised"])
async def test_a_send_in_doubt_is_not_recovered_from_the_turns_prose(
    persons, doctrine_store, metrics, ending,
):
    adapter = _InDoubtOnce(ending)
    path = _fire_path(
        doctrine_store=doctrine_store, persons=persons, metrics=metrics,
        adapter=adapter, runner=FakeAgentRunner([ScriptedTurn(
            tool_calls=[("message_send", {"text": "The job is ready", "more": True})],
            final_text="The job is ready")]),
    )
    assert await path.speak(_job_occasion()) != fire_module.SENT
    assert adapter.texts == ["The job is ready"]
    assert metrics.get("nora_recovered_replies_total") == 0
