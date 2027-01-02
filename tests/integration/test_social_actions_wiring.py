"""Social acts from the configured composition to the platform backend and back."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientConnectorError, ClientSession, web
from aiohttp.test_utils import TestServer

from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.tool_deps import (
    SocialWebDeps,
    ToolCollaborators,
)
from nora.config.social import SocialActionsConfig
from nora.domain.models import NormalizedMessage, PersonRef
from nora.domain.social_actions import ActionOutcome, RateLimit, WriteCap
from nora.infra.social.action_client import InstagramSocialActionAdapter
from nora.infra.social.write_bridge import (
    ActionRateLimiter,
    DurableHaltStore,
    NonceLedger,
    SocialWriteBridge,
    UpstreamStateRead,
    UpstreamWriteResult,
)
from nora.infra.social.write_bridge_server import REQUIRED_ENV
from nora.memory import ActEnvelope
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Policy
from nora.social.app.actions import SocialActionExecutor, TurnActionContext
from nora.social.wire import clients
from nora.testing import (
    FakeInstagramAccountLookup,
    FakeSocialSubjectIndex,
    InMemoryActStore,
)
from tests.builders import HONG_KONG
from tests.ports import lease_port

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

    async def verify_state(self, **_: Any) -> UpstreamStateRead:
        return UpstreamStateRead("unavailable", "unsupported")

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
        Policy(()), cfg, people, zone=HONG_KONG, act_envelope=ActEnvelope(InMemoryActStore()),
        metrics=Metrics())
    text = f"like {_LINK}"
    surface = ToolRegistry(
                zone=HONG_KONG,
                collaborators=ToolCollaborators(social_web=SocialWebDeps(social_actions=wired.social_actions)),
            ).surface(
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


@asynccontextmanager
async def _served(bridge: SocialWriteBridge) -> AsyncIterator[str]:
    """Serve as `web.run_app` does: unlike `TestServer`, a caller that hangs up cancels nothing."""
    runner = web.AppRunner(bridge.app())
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        host, port = runner.addresses[0][:2]
        yield f"http://{host}:{port}"
    finally:
        await runner.cleanup()


class _Impatient(InstagramSocialActionAdapter):
    """Waits 50 ms for an act and as long as it needs for anything else."""

    async def execute(self, **kwargs: Any) -> ActionOutcome:
        self._timeout_seconds = 0.05
        try:
            return await super().execute(**kwargs)
        finally:
            self._timeout_seconds = 10.0


async def test_an_act_still_waiting_on_the_bridge_is_uncertain_until_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The caller gives up at 50 ms while the bridge spaces the act by 200 ms, on a gate the
    test opens, so a slow machine cannot end the wait early."""
    gate, ended, waits, following = asyncio.Event(), asyncio.Event(), [], False

    class _Follows(_Platform):
        async def perform(self, **kwargs: Any) -> UpstreamWriteResult:
            nonlocal following
            following = True
            return UpstreamWriteResult(ok=True)

        async def verify_state(self, **_: Any) -> UpstreamStateRead:
            return UpstreamStateRead("present" if following else "absent")

    async def spacing(seconds: float) -> None:
        waits.append(seconds)
        await gate.wait()

    bridge = SocialWriteBridge(
        auth_token=_AUTH, signing_secret=_SECRET.encode(), backend=_Follows(),
        halt_store=DurableHaltStore(tmp_path / "halts.json"),
        nonces=NonceLedger(tmp_path / "nonces.sqlite3"),
        limiter=ActionRateLimiter(
            {"follow": RateLimit(5, 3600.0, jitter_seconds=0.2)},
            path=tmp_path / "nonces.sqlite3", sleep=spacing,
            jitter_fn=lambda bound: bound),
    )
    acts = InMemoryActStore()
    ctx = TurnActionContext(
        caller_id="casey", unit_id="unit-1", room_id="room-1", occasion="called",
        pass_id="signal:room-1:1", user_message_text="follow @alice.ig",  # noqa: S106
    )
    async with _served(bridge) as url:
        adapter = _Impatient(base_url=url, auth_token=_AUTH)
        executor = SocialActionExecutor(
            zone=HONG_KONG,
            adapters={"instagram": adapter}, envelope=ActEnvelope(acts),
            subjects=FakeSocialSubjectIndex(
                {"alice": "1001"}, units={"unit-1": frozenset({"alice", "casey"})}),
            accounts=FakeInstagramAccountLookup({"alice.ig": "1001"}),
            signing_secret=_SECRET.encode(), enabled_tiers={"instagram": frozenset({2})},
            permitted_rooms=frozenset({"room-1"}), permitted_callers=frozenset({"casey"}),
        )

        async def follow() -> Any:
            return await executor.relation(
                network="instagram", verb=WriteCap.FOLLOW, ctx=ctx, handle="alice.ig")

        lost = await follow()
        assert (lost.reason, lost.verdict, waits) == ("uncertain_timeout", "uncertain", [0.2])
        (act_id,) = acts.acts
        assert await adapter.act_progress(act_id=act_id) == "in_flight"
        assert (await follow()).reason == "duplicate_act"
        assert [o.verdict for o in acts.outcomes[act_id]] == ["uncertain"]

        note = bridge._note

        def noted(act: str, progress: Any) -> None:
            note(act, progress)
            ended.set()

        monkeypatch.setattr(bridge, "_note", noted)
        gate.set()
        await asyncio.wait_for(ended.wait(), timeout=10)
        settled = await follow()
        assert (settled.status, settled.reason, settled.verdict) == (
            "ok", "reconciled_done", "done")
        assert len(waits) == 1
        assert [o.verdict for o in acts.outcomes[act_id]] == ["uncertain", "done"]


async def test_the_served_bridge_logs_no_post(tmp_path: Path) -> None:
    """The process a release runs, asked about one post: its log never names it."""
    port = lease_port()
    env = {name: f"generated-{name}" for name in REQUIRED_ENV} | {
        "PATH": os.environ["PATH"], "NORA_SOCIAL_WRITE_STATE_DIR": str(tmp_path),
        "NORA_INSTAGRAM_BRIDGE_URL": f"http://127.0.0.1:{lease_port()}",
        "NORA_SOCIAL_WRITE_BRIDGE_PORT": str(port)}
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "nora.infra.social.write_bridge_server", env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    query = "network=instagram&account=primary&verb=like&canonical_target_id=post:ABC123"
    try:
        async with asyncio.timeout(20), ClientSession(headers={
                "Authorization": f"Bearer {env['NORA_SOCIAL_WRITE_TOKEN']}"}) as client:
            while True:
                try:
                    answer = await client.get(f"http://127.0.0.1:{port}/v1/state?{query}")
                    break
                except ClientConnectorError:
                    assert process.returncode is None
                    await asyncio.sleep(0.05)
            assert (await answer.json())["error"]["code"] == "unavailable"
    finally:
        if process.returncode is None:
            process.terminate()
        logged, _ = await process.communicate()
    assert b"ABC123" not in logged, logged.decode()
