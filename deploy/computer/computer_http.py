"""HTTP and CDP websocket routing for `computerd`."""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from aiohttp import WSMsgType, web
from computer_browser import BROWSER_IDLE_SECONDS, MAX_BROWSERS, X11_DIR, Browsers
from computer_common import MAX_TRANSFER_BYTES, MissingError, RefusedError

_INSTANCE_DENY = {"status": "denied", "reason": "the VM instance changed"}


def _read_boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def _answer(result: Any) -> web.Response:
    if isinstance(result, bytes):
        return web.Response(
            body=result,
            content_type="application/octet-stream",
            headers={"X-Computerd-Sha256": hashlib.sha256(result).hexdigest()},
        )
    return web.json_response(result)


def _browser_refusal(body: dict[str, Any], *, status: int = 200) -> web.Response:
    reason = str(body.get("reason") or body.get("status") or "unavailable")
    reason = reason.replace("\r", " ").replace("\n", " ")[:512]
    return web.json_response(
        body,
        status=status,
        headers={"X-Computerd-Reason": quote(reason, safe="")},
    )


def _instance_ok(computer: Any, boot_id: str, request: web.Request) -> bool:
    if computer.bound_scope is None:
        return True
    if not boot_id:
        return False
    return request.headers.get("X-Computerd-Instance") == boot_id


def _check_request_auth(
    computer: Any,
    boot_id: str,
    request: web.Request,
    *,
    refuse: Callable[..., web.Response],
) -> web.Response | None:
    """Shared bearer-token and boot-instance guard for `dispatch` and `browser_cdp`."""
    if not computer.authorised(request):
        return refuse({"status": "unauthorised"}, status=401)
    if not _instance_ok(computer, boot_id, request):
        return refuse(dict(_INSTANCE_DENY), status=409)
    return None


def _validate_scope(computer: Any, scope: Any) -> None:
    if not computer.valid_scope(scope):
        raise RefusedError("scope must be a lowercase hex key")
    if computer.bound_scope is not None and scope != computer.bound_scope:
        raise RefusedError("this computer serves another scope")


def _json_refusal(body: dict[str, Any], *, status: int = 200) -> web.Response:
    return web.json_response(body, status=status)


async def _handle_put(computer: Any, request: web.Request) -> web.Response:
    scope, raw = request.query.get("scope"), request.query.get("path")
    try:
        data = await request.read()
    except web.HTTPRequestEntityTooLarge:
        raise RefusedError("body is too large") from None
    _validate_scope(computer, scope)
    return _answer(await asyncio.to_thread(computer._store, scope, raw, data))


async def _handle_json_op(
    computer: Any,
    browsers: Browsers,
    file_ops: dict[str, Callable[[str, dict[str, Any]], Any]],
    op: str,
    request: web.Request,
) -> web.Response:
    try:
        body = await request.json()
    except ValueError:
        raise RefusedError("body must be JSON") from None
    if not isinstance(body, dict):
        raise RefusedError("body must be a JSON object")
    scope = body.get("scope")
    _validate_scope(computer, scope)
    if op == "run":
        transport = request.transport
        return _answer(
            await computer.run(
                scope,
                body,
                disconnected=(None if transport is None else transport.is_closing),
            )
        )
    if op == "state":
        return _answer(
            {
                **await computer.state(scope, body, exclude_pids=browsers.pids(scope)),
                **browsers.status(scope),
            }
        )
    if op == "browser_stop":
        stopped = await browsers.stop(scope)
        return _answer({"status": "ok" if stopped else "nothing_found"})
    handler = file_ops.get(op)
    if handler is None:
        return web.json_response({"status": "unknown operation"}, status=404)
    return _answer(await asyncio.to_thread(handler, scope, body))


async def _relay_browser_ws(request: web.Request, browser: Any) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(max_msg_size=MAX_TRANSFER_BYTES)
    # Claim before the first await so concurrent connects cannot both pass the check.
    browser.client = ws
    try:
        await ws.prepare(request)
        async for msg in ws:
            if msg.type is not WSMsgType.TEXT:
                await ws.close(code=1003, message=b"CDP messages are text frames")
                break
            try:
                await browser.send(msg.data, client_command=True)
            except OSError:
                break
    finally:
        if browser.client is ws:
            browser.client = None
        browser.last_used = time.monotonic()
        if browser._client_pending:
            await browser.stop()
    return ws


