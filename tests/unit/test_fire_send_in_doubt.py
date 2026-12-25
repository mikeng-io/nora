"""A scheduled turn never says its words again when a send may already have arrived."""

from __future__ import annotations

from nora.app import fire as fire_module
from nora.domain.ports import SendResult
from nora.testing import FakeAgentRunner
from tests.unit.test_fire_path import _fire_path, _FireAdapter, _job_occasion, _send_turns
from tests.unit.test_fire_path import metrics as metrics
from tests.unit.test_fire_path import persons as persons


class _RaisesOnce(_FireAdapter):
    """The first send raises after the platform had it; the next would go out."""

    async def send(self, **kwargs) -> SendResult:
        await super().send(**kwargs)
        if len(self.sent) == 1:
            raise RuntimeError("lost")
        return SendResult(ok=True)


async def test_a_send_in_doubt_is_not_recovered_from_the_turns_prose(
    persons, doctrine_store, metrics,
):
    adapter = _RaisesOnce()
    path = _fire_path(
        doctrine_store=doctrine_store, persons=persons, metrics=metrics,
        adapter=adapter, runner=FakeAgentRunner(_send_turns("The job is ready")),
    )
    assert await path.speak(_job_occasion()) != fire_module.SENT
    assert adapter.texts == ["The job is ready"]
    assert metrics.get("nora_recovered_replies_total") == 0
