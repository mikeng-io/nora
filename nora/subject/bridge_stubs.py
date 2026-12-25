"""Case bridges serve the `platform` contract over the case's ledger, and the health its world
declares. Discord tells the private channel snapshot; Instagram serves its direct mode's `/health`.
Room members are read from the recorded roster, never a bridge. Undeclared requests fail the
trial."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from aiohttp import web

from nora.platform.bridge.contract import (
    NoSuchThingError,
    OwnAccountItem,
    PlatformActivityQuery,
    PlatformMembersQuery,
    PlatformRoomItem,
    PlatformRoomsQuery,
    PlatformServer,
)
from nora.platform.bridge.operations import BridgeActionRecords
from nora.platform.bridge.service import ActionReply, DurableActionService
from nora.platform.bridge.serving import health_parts
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import EvidenceError
from nora.subject.platform_bridge import LateRecords, SaidByPlatform, StandInBridge

#: A transport state -> what the bridge's health says of its session and its sign-in.
_HEALTH: dict[str, dict[str, Any]] = {
    "up": {"session": None}, "reconnecting": {"session": "reconnecting"},
    "needs_a_person": {"session": "signed_out", "sign_in": "signed_out"}}
_QUERIES = "/v1/platform/queries"
_PLATFORMS = frozenset({"signal", "discord", "whatsapp", "instagram", "telegram"})
ACTION_OPS = frozenset({"send", "react"})
ACTION_OUTCOME_PLATFORMS = frozenset({"signal", "whatsapp", "instagram"})
DISCORD_CHANNELS_ENV = "NORA_EVAL_DISCORD_CHANNELS"
GuildChannels = Mapping[str, Mapping[str, str]]
#: Image providers and their OAuth issuers; a subject never reaches the deployment's.
IMAGE_ENDPOINTS = (
    "image_gen.openai.base_url", "image_gen.xai.base_url", "image_gen.xai.issuer_url",
    "image_gen.openai_codex.base_url", "image_gen.openai_codex.issuer_url",
)


def discord_channels() -> GuildChannels | None:
    """The deploy host's private `{guild_id: {channel_id: name}}` snapshot, or None when unset."""
    raw = os.environ.get(DISCORD_CHANNELS_ENV, "").strip()
    if not raw:
        return None
    try:
        snapshot = json.loads(Path(raw).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(f"{DISCORD_CHANNELS_ENV} names no readable JSON file") from None
    if not isinstance(snapshot, dict) or not all(
        guild and isinstance(channels, dict)
        and all(channel and isinstance(name, str) for channel, name in channels.items())
        for guild, channels in snapshot.items()
    ):
        raise ValueError(f"{DISCORD_CHANNELS_ENV} must map guild IDs to channel ID/name maps")
    return snapshot


class _Snapshot(SaidByPlatform):
    """The rooms of the private snapshot; a server it does not hold is unavailable, never empty."""

    def __init__(self, account: OwnAccountItem | None, channels: GuildChannels) -> None:
        super().__init__(account)
        self._channels = channels

    async def rooms(self, query: PlatformRoomsQuery) -> list[PlatformRoomItem] | None:
        guild = query.within or (query.room or "").partition("/")[0]
        channels = self._channels.get(guild)
        return None if channels is None else [
            PlatformRoomItem(id=f"{guild}/{channel}", name=name,
                             server=PlatformServer(id=guild, name=None))
            for channel, name in channels.items()
            if query.room in (None, f"{guild}/{channel}")]

    async def members(self, _query: PlatformMembersQuery) -> None:
        """No case declares one here: her members come from the recorded roster."""
        raise NoSuchThingError

    async def activity(self, _query: PlatformActivityQuery) -> None:
        raise NoSuchThingError


class BridgeStubs:
    """Serve one case's declared bridge state and settle actions in its ledger."""

    def __init__(self, transports: Mapping[str, str], handles: Mapping[str, str],
                 channels: GuildChannels | None = None) -> None:
        if set(transports) - _PLATFORMS or set(handles) - _PLATFORMS or any(
            state not in (*_HEALTH, "not_running") for state in transports.values()
        ):
            raise ValueError("invalid world transport declaration")
        self.transports = dict(transports)
        self.handles = dict(handles)
        self._channels = channels
        self.environment: IsolatedServices | None = None
        self._actions: dict[str, BridgeActionRecords] = {}
        self._outcomes: Mapping[str, Mapping[str, str]] = {}
        self._clock_ms: Callable[[], int] = lambda: 0

    def overrides(self) -> dict[str, Any]:
        """A `not_running` adapter is absent from the composed registry."""
        return {f"platforms.{platform}.enabled": False
                for platform, state in self.transports.items() if state == "not_running"}

    def wire_actions(
        self, runtime: Any, clock_ms: Callable[[], int], outcomes: Mapping[str, Mapping[str, str]],
    ) -> None:
        """Bind case-owned bridge sends and reactions to the production action ledger."""
        self._clock_ms, self._outcomes = clock_ms, outcomes
        for reader in runtime.readers:
            if reader._platform in _PLATFORMS:
                self._actions[reader._platform] = BridgeActionRecords(DurableActionService(
                    store=runtime.store, platform=reader._platform, account_key=reader._account_key,
                    execute=partial(self._execute, reader._platform), receipt_intents=frozenset,
                    ops=ACTION_OPS), source=f"{reader._platform}-bridge")

    async def _execute(self, platform: str, action: Mapping[str, Any]) -> ActionReply:
        if self.transports.get(platform, "up") != "up":
            return ActionReply("rejected", kind="transport", message="Bridge transport is not up")
        if outcome := self._outcomes.get(platform, {}).get(action["op"]):
            return ActionReply(outcome)
        return ActionReply("confirmed", platform_ms=self._clock_ms())

    @staticmethod
    async def _music_unavailable(_request: web.Request) -> web.Response:
        return web.Response(status=503, text="music session unavailable")

    @staticmethod
    async def _no_player(_request: web.Request) -> web.Response:
        # An end, as one that is only away would be asked again for a minute.
        return web.json_response({"outcome": "unsupported", "payload": None})

    def _undeclared(self, request: web.Request) -> web.Response:
        if self.environment is None:
            raise EvidenceError("bridge stub is unbound")
        self.environment.unrecorded_response("bridge", request)
        return web.Response(status=400)

    def _ledger(self, platform: str) -> BridgeActionRecords:
        records = self._actions.get(platform)
        if records is None:
            raise EvidenceError("bridge stub has no action ledger")
        return records

    def _answered(
        self, platform: str, request: web.Request, answer: web.StreamResponse,
    ) -> web.StreamResponse:
        """The answer, unless no case declared what was asked for."""
        said = json.loads(answer.text or "{}") if isinstance(answer, web.Response) and (
            answer.content_type == "application/json") else {}
        undeclared = said.get("outcome") == "unsupported" and platform in {"whatsapp", "instagram"}
        if answer.status == 400 or undeclared or (
                request.path == _QUERIES and said.get("outcome") == "nothing_found"):
            return self._undeclared(request)
        return answer

    def add_routes(
        self, platform: str, app: web.Application, *,
        direct: bool, fallback_handle: str | None = None, recorded: bool = False,
    ) -> None:
        """The platform's declared responses, ahead of any recorded catch-all.

        A recorded world answers its own reads: the channel snapshot serves only
        a platform the case world does not record."""
        state = self.transports.get(platform, "up")
        handle = self.handles.get(platform, fallback_handle)
        if state not in _HEALTH:  # `not_running`: the adapter is absent, nothing answers
            return
        if platform == "instagram" and direct:
            if handle is not None:
                app.router.add_get("/health", self._instagram_health(state, handle))
            return
        account = None if handle is None else OwnAccountItem(
            id=handle, name=None, accounts=[handle])
        StandInBridge(
            platform, _Snapshot(account, self._channels or {}) if platform == "discord"
            else SaidByPlatform(account), offers=ACTION_OPS, health=health_parts(**_HEALTH[state]),
            records=LateRecords(partial(self._ledger, platform)),
            reply=partial(self._execute, platform),
        ).serve_on(app, answered=partial(self._answered, platform),
                   without=frozenset({_QUERIES}) if platform != "discord" or recorded
                   else frozenset())
        if platform == "discord" and not recorded:
            # No voice session exists in a replayed world, so its state is unknown.
            app.router.add_post("/v1/voice/operations", self._no_player)
            app.router.add_get("/v1/voice/lists", self._music_unavailable)

    @staticmethod
    def _instagram_health(state: str, handle: str) -> Callable[[web.Request], Any]:
        async def health(request: web.Request) -> web.Response:
            return web.json_response({
                "session": "authenticated" if state == "up" else state,
                "self": {"username": handle.lstrip("@"), "fbid": "1"},
            })

        return health


async def _image_provider_unavailable(_request: web.Request) -> web.Response:
    return web.Response(status=503, text="no image provider in evaluation")


async def _image_issuer_discovery(request: web.Request) -> web.Response:
    # Discovery names this stand-in's own token endpoint: an unreachable
    # discovery would make the lane fall back to the provider's real one.
    return web.json_response(
        {"token_endpoint": f"{request.scheme}://{request.host}/oauth2/token"})


def stub_services(
    cfg: Any, bridge: BridgeStubs, apps: dict[str, web.Application],
    handles: Mapping[str, str] = {},
) -> None:
    """Serve every enabled platform `apps` does not bind from `bridge`; refuse image providers.

    The deployment's image providers and OAuth issuers answer `unavailable` unless
    `apps` binds them: a subject never spends production's image quota or rotates its logins.
    """
    for name in type(cfg.platforms).model_fields:
        platform = getattr(cfg.platforms, name)
        path = f"platforms.{name}.base_url"
        if platform.enabled and path not in apps:
            apps[path] = app = web.Application()
            bridge.add_routes(name, app, direct=platform.mode == "direct",
                              fallback_handle=handles.get(name, f"eval-self-{name}"))
    unavailable = web.Application()
    unavailable.router.add_get("/.well-known/openid-configuration", _image_issuer_discovery)
    unavailable.router.add_route("*", "/{tail:.*}", _image_provider_unavailable)
    for path in IMAGE_ENDPOINTS:
        apps.setdefault(path, unavailable)