def _make_reap_idle(browsers: Browsers) -> Callable[[web.Application], AsyncIterator[None]]:
    async def reap_idle(_app: web.Application) -> AsyncIterator[None]:
        try:
            await asyncio.to_thread(browsers.ensure_x11_dir)
        except OSError as exc:
            print(f"computerd: browsers unavailable: {exc}", flush=True)

        async def loop() -> None:
            while True:
                await asyncio.sleep(30)
                await browsers.reap()

        task = asyncio.create_task(loop())
        yield
        task.cancel()
        await browsers.stop_all()

    return reap_idle


def create_app(
    *,
    computer_cls: type[Any],
    root: Path,
    token: str,
    isolate_scopes: bool = True,
    tmux_root: Path | None = None,
    tmux_bin: str = "tmux",
    proc_root: Path = Path("/proc"),
    chrome_bin: str = "google-chrome",
    xvfb_bin: str = "Xvfb",
    x11_dir: Path = X11_DIR,
    max_browsers: int = MAX_BROWSERS,
    browser_idle_seconds: float = BROWSER_IDLE_SECONDS,
    bound_scope: str | None = None,
    boot_id: str | None = None,
) -> web.Application:
    """Construct the aiohttp application serving health, identity, ops, and CDP."""
    computer = computer_cls(
        root=root,
        token=token,
        isolate_scopes=isolate_scopes,
        tmux_root=tmux_root,
        tmux_bin=tmux_bin,
        proc_root=proc_root,
        bound_scope=bound_scope,
    )
    browsers = Browsers(
        computer,
        chrome_bin=chrome_bin,
        xvfb_bin=xvfb_bin,
        x11_dir=x11_dir,
        max_browsers=max_browsers,
        idle_seconds=browser_idle_seconds,
        idle_reap=bound_scope is None,
    )
    file_ops: dict[str, Callable[[str, dict[str, Any]], Any]] = {
        "read": computer.read,
        "write": computer.write,
        "edit": computer.edit,
        "files": computer.files,
        "fetch": computer.fetch,
    }
    if boot_id is None:
        boot_id = _read_boot_id()

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"service": "computerd", "status": "ok"})

    async def identity(request: web.Request) -> web.Response:
        if not computer.authorised(request):
            return web.json_response({"status": "unauthorised"}, status=401)
        return web.json_response(
            {"service": "computerd", "scope": computer.bound_scope, "instance": boot_id}
        )

    @web.middleware
    async def _stamp_instance(request: web.Request, handler: Any) -> web.StreamResponse:
        response = await handler(request)
        if boot_id and not response.prepared:
            response.headers["X-Computerd-Instance"] = boot_id
        return response

    async def dispatch(request: web.Request) -> web.Response:
        if denied := _check_request_auth(computer, boot_id, request, refuse=_json_refusal):
            return denied
        op = request.match_info["op"]
        async with computer.room_lease():
            try:
                if op == "put":
                    return await _handle_put(computer, request)
                return await _handle_json_op(computer, browsers, file_ops, op, request)
            except RefusedError as exc:
                return web.json_response({"status": "denied", "reason": str(exc)})
            except MissingError as exc:
                return web.json_response(
                    {"status": "nothing_found", "reason": str(exc), "entries": []}
                )
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                return web.json_response(
                    {"status": "unavailable", "reason": f"{type(exc).__name__}: {exc}"}
                )

    async def browser_cdp(request: web.Request) -> web.StreamResponse:
        if denied := _check_request_auth(computer, boot_id, request, refuse=_browser_refusal):
            return denied
        scope = request.query.get("scope")
        try:
            _validate_scope(computer, scope)
            async with computer.room_lease():
                browser = await browsers.get(scope)
        except RefusedError as exc:
            return _browser_refusal({"status": "denied", "reason": str(exc)})
        except OSError as exc:
            return _browser_refusal(
                {"status": "unavailable", "reason": f"the browser did not start: {exc}"}
            )
        if browser.client is not None and not browser.client.closed:
            return _browser_refusal(
                {"status": "denied", "reason": "this room's browser already has a client"}
            )
        if browser._client_pending:
            return _browser_refusal(
                {"status": "unavailable", "reason": "previous browser commands are still pending"}
            )
        return await _relay_browser_ws(request, browser)

    app = web.Application(middlewares=[_stamp_instance], client_max_size=MAX_TRANSFER_BYTES + 1024)
    app["browsers"] = browsers
    app.cleanup_ctx.append(_make_reap_idle(browsers))
    app.router.add_get("/v1/health", health)
    app.router.add_get("/v1/identity", identity)
    app.router.add_get("/v1/browser", browser_cdp)
    app.router.add_post("/v1/{op}", dispatch)
    return app
