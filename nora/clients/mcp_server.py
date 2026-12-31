"""`nora mcp`: an MCP server on standard input and output, the outside models' skin over the client
engine. It offers one person's MCP grant what Nora's contract opens to it, and holds no rule of
its own: the door it calls decides every request."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import threading
import webbrowser
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from typing import Any, BinaryIO, TextIO, TypeGuard

from .contract import MCP_CALLER
from .engine import (
    INVALID_ADDRESS,
    Answer,
    CallError,
    Engine,
    TokenSource,
    new_operation_id,
)
from .exits import EXIT_NOT_SIGNED_IN, EXIT_OK, EXIT_WRONG_USE
from .issuer import origin_of
from .mcp_login import CLIENT_NAME, MCP_SIGN_INS, SavedGrant, no_sign_in, run_mcp_login
from .mcp_tools import Tool, granted_contract, tools_of
from .output import printable
from .strict_json import parse_json
from .transport import may_be_called

TOKEN_ENV = "NORA_MCP_TOKEN"  # noqa: S105 — the name of a variable, not a credential
_OPERATOR_TOKEN_ENV = "NORA_OPERATOR_TOKEN"  # noqa: S105 — as above
#: The versions of the protocol whose tools and results are written here, the newest first.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18")
#: The longest message that is read, larger than any operation a door takes.
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
#: Calls carried out side by side, so that one that waits for its end holds up no other.
_CALLS_AT_ONCE = 4
#: Calls that may wait for one of those to end; a client that sends more is told so.
MAX_WAITING_CALLS = 64
_PARSE_ERROR, _INVALID_REQUEST, _NO_METHOD, _INVALID_PARAMS, _FAILED = (
    -32700, -32600, -32601, -32602, -32603)
_INSTRUCTIONS = (
    "These tools read one person's Nora and act for them. The outcome nothing_found means it was "
    "looked for and is not there; unavailable means that nobody knows. After an outcome of pending "
    "or uncertain, call the same tool again with its operation_id as id: that asks how it ended "
    "and does nothing twice.")
_ASK_AGAIN = "not known to have ended; the same call with this operation_id as id asks again"


def _own_version() -> str:
    """The version of the distribution this module came in: Nora's own, or `nora-cli` alone."""
    try:
        return metadata.version("nora")
    except metadata.PackageNotFoundError:
        return metadata.version("nora-cli")


