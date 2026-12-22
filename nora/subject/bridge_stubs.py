"""Case bridges serve `/v1/self`, `/v1/health`, attachment custody and ledger-backed `/v1/actions`.
Discord serves cache reads and the private channel snapshot; Instagram serves
direct-mode `/health` identity. Room members are read from the recorded
roster, never a bridge. Undeclared requests fail the trial.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from aiohttp import web

from nora.platform.bridge.service import (
    ActionReply,
    DurableActionService,
    _reply_from_row,
    action_http_status,
    action_response,
)
from nora.platform.bridge.wire import attachment_key_ok
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import EvidenceError

#: A transport state -> the `/v1/health` body (`ok`, `degraded`) the client reads.
_HEALTH = {"up": (True, False), "reconnecting": (False, False), "needs_a_person": (False, True)}
_PLATFORMS = frozenset({"signal", "discord", "whatsapp", "instagram", "telegram"})
ACTION_OPS = frozenset({"send", "react"})
ACTION_OUTCOME_PLATFORMS = frozenset({"signal", "whatsapp", "instagram"})
DISCORD_CHANNELS_ENV = "NORA_EVAL_DISCORD_CHANNELS"
#: Signal custody's production bound; the eval GIFs are far below it, and the
#: same refusal shape keeps oversized test payloads honest.
MAX_ATTACHMENT_BYTES = 64 * 1024 * 1024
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
        self._actions: dict[str, DurableActionService] = {}
        self._attachments: dict[str, dict[str, bytes]] = {}

    def overrides(self) -> dict[str, Any]:
        """A `not_running` adapter is absent from the composed registry."""
        return {f"platforms.{platform}.enabled": False
                for platform, state in self.transports.items() if state == "not_running"}

    def wire_actions(
        self, runtime: Any, clock_ms: Callable[[], int], outcomes: Mapping[str, Mapping[str, str]],
    ) -> None:
        """Bind case-owned bridge sends and reactions to the production action ledger."""
        for reader in runtime.readers:
            if reader._platform in _PLATFORMS:
                self._actions[reader._platform] = DurableActionService(
                    store=runtime.store, platform=reader._platform, account_key=reader._account_key,
                    execute=partial(self._execute, reader._platform, clock_ms, outcomes),
                    receipt_intents=frozenset, ops=ACTION_OPS,
                )

    async def _execute(
        self, platform: str, clock_ms: Callable[[], int],
        outcomes: Mapping[str, Mapping[str, str]], action: Mapping[str, Any],
    ) -> ActionReply:
        if self.transports.get(platform, "up") != "up":
            return ActionReply("rejected", kind="transport", message="Bridge transport is not up")
        if outcome := outcomes.get(platform, {}).get(action["op"]):
            return ActionReply(outcome)
        return ActionReply("confirmed", platform_ms=clock_ms())

    async def _discord_reads(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except ValueError:
            return self._undeclared(request)
        if not isinstance(body, dict) or not isinstance(params := body.get("params"), dict):
            return self._undeclared(request)
        op = body.get("op")
        if op in ("member_presence", "voice_presence", "members", "channel"):
            return self._cache_unavailable()
        if op != "channels" or not isinstance(params.get("guild_id"), str):
            return self._undeclared(request)
        channels = (self._channels or {}).get(params["guild_id"])
        if channels is None:
            return self._cache_unavailable()
        return web.json_response(
            {"available": True, "value": {"channels": dict(channels), "threads": {}}})

    @staticmethod
    async def _music_unavailable(_request: web.Request) -> web.Response:
        return web.Response(status=503, text="music session unavailable")

    @staticmethod
    def _cache_unavailable() -> web.Response:
        return web.json_response(
            {"available": False, "value": None, "reason": "cache_unavailable"})

    def _undeclared(self, request: web.Request) -> web.Response:
        if self.environment is None:
            raise EvidenceError("bridge stub is unbound")
        self.environment.unrecorded_response("bridge", request)
        return web.Response(status=400)

    async def _put_attachment(self, platform: str, request: web.Request) -> web.Response:
        """The bridge's immutable outbound custody write, in memory for one case."""
        key = request.match_info["key"]
        if not attachment_key_ok(key):
            return web.json_response({"error": "bad key"}, status=400)
        body = await request.clone(client_max_size=MAX_ATTACHMENT_BYTES + 1).read()
        if len(body) > MAX_ATTACHMENT_BYTES:
            return web.json_response({"error": "too large"}, status=413)
        custody = self._attachments.setdefault(platform, {})
        if key in custody and custody[key] != body:
            return web.json_response({"error": "key conflict"}, status=409)
        custody[key] = body
        return web.Response(status=201)

    async def _get_attachment(self, platform: str, request: web.Request) -> web.Response:
        key = request.match_info["key"]
        if not attachment_key_ok(key):
            return web.json_response({"error": "bad key"}, status=400)
        try:
            body = self._attachments.get(platform, {})[key]
        except KeyError:
            return web.json_response({"error": "unknown"}, status=404)
        return web.Response(body=body)

    async def _action(self, platform: str, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self._undeclared(request)
        if platform in {"whatsapp", "instagram"}:
            op = body.get("op")
            if not isinstance(op, str) or op not in ACTION_OPS:
                return self._undeclared(request)
        actions = self._actions.get(platform)
        if actions is None:
            raise EvidenceError("bridge stub has no action ledger")
        reply = await actions.run(body)
        wire = action_response(str(body.get("action_id", "")), reply)
        return web.json_response(wire, status=action_http_status(reply))

    async def _action_status(self, platform: str, request: web.Request) -> web.Response:
        action_id = request.match_info["action_id"]
        row = await self._actions[platform].get(action_id)
        if row is None:
            return web.json_response({"error": "unknown action"}, status=404)
        return web.json_response(action_response(action_id, _reply_from_row(row)))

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
        ok, degraded = _HEALTH[state]

        async def health(request: web.Request) -> web.Response:
            return web.json_response({"ok": ok, "degraded": degraded})

        app.router.add_get("/v1/health", health)
        if handle is not None:
            async def identity(request: web.Request) -> web.Response:
                return web.json_response({"primary": handle, "aliases": []})

            app.router.add_get("/v1/self", identity)
        if platform == "discord" and not recorded:
            app.router.add_post("/v1/reads", self._discord_reads)
            # No voice session exists in a replayed world, so its state is unknown.
            app.router.add_post("/v1/music/{op}", self._music_unavailable)
        if platform == "signal" or not direct:
            app.router.add_post("/v1/actions", partial(self._action, platform))
            app.router.add_get("/v1/actions/{action_id}", partial(self._action_status, platform))
        if not direct:
            app.router.add_put("/v1/attachments/{key}", partial(self._put_attachment, platform))
            app.router.add_get("/v1/attachments/{key}", partial(self._get_attachment, platform))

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
