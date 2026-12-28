"""What somebody needs to open a private chat with Nora, from what each bridge says of her."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from nora.app import own_reach
from nora.app.own_reach import reached_at
from nora.platform.bridge.calls import BridgeEndpoint, BridgeUnavailableError
from nora.platform.bridge.client import BridgeAdapter


class _Says:
    def __init__(self, *accounts: dict[str, Any]) -> None:
        self.accounts = accounts

    async def own_accounts(self) -> tuple[dict[str, Any], ...]:
        if not self.accounts:
            raise BridgeUnavailableError("own-accounts -> 503", status=503)
        return self.accounts


def _account(name: str | None, *forms: str) -> dict[str, Any]:
    return {"id": forms[0], "name": name, "accounts": list(forms)}


def _bridge(platform: str, *accounts: dict[str, Any]) -> BridgeAdapter:
    adapter = BridgeAdapter(platform, BridgeEndpoint("http://bridge.example", "synthetic"))
    adapter._calls = _Says(*accounts)  # type: ignore[assignment]
    return adapter


@pytest.mark.parametrize("platform, account, told", [
    ("signal", _account(None, "+15550199999"), "+15550199999"),
    ("whatsapp", _account("Nora", "100000000011", "+15550199999"), "+15550199999"),
    ("whatsapp", _account("Nora", "100000000011"), None),
    ("discord", _account("nora.test", "7000000001"), "nora.test"),
    ("telegram", _account("Nora_Test_Bot", "7000000001"), "Nora_Test_Bot"),
    ("instagram", _account("nora_example", "7000000001", "10000001"), "nora_example"),
    ("instagram", _account(None, "7000000001"), None),
], ids=["signal", "whatsapp", "whatsapp by its own id alone", "discord", "telegram", "instagram",
        "a name that is not told"])
async def test_a_number_or_a_public_name_opens_the_chat_and_no_id_stands_in_for_it(
        platform: str, account: dict[str, Any], told: str | None) -> None:
    assert await _bridge(platform, account).own_address() == told


_TWO = "+15550199999", "+15550199998"


@pytest.mark.parametrize("platform, accounts", [
    ("signal", [_account(None, *_TWO)]), ("signal", [_account(None, one) for one in _TWO]),
    ("discord", [_account("one", "1"), _account("two", "2")]),
    ("signal", [_account(None, "+\u0661\u0665\u0665\u0665\u0660\u0661\u0669\u0669")]),
    ("signal", [{"id": "x", "accounts": "+15550199999"}]),
    ("signal", [{"id": "x", "accounts": {"+15550199999": True}}]),
    ("signal", [{"id": "x", "accounts": [15550199999]}]),
    ("signal", [["+15550199999"]]), ("discord", ["nora.test"]), ("discord", [{"name": ["n"]}]),
], ids=["two numbers", "two numbered accounts", "two named accounts", "other digits", "text",
        "object", "a bare number", "no object", "a bare name", "a list for a name"])
async def test_an_answer_that_names_not_exactly_one_is_not_known(
        platform: str, accounts: list[Any]) -> None:
    assert await _bridge(platform, *accounts).own_address() is None


@pytest.mark.parametrize("platform", ["signal", "telegram"])
async def test_a_bridge_that_does_not_say_whose_it_is_leaves_it_unknown(platform: str) -> None:
    assert await _bridge(platform).own_address() is None


async def test_each_platform_with_an_account_is_named_and_what_is_not_known_now_is_said_so(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(own_reach, "_ANSWER_SECONDS", 0.01)

    class _Hangs(_Says):
        async def own_accounts(self) -> tuple[dict[str, Any], ...]:
            await asyncio.Event().wait()
            raise AssertionError

    known = _account("nora_example", "7000000001")
    states = {"telegram": "live", "discord": "live", "instagram": "degraded",
              "whatsapp": "not_set_up", "signal": "live"}
    adapters: dict[str, Any] = {name: _bridge(name, known) for name in states}
    adapters["discord"]._calls = _Hangs()
    adapters["signal"] = object()  # without a bridge she reads no private message there
    registry = SimpleNamespace(
        adapters=adapters, states=states, is_live=lambda name: states[name] == "live")
    assert await reached_at(registry) == {
        "telegram": "nora_example", "discord": None, "instagram": None}