class _ProtocolError(Exception):
    """A request that is answered with an error of JSON-RPC."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class _Calls:
    """Calls carried out `_CALLS_AT_ONCE` at a time, the others waiting in order. One that waits
    can be dropped; one that was begun is finished, since Nora may have it already."""

    def __init__(self) -> None:
        self._threads = ThreadPoolExecutor(_CALLS_AT_ONCE)
        self._changing = threading.Lock()
        self._begun = 0
        self._waiting: dict[str | int, Callable[[], None]] = {}

    def add(self, identity: str | int, call: Callable[[], None]) -> bool:
        """Begin `call` or let it wait; False when no more may wait, or one does under its id."""
        with self._changing:
            if self._begun == _CALLS_AT_ONCE:
                if len(self._waiting) >= MAX_WAITING_CALLS or identity in self._waiting:
                    return False
                self._waiting[identity] = call
                return True
            self._begun += 1
        self._threads.submit(self._work, call)
        return True

    def drop(self, identity: str | int) -> None:
        """Forget a call that still waits."""
        with self._changing:
            self._waiting.pop(identity, None)

    def finish(self) -> None:
        """Forget every call that waits, and wait for those that were begun."""
        with self._changing:
            self._waiting.clear()
        self._threads.shutdown()

    def _work(self, call: Callable[[], None] | None) -> None:
        while call is not None:
            call()
            with self._changing:
                following = next(iter(self._waiting), None)
                call = None if following is None else self._waiting.pop(following)
                self._begun -= call is None


class McpServer:
    """Answers the messages of one MCP client, by the tools `engine`'s contract opens."""

    def __init__(self, engine: Engine, *, notices: TextIO) -> None:
        self._engine, self._notices = engine, notices
        self._writing = threading.Lock()

    def serve(self, source: BinaryIO, sink: BinaryIO) -> None:
        """Answer each line of `source` on `sink` until it ends, then finish what was begun."""
        calls = _Calls()
        try:
            while line := source.readline(MAX_MESSAGE_BYTES + 1):
                if len(line) > MAX_MESSAGE_BYTES:
                    while line and not line.endswith(b"\n"):
                        line = source.readline(MAX_MESSAGE_BYTES)
                    self._send(sink, _error(None, _INVALID_REQUEST, "the message is too long"))
                elif line.strip():
                    self._take(line, sink, calls)
        finally:
            calls.finish()

    def _take(self, line: bytes, sink: BinaryIO, calls: _Calls) -> None:
        try:
            message = parse_json(line)
        except ValueError:
            self._send(sink, _error(None, _PARSE_ERROR, "not JSON that can be read"))
            return
        said = message if isinstance(message, dict) else {}
        identity, method = said.get("id"), said.get("method")
        if said.get("jsonrpc") != "2.0" or not isinstance(method, str) or (
                "id" in said and not _is_id(identity)):
            if not ("result" in said or "error" in said):  # an answer, though nothing was asked
                self._send(sink, _error(identity if _is_id(identity) else None, _INVALID_REQUEST,
                                        "not a request of JSON-RPC 2.0"))
        elif not _is_id(identity):  # a notification, of which only this one asks for anything
            params = said.get("params")
            dropped = params.get("requestId") if isinstance(params, dict) else None
            if method == "notifications/cancelled" and _is_id(dropped):
                calls.drop(dropped)
        else:
            def answer() -> None:
                self._send(sink, self._answered(identity, method, said.get("params", {})))

            if not method.startswith("tools/"):
                answer()
            elif not calls.add(identity, answer):
                self._send(sink, _error(identity, _FAILED, "too many calls wait; nothing was "
                                                           "done, so call again later"))

    def _send(self, sink: BinaryIO, message: dict[str, Any]) -> None:
        line = json.dumps(message, separators=(",", ":")).encode() + b"\n"
        with self._writing, contextlib.suppress(OSError, ValueError):  # the client is gone
            sink.write(line)
            sink.flush()

    def _answered(self, identity: Any, method: str, params: Any) -> dict[str, Any]:
        methods: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "initialize": self._initialize, "ping": lambda _: {},
            "tools/list": self._list, "tools/call": self._call}
        try:
            if method not in methods:
                raise _ProtocolError(_NO_METHOD, "no such method")
            if not isinstance(params, dict):
                raise _ProtocolError(_INVALID_PARAMS, "params must be an object")
            return {"jsonrpc": "2.0", "id": identity, "result": methods[method](params)}
        except _ProtocolError as exc:
            return _error(identity, exc.code, exc.message)
        except Exception as exc:  # noqa: BLE001 — a request is always answered, and never by a trace
            self._tell(f"{method} failed: {type(exc).__name__}")
            return _error(identity, _FAILED, "the server failed")

    def _tell(self, notice: str) -> None:
        self._notices.write(printable(notice) + "\n")

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        asked = params.get("protocolVersion")
        if not isinstance(asked, str):
            raise _ProtocolError(_INVALID_PARAMS, "protocolVersion must be text")
        return {"protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "nora", "version": _own_version()},
                "instructions": _INSTRUCTIONS}

    def _tools(self, *, again: bool = False) -> dict[str, Tool]:
        return tools_of(granted_contract(self._engine, again=again))

    def _list(self, _params: dict[str, Any]) -> dict[str, Any]:
        try:
            tools = self._tools(again=True)
        except CallError as exc:
            self._tell(f"{exc.outcome}: {exc.why}")
            raise _ProtocolError(_FAILED, f"{exc.outcome}: {exc.why}") from None
        return {"tools": [tool.described() for tool in tools.values()]}

    def _call(self, params: dict[str, Any]) -> dict[str, Any]:
        name, arguments = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or not isinstance(arguments, dict):
            raise _ProtocolError(_INVALID_PARAMS, "a call has a name, and arguments in an object")
        try:
            tool = self._tools().get(name)
        except CallError as exc:
            return _failed(exc.outcome, exc.why)
        if tool is None:
            raise _ProtocolError(_INVALID_PARAMS, "no such tool; tools/list names those there are")
        return self._carried_out(tool, arguments)

    def _carried_out(self, tool: Tool, given: Mapping[str, Any]) -> dict[str, Any]:
        """One call as an MCP result: an error unless the outcome says that all of it was done."""
        # Null is how a model leaves an argument out; in an operation it may be a value.
        arguments = {name: value for name, value in given.items()
                     if value is not None or (tool.changes and name != "id")}
        operation = {}
        if tool.changes:
            arguments.setdefault("id", new_operation_id())
            operation = {"operation_id": arguments["id"]}
        try:
            tool.check(arguments)
            if tool.changes and not isinstance(arguments["id"], str):
                raise CallError("wrong_use", "id must be text")
            answer = tool.call(self._engine, arguments)
        except CallError as exc:
            # What is not there comes as an answer of Nora's; this is a route closed to the grant.
            outcome = "denied" if exc.outcome == "nothing_found" else exc.outcome
            return _failed(outcome, exc.why, **operation)
        except Exception as exc:  # noqa: BLE001 — told as unknown, and never by a trace
            self._tell(f"{tool.name} failed: {type(exc).__name__}")
            return _failed("uncertain" if tool.changes else "unavailable",
                           "the server failed", **operation)
        if answer.body is not None and answer.outcome in (
                ("complete",) if tool.changes else ("ok", "nothing_found")):
            return _result(answer.body)
        return _unfinished(answer, operation)


