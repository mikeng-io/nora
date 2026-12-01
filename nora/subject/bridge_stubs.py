"""Isolated platform bridges, built from a case world's transports and handles.

Each stub stands at the HTTP boundary the production clients already use:
identity at `/v1/self`, liveness at `/v1/health`, Instagram's direct-mode
`GET /health`, and Signal's effects at `/v1/actions` through the production
action ledger. Any other request a stub does not serve is an undeclared world
call, which the environment records and fails the trial on.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from aiohttp import web

from nora.domain.ports import RosterSource
from nora.platform.bridge.service import (
    ActionReply,
    DurableActionService,
    action_http_status,
    action_response,
)
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import EvidenceError

#: A transport state -> the `/v1/health` body (`ok`, `degraded`) the client reads.
_HEALTH = {"up": (True, False), "reconnecting": (False, False), "needs_a_person": (False, True)}
_PLATFORMS = frozenset({"signal", "discord", "whatsapp", "instagram"})
SIGNAL_OPS = frozenset({"send", "react"})


class BridgeStubs:
    """Serve one case's declared bridge state; Signal's actions land in the owned ledger."""

    def __init__(self, transports: Mapping[str, str], handles: Mapping[str, str]) -> None:
        if set(transports) - _PLATFORMS or set(handles) - _PLATFORMS or any(
            state not in (*_HEALTH, "not_running") for state in transports.values()
        ):
            raise ValueError("invalid world transport declaration")
        self.transports = dict(transports)
        self.handles = dict(handles)
        self.environment: IsolatedServices | None = None
        self._actions: DurableActionService | None = None
        self._signal_roster: tuple[str, RosterSource] | None = None

    def overrides(self) -> dict[str, Any]:
        """A `not_running` adapter is absent from the composed registry."""
        return {f"platforms.{platform}.enabled": False
                for platform, state in self.transports.items() if state == "not_running"}

    def wire_actions(
        self, runtime: Any, clock_ms: Callable[[], int], outcomes: Mapping[str, str],
    ) -> None:
        """Bind Signal's `/v1/actions` to the composed runtime's own ledger."""
        reader = next((r for r in runtime.readers if r._platform == "signal"), None)
        if reader is None:
            return

        async def execute(action: Mapping[str, Any]) -> ActionReply:
            if self.transports.get("signal", "up") != "up":
                return ActionReply("rejected", kind="transport", message="Signal is not up")
            if action["op"] in outcomes:
                return ActionReply(outcomes[action["op"]])
            return ActionReply("confirmed", platform_ms=clock_ms())

        self._actions = DurableActionService(
            store=runtime.store, platform="signal", account_key=reader._account_key,
            execute=execute, receipt_intents=frozenset, ops=SIGNAL_OPS,
        )

    def wire_signal_roster(self, room: str, source: RosterSource) -> None:
        """Use the snapshot's roster for the case's Signal room."""
        self._signal_roster = room, source

    async def _roster_members(self, room: str) -> list[dict[str, str]] | None:
        if (self._signal_roster is None or self._signal_roster[0] != room
                or self.transports.get("signal", "up") != "up"):
            return None
        roster = await self._signal_roster[1].roster(conversation_id=room)
        if not roster.available:
            return None
        return [
            dict(zip(("number", "uuid", "username"), sorted(ids), strict=False))
            for ids in roster.members
        ]

    async def _bridge_roster(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except ValueError:
            return self._undeclared(request)
        if not isinstance(body, dict) or body.get("op") != "roster":
            return self._undeclared(request)
        params = body.get("params")
        if not isinstance(params, dict) or not isinstance(params.get("conversation_id"), str):
            return self._undeclared(request)
        members = await self._roster_members(params["conversation_id"])
        return web.json_response({"available": members is not None, "members": members or []})

    async def _signal_directory(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except ValueError:
            return self._undeclared(request)
        if not isinstance(body, dict) or body.get("method") != "listGroups":
            return self._undeclared(request)
        groups = []
        if self._signal_roster is not None:
            room = self._signal_roster[0]
            members = await self._roster_members(room)
            if members is not None:
                groups.append({"id": room, "isMember": True, "members": members})
        return web.json_response({"jsonrpc": "2.0", "id": body.get("id"), "result": groups})

    def _undeclared(self, request: web.Request) -> web.Response:
        if self.environment is None:
            raise EvidenceError("bridge stub is unbound")
        self.environment.unrecorded_response(
            service="bridge", method=request.method, path=request.raw_path)
        return web.Response(status=400)

    async def _signal_action(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self._undeclared(request)
        if self._actions is None:
            raise EvidenceError("bridge stub has no action ledger")
        reply = await self._actions.run(body)
        wire = action_response(str(body.get("action_id", "")), reply)
        return web.json_response(wire, status=action_http_status(reply))

    def add_routes(
        self, platform: str, app: web.Application, *,
        direct: bool, fallback_handle: str | None = None,
    ) -> None:
        """The platform's declared responses, ahead of any recorded catch-all."""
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
        if platform == "signal":
            app.router.add_post("/v1/actions", self._signal_action)
            if self._signal_roster is not None:
                if direct:
                    app.router.add_post("/api/v1/rpc", self._signal_directory)
                else:
                    app.router.add_post("/v1/reads", self._bridge_roster)

    @staticmethod
    def _instagram_health(state: str, handle: str) -> Callable[[web.Request], Any]:
        async def health(request: web.Request) -> web.Response:
            return web.json_response({
                "session": "authenticated" if state == "up" else state,
                "self": {"username": handle.lstrip("@"), "fbid": "1"},
            })

        return health
