"""Social acts from the configured composition to the platform backend and back."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestServer

from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.config_social_actions import SocialActionsConfig
from nora.domain.models import NormalizedMessage, PersonRef
from nora.infra.social.write_bridge import (
    DurableHaltStore,
    NonceLedger,
    SocialWriteBridge,
    UpstreamWriteResult,
)
from nora.memory import ActEnvelope
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Policy
from nora.social.wire import clients
from nora.testing import InMemoryActStore

_AUTH, _SECRET = "generated-write-token", "generated-signing-secret"
_LINK = "https://www.instagram.com/p/ABC123/"
_TOOLS = {"social_engage", "social_relation"}


class _Platform:
    """Holds which posts are liked, and refuses any other operation."""

    def __init__(self) -> None:
        self.liked: set[str] = set()

    async def perform(
        self, *, network: str, account: str, operation: str, canonical_target_id: str,
        idempotency_key: str | None = None,
    ) -> UpstreamWriteResult:
        if operation != "media_like":
            return UpstreamWriteResult(ok=False, code="unsupported", http_status=501)
        self.liked.add(canonical_target_id)
        return UpstreamWriteResult(ok=True)

    async def verify_state(self, **_: Any) -> bool | None:
        return None

    async def list_requests(self, **_: Any) -> tuple[bool, list[dict[str, Any]], str]:
        return False, [], "unsupported"


def _surface(example_config: Any, url: str, **grants: tuple[str, ...]) -> dict[str, Any]:
    """The tools a called turn gets from `[social.actions]` as the daemon wires it."""
    actions = SocialActionsConfig(
        enabled=True, write_bridge_url=url, enabled_networks=("instagram",),
        tier1_enabled=True, tier2_enabled=True, **grants,
    )
    cfg = example_config.model_copy(update={
        "social": example_config.social.model_copy(update={"actions": actions})})
    people = Persons({"casey": PersonRef("casey", "Casey")}, {("signal", "account-casey"): "casey"})
    wired = clients(
        Policy(()), cfg, people, act_envelope=ActEnvelope(InMemoryActStore()), metrics=Metrics())
    text = f"like {_LINK}"
    surface = ToolRegistry(social_actions=wired.social_actions).surface(
        store=None, conversation_id="room-1", conversation_type="group", persons=people,
        deliverer=None, metrics=Metrics(),
        room=Room(
            platform="signal", conversation_id="room-1", roster_source=None, persons=people,
            tagger=PersonRef("casey", "Casey"),
        ),
        question=text, supplied_unit="unit-1",
        message=NormalizedMessage("signal", "room-1", "group", "account-casey", None, 1, text, {}),
    )
    return {tool.tool_name: tool for tool in surface.tools if tool.tool_name in _TOOLS}


@pytest.fixture(autouse=True)
def _credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NORA_SOCIAL_WRITE_TOKEN", _AUTH)
    monkeypatch.setenv("NORA_SOCIAL_ACTION_SECRET", _SECRET)


async def test_a_configured_grant_likes_the_post_and_no_other(
    example_config: Any, tmp_path: Path,
) -> None:
    platform = _Platform()
    bridge = SocialWriteBridge(
        auth_token=_AUTH, signing_secret=_SECRET.encode(), backend=platform,
        halt_store=DurableHaltStore(tmp_path / "halts.json"),
        nonces=NonceLedger(tmp_path / "nonces.sqlite3"),
    )
    async with TestServer(bridge.app()) as server:
        tools = _surface(
            example_config, str(server.make_url("")),
            permitted_rooms=("room-1",), permitted_callers=("casey",),
        )
        assert set(tools) == _TOOLS
        done = await tools["social_engage"](action="like", link=_LINK)
        assert done["status"] == "ok"
        listed = await tools["social_relation"](action="list_requests")
        assert (listed["status"], listed["reason"]) == ("unavailable", "unsupported")
    assert platform.liked == {"post:ABC123"}


@pytest.mark.parametrize("grants", [
    {}, {"permitted_rooms": ("room-1",)}, {"permitted_callers": ("casey",)},
    {"permitted_rooms": ("room-2",), "permitted_callers": ("casey",)},
])
def test_an_empty_configured_list_offers_neither_tool(
    example_config: Any, grants: dict[str, tuple[str, ...]],
) -> None:
    assert _surface(example_config, "http://127.0.0.1:9", **grants) == {}