def _is_id(value: Any) -> TypeGuard[str | int]:
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def _unfinished(answer: Answer, operation: dict[str, Any]) -> dict[str, Any]:
    why = [answer.why] if answer.why else []
    if operation and answer.outcome in ("pending", "uncertain"):
        why.append(_ASK_AGAIN)
    return _failed(answer.outcome, "; ".join(why) or "Nora's answer says why", **operation,
                   **({} if answer.body is None else {"answer": answer.body}))


def _failed(outcome: str, why: str, **more: Any) -> dict[str, Any]:
    return {**_result({"outcome": outcome, "why": why, **more}), "isError": True}


def _result(said: dict[str, Any]) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(said, ensure_ascii=False)}],
            "structuredContent": said, "isError": False}


def _error(identity: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": identity, "error": {"code": code, "message": message}}


def run_mcp(
    *, url: str | None = None, instance: str | None = None, token_env: str | None = None,
    environ: Mapping[str, str] | None = None, stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None, stderr: TextIO | None = None,
) -> int:
    """Serve MCP on standard input and output until the client closes it, for the server `url` or
    the one whose MCP sign-in is kept as `instance`. The grant is the token in the variable
    `token_env` names, else, where none is named, `NORA_MCP_TOKEN`'s or the kept sign-in's."""
    err = sys.stderr if stderr is None else stderr
    variables = os.environ if environ is None else environ
    if instance is not None:
        url = MCP_SIGN_INS.by_name().get(instance)
        if url is None:
            err.write(f"wrong use: no MCP sign-in is kept as {instance!r}\n")
            return EXIT_WRONG_USE
    if url is None:
        err.write("wrong use: pass --url or --instance\n")
        return EXIT_WRONG_USE
    if not may_be_called(url):
        err.write(f"wrong use: {INVALID_ADDRESS}; it must be https, or http on this device\n")
        return EXIT_WRONG_USE
    operator = variables.get(_OPERATOR_TOKEN_ENV, "").strip()
    token: str | TokenSource = variables.get(token_env or TOKEN_ENV, "").strip()
    if token_env == _OPERATOR_TOKEN_ENV or (token and token == operator):
        err.write("wrong use: the operator credential is never given to an outside model; "
                  "connect with a person's MCP grant\n")
        return EXIT_WRONG_USE
    held = "the grant this process was given"
    if not token and token_env is not None:
        # The name is not repeated: a credential may have been given in its place.
        err.write("not signed in: the variable that --token-env names is unset or empty; put the "
                  "MCP grant's token in it, or leave --token-env out to use the kept sign-in\n")
        return EXIT_NOT_SIGNED_IN
    if not token:
        record, why = MCP_SIGN_INS.load(origin_of(url) or url)
        if record is None:
            err.write(f"not signed in: {why or no_sign_in(url)}, or put a grant's token in "
                      f"{TOKEN_ENV}\n")
            return EXIT_NOT_SIGNED_IN
        token, held = SavedGrant(url, never=operator), "this device's MCP sign-in"
    source = sys.stdin.buffer if stdin is None else stdin
    sink = sys.stdout.buffer if stdout is None else stdout
    engine = Engine(base_url=url, token=token, caller=MCP_CALLER)
    err.write(f"serving MCP for {url} with {held}\n")
    with contextlib.redirect_stdout(err):  # whatever is printed must not reach the protocol
        McpServer(engine, notices=err).serve(source, sink)
    return EXIT_OK


def mcp_command(args: argparse.Namespace) -> int:
    """`nora mcp`, `nora mcp login` and `nora mcp logout`, from their parsed arguments."""
    if args.mcp_command and (args.url or args.instance or args.token_env):
        sys.stderr.write(f"wrong use: options go after 'nora mcp {args.mcp_command}', which takes "
                         "neither --url nor --token-env\n")
        return EXIT_WRONG_USE
    if args.mcp_command == "login":
        return run_mcp_login(
            server=args.server, instance=args.keep_as, name=args.name, kinds=args.kinds,
            open_browser=webbrowser.open if args.browser else None)
    if args.mcp_command == "logout":
        return MCP_SIGN_INS.end(args.server)
    return run_mcp(url=args.url, instance=args.instance, token_env=args.token_env)


def add_mcp_subcommand(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser, *, mcp: Callable[[argparse.Namespace], Any],
) -> None:
    """Register `nora mcp --url https://<server>`, `nora mcp login` and `nora mcp logout`."""
    command = subparsers.add_parser(
        "mcp", parents=[parent], allow_abbrev=False,  # `--token` is no short word for another
        help="serve what a person's MCP grant opens in a Nora as MCP tools, on standard input "
             "and output")
    where = command.add_mutually_exclusive_group()
    where.add_argument("--url", default=None,
                       help="the Nora's public address, for example https://nora.example")
    where.add_argument("--instance", default=None,
                       help="the MCP sign-in to use, by the name `nora mcp login` kept it under")
    command.add_argument(
        "--token-env", default=None, metavar="NAME",
        help=f"the environment variable that holds the grant's token (default {TOKEN_ENV}, and "
             "without it the kept MCP sign-in); the token itself is never taken as an argument")
    command.set_defaults(func=mcp)
    steps = command.add_subparsers(dest="mcp_command", metavar="{login,logout}")
    login = steps.add_parser(
        "login", parents=[parent], allow_abbrev=False,
        help="let outside models call a Nora for you, approved in this device's browser")
    login.add_argument("server", help="the Nora's address, for example https://nora.example")
    # A name of its own, or this default would overwrite an --instance given before `login`.
    login.add_argument("--instance", default=None, dest="keep_as", metavar="INSTANCE",
                       help="the name to keep this sign-in under (default: the server's host)")
    login.add_argument("--name", default=CLIENT_NAME,
                       help="the client's name as you will see it in Nora (default %(default)s)")
    login.add_argument(
        "--kind", action="append", default=[], dest="kinds", metavar="CONTRACT.KIND",
        help="an operation kind to ask for, such as files.archive; may be repeated (default: "
             "none, so that the grant reads alone)")
    login.add_argument("--no-browser", action="store_false", dest="browser",
                       help="only write the address to open, and open no browser")
    logout = steps.add_parser(
        "logout", parents=[parent], allow_abbrev=False,
        help="end this device's MCP sign-in at a Nora")
    logout.add_argument("server", help="the Nora's address")
