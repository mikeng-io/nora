"""The recognition notice through the real Signal bridge: its ledger settles a send whose answer
was lost, and the daemon sees one message."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint, BridgeUnavailableError
from nora.policy import Conversation, Policy
from tests.infra.recognition_notice_world import ADA, BEN, CLEO, TEXT, UNIT, World
from tests.integration.test_signal_bridge_routes import (  # noqa: F401 — fixtures
    ROOM,
    bridge_app,
    daemon,
)


class _AnswerLost(BridgeAdapter):
    """The bridge takes the send, and neither its answer nor the read-back arrives."""

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        await super()._post(path, body)
        raise BridgeUnavailableError("answer lost")

    async def _reconcile(self, action_id: str) -> dict[str, Any]:
        return {"state": "uncertain"}


@pytest.mark.parametrize("lost", [False, True], ids=["answered", "answer-lost"])
async def test_the_bridges_ledger_settles_the_notice_without_a_second_send(
    bridge_app: Any, tmp_path: Path, lost: bool,  # noqa: F811
) -> None:
    bridge, client, signal = bridge_app
    world = World(bridge.store._engine, tmp_path)
    world.policy = Policy((Conversation(
        "signal", frozenset({ROOM}), frozenset({ADA, BEN, CLEO}), primary_id=ROOM, unit=UNIT,
        proactive=True),))
    world.use_files(tmp_path)
    world.put(ROOM, ADA, BEN)
    endpoint = BridgeEndpoint(
        base_url=str(client.make_url("")).rstrip("/"), token="test-token")  # noqa: S106
    base = _AnswerLost if lost else BridgeAdapter
    adapter = base("signal", endpoint)
    # `bind_owner` builds the plain client, so the loss has to be carried onto the facade.
    adapter.bind_owner = lambda owner: _bound(base, endpoint, owner)  # type: ignore[method-assign]
    world.adapter = adapter  # type: ignore[assignment]
    world.restart()
    try:
        await world.noticed()
        assert await world.told_in() == {ADA, BEN}
        (attempt,), (line,) = await world.attempts(), await world.nora_lines()
        assert attempt.state == "told" and attempt.message_id == line.id
        assert line.delivery_status == ("uncertain" if lost else "sent")

        for _ in range(2):
            await world.noticed()
        assert [sent["params"]["message"] for sent in signal.sent] == [TEXT]
    finally:
        await adapter.close()


def _bound(base: type[BridgeAdapter], endpoint: BridgeEndpoint, owner: Any) -> BridgeAdapter:
    return base("signal", endpoint, owner=owner)
