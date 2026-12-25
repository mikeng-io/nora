"""A bridge adapter asks whether a direct-chat recipient is allowed before a message, a poll or a
vote, because the bridge itself holds no policy."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from nora.domain.models import ConversationTarget
from nora.platform.bridge import client
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint

ACTS = {
    "send": {"text": "Hello"},
    "poll": {"question": "Hike?", "options": ("Yes", "No"), "multiple": False},
    "vote": {"poll": "poll:a", "options": ("1",)},
}


class _Wire(BridgeAdapter):
    """The real adapter with the HTTP call replaced by a record of what would leave."""

    def __init__(self, **kw: Any) -> None:
        super().__init__("whatsapp", BridgeEndpoint("http://bridge.invalid", "synthetic"), **kw)
        self.left: list[str] = []

    async def _act(self, operation: Mapping[str, Any]) -> dict[str, Any]:
        self.left.append(operation["kind"])
        return {"outcome": "complete", "messages": ["1"]}


def _gate(answer: bool):
    async def gate(address: str) -> bool:
        return answer
    return gate


@pytest.mark.parametrize("op", ACTS)
@pytest.mark.parametrize(("policy", "kind", "leaves"), [
    ({"dm_gate": _gate(False)}, "dm", False),
    ({"dm_gate": _gate(True)}, "dm", True),
    ({"dm_recipients": frozenset({"someone-else"})}, "dm", False),
    ({"dm_gate": _gate(False)}, "group", True),
])
async def test_a_direct_chat_act_leaves_only_for_an_allowed_recipient(op, policy, kind, leaves):
    wire = _Wire(**policy)
    result = await getattr(wire, op)(target=ConversationTarget("whatsapp", "room-a", kind),
                                     **ACTS[op])
    assert result.ok is leaves
    assert wire.left == ([op] if leaves else [])


@pytest.mark.parametrize("op", ["poll", "vote"])
async def test_a_failed_recipient_lookup_is_a_failed_act_and_not_an_uncertain_one(op, monkeypatch):
    async def down(address: str) -> bool:
        raise RuntimeError("identity lookup is down")

    monkeypatch.setattr(client, "_AWAY_SECONDS", 0.0)
    wire = _Wire(dm_gate=down)
    result = await getattr(wire, op)(target=ConversationTarget("whatsapp", "room-a", "dm"),
                                     **ACTS[op])
    assert (result.ok, result.uncertain) == (False, False)
    assert wire.left == []


@pytest.mark.parametrize("op", ACTS)
async def test_a_recipient_lookup_that_fails_for_a_moment_costs_no_message(op, monkeypatch):
    monkeypatch.setattr(client, "_ASK_AGAIN_SECONDS", 0.01)
    asked: list[str] = []

    async def back_soon(address: str) -> bool:
        asked.append(address)
        if len(asked) < 3:
            raise RuntimeError("identity lookup is down")
        return True

    wire = _Wire(dm_gate=back_soon)
    result = await getattr(wire, op)(target=ConversationTarget("whatsapp", "room-a", "dm"),
                                     **ACTS[op])
    assert (result.ok, wire.left) == (True, [op])
