"""Serve signal-cli JSON-RPC and SSE over aiohttp to exercise production clients. A dropped response
leaves delivery uncertain even on failure. An explicit RPC error rejects the request. Record
accepted calls to verify upstream effects."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Callable
from typing import Any

from aiohttp import web


class FakeSignalDaemon:
    """signal-cli daemon-mode double: `/api/v1/events` SSE + `/api/v1/rpc`."""

    def __init__(self, *, attachments: dict[str, bytes] | None = None,
                 attachment_result_shape: str = "object",
                 sent_at_ms: int = 1700000000001) -> None:
        self.sent_at_ms = sent_at_ms
        self.sent: list[dict[str, Any]] = []
        self.reactions: list[dict[str, Any]] = []
        self.polls: list[dict[str, Any]] = []
        self.attachment_reads: list[str] = []
        self.rpc_calls: list[str] = []
        self.groups: list[dict[str, Any]] = []
        # `drop_next_rpc` severs the connection that many times — the real
        # "answer lost" window. `rpc_errors` answers a named method with a
        # JSON-RPC error instead of a result.
        self.drop_next_rpc = 0
        self.rpc_errors: set[str] = set()
        self._attachments = dict(attachments or {})
        self._attachment_result_shape = attachment_result_shape
        self._events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    async def emit(self, event: dict[str, Any]) -> None:
        """Queue one signal-cli receive event onto the SSE stream."""
        await self._events.put(event)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/api/v1/events", self.events)
        app.router.add_post("/api/v1/rpc", self.rpc)
        return app

    async def events(self, request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(
            status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        while True:
            event = await self._events.get()
            if event is None:  # test closed the stream
                break
            try:
                await resp.write(
                    f"data: {json.dumps(event)}\n\n".encode())
            except (ConnectionError, asyncio.CancelledError):
                break
        return resp

    async def rpc(self, request: web.Request) -> web.Response:
        body = await request.json()
        method = str(body.get("method"))
        params = dict(body.get("params") or {})
        self.rpc_calls.append(method)
        response = self._dispatch(method, params, body.get("id"))
        if self.drop_next_rpc and method in (
                "send", "sendReaction", "sendPollCreate", "sendPollVote"):
            # The effect ABOVE already ran — only the answer is lost. That is
            # exactly the deployed ambiguity the bridge must record as
            # `uncertain`: it cannot say the effect did not land.
            self.drop_next_rpc -= 1
            raise ConnectionResetError("answer lost")
        return response

    def _dispatch(self, method: str, params: dict[str, Any],
                  request_id: Any) -> web.Response:
        if method in self.rpc_errors:
            return web.json_response({
                "jsonrpc": "2.0", "id": request_id,
                "error": {"code": -32000, "message": f"{method} refused"}})
        if method == "send":
            self.sent.append({"params": params, "id": request_id})
            return web.json_response(
                {"jsonrpc": "2.0", "id": request_id,
                 "result": {"timestamp": self.sent_at_ms}})
        if method in ("sendPollCreate", "sendPollVote"):
            self.polls.append({"method": method, "params": params, "id": request_id})
            return web.json_response(
                {"jsonrpc": "2.0", "id": request_id,
                 "result": {"timestamp": self.sent_at_ms + len(self.polls)}})
        if method == "sendReaction":
            self.reactions.append({"params": params, "id": request_id})
            return web.json_response(
                {"jsonrpc": "2.0", "id": request_id, "result": {}})
        if method == "getAttachment":
            aid = str(params.get("id"))
            self.attachment_reads.append(aid)
            raw = self._attachments.get(aid, b"")
            encoded = base64.b64encode(raw).decode()
            result = encoded if self._attachment_result_shape == "string" else {"data": encoded}
            return web.json_response(
                {"jsonrpc": "2.0", "id": request_id, "result": result})
        if method == "listGroups":
            return web.json_response(
                {"jsonrpc": "2.0", "id": request_id, "result": self.groups})
        if method == "getUserStatus":
            return web.json_response(
                {"jsonrpc": "2.0", "id": request_id,
                 "result": {"isRegistered": True}})
        return web.json_response({
            "jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32601, "message": f"unknown method {method}"}})


_DEFAULT_GROUPS = ({"id": "g1", "members": [{"number": "+852111"}]},)


def signal_bridge_reads(
    groups: Callable[[], list[dict[str, Any]]] = lambda: list(_DEFAULT_GROUPS),
) -> web.Application:
    """The Signal bridge's reads (`/v1/self`, `/v1/health`, `POST /v1/reads` op
    `roster` from signal-cli `listGroups` records), shaped as the bridge answers.
    The one fake of it, so a route change is made once."""
    application = web.Application()

    async def read(request: web.Request) -> web.Response:
        return web.json_response({
            "/v1/self": {"primary": "generated-self", "aliases": []},
            "/v1/health": {"ok": True},
        }[request.path])

    async def reads(request: web.Request) -> web.Response:
        body = await request.json()
        if body.get("op") != "roster":
            return web.json_response({"error": "unknown read"}, status=404)
        gid = (body.get("params") or {}).get("conversation_id")
        members = next((g.get("members") or [] for g in groups()
                        if g.get("id") == gid or g.get("groupId") == gid), None)
        return web.json_response({"available": members is not None,
                                  "members": members or [], "observed_ms": 0})

    for path in ("/v1/self", "/v1/health"):
        application.router.add_get(path, read)
    application.router.add_post("/v1/reads", reads)
    return application
