"""Stdlib-only `nora mcp login {server}` / `nora mcp logout {server}`: a person's MCP grant for this
device, by OAuth's authorization code with PKCE, and its token for `nora mcp` and `nora get --mcp`,
renewed as needed.

It is kept apart from the command line's sign-ins, which may read more than leaves Nora."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import queue
import re
import secrets
import socketserver
import sys
import threading
import urllib.parse
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from http.server import BaseHTTPRequestHandler
from typing import Any, NamedTuple, TextIO

from .contract import MCP_CALLER, Contract
from .engine import INVALID_ADDRESS, CallError, Engine, TokenSource
from .exits import EXIT_OK, EXIT_UNAVAILABLE, read_exit
from .issuer import RENEWAL_SCOPE, discover, is_removable, origin_of, register, unregister
from .mcp_tools import granted_contract
from .output import printable
from .sign_ins import SignIns, name_of, token_fields
from .transport import DEFAULT_TIMEOUT_SECONDS, exchange, may_be_called

TOKEN_ENV = "NORA_MCP_TOKEN"  # noqa: S105 — the name of a variable, not a credential
_OPERATOR_TOKEN_ENV = "NORA_OPERATOR_TOKEN"  # noqa: S105 — as above
CLIENT_NAME = "nora mcp"
#: How long the browser may take to come back with the person's answer.
APPROVAL_SECONDS = 600.0
MCP_SIGN_INS = SignIns(
    client_class="mcp", folder_name="mcp-sign-ins", folder_env="NORA_MCP_SIGN_IN_DIR",
    command="nora mcp")
_CALLBACK_PATH = "/callback"
_KIND = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")


class SavedGrant:
    """The token of this device's MCP sign-in at one server, as the engine asks for it: renewed when
    it has run out or was refused, and given only once Nora has shown that it is an MCP grant."""

    def __init__(self, server: str, *, never: str = "") -> None:
        """`never` is a credential that is not to be sent, whatever the file holds."""
        self._server, self._never = server, never
        self._proved: str | None = None

    def __call__(self, refused: str | None = None) -> str:
        """The token to call with, another than the one `refused`. Raises CallError without one."""
        token = self._kept(refused)
        if token == self._proved:
            return token
        try:
            prove(self._server, token)
        except CallError as exc:
            if exc.outcome == "not_signed_in" and refused is None:
                return self(token)  # ended before it ran out: renewed once
            if exc.outcome not in ("not_signed_in", "denied"):
                raise
            raise CallError(exc.outcome, f"{exc.why}; run 'nora mcp logout {self._server}', then "
                                         f"'nora mcp login {self._server}'") from None
        self._proved = token
        return token

    def _kept(self, refused: str | None) -> str:
        try:
            token, why, code = MCP_SIGN_INS.token(self._server, refused=refused)
        except (OSError, ValueError) as exc:  # nothing was sent to Nora yet
            raise CallError("unavailable", "the MCP sign-in could not be read or renewed "
                                           f"({type(exc).__name__})") from None
        if token is None:
            raise CallError("unavailable" if code == EXIT_UNAVAILABLE else "not_signed_in",
                            why or no_sign_in(self._server))
        if token == self._never:
            raise CallError("denied", "the MCP sign-in holds the operator credential")
        return token


def no_sign_in(server: str) -> str:
    """What to tell somebody who has no MCP sign-in at `server`."""
    return f"no MCP sign-in at {server}; run 'nora mcp login {server}'"


class Grant(NamedTuple):
    """An MCP grant to call one server with, and where it is from. Whether the token is one is
    shown by `granted_contract` alone."""

    url: str
    token: str | TokenSource
    held: str


def chosen_grant(
    *, url: str | None, instance: str | None, token_env: str | None,
    environ: Mapping[str, str] | None = None,
) -> Grant:
    """The grant for the server `url` or the one whose MCP sign-in is kept as `instance`: the token
    in the variable `token_env` names, else, where none is named, `NORA_MCP_TOKEN`'s or the kept
    sign-in's. Raises CallError without one: no other credential ever stands in for it."""
    variables = os.environ if environ is None else environ
    if instance is not None:
        url = MCP_SIGN_INS.by_name().get(instance)
        if url is None:
            raise CallError("wrong_use", f"no MCP sign-in is kept as {instance!r}")
    if url is None:
        raise CallError("wrong_use", "pass --url or --instance")
    if not may_be_called(url):
        raise CallError("wrong_use", f"{INVALID_ADDRESS}; it must be https, or http on this device")
    operator = variables.get(_OPERATOR_TOKEN_ENV, "").strip()
    token = variables.get(token_env or TOKEN_ENV, "").strip()
    if token_env == _OPERATOR_TOKEN_ENV or (token and token == operator):
        raise CallError("wrong_use", "the operator credential is never given to an outside model; "
                                     "connect with a person's MCP grant")
    if token:
        return Grant(url, token, "the grant this process was given")
    if token_env is not None:
        # The name is not repeated: a credential may have been given in its place.
        raise CallError("not_signed_in", "the variable that --token-env names is unset or empty; "
                                         "put the MCP grant's token in it, or leave --token-env "
                                         "out to use the kept sign-in")
    record, why = MCP_SIGN_INS.load(origin_of(url) or url)
    if record is None:
        raise CallError("not_signed_in", f"{why or no_sign_in(url)}, or put a grant's token in "
                                         f"{TOKEN_ENV}")
    return Grant(url, SavedGrant(url, never=operator), "this device's MCP sign-in")


def prove(server: str, token: str) -> Contract:
    """What Nora opens to `token`. Raises CallError unless it is an MCP grant she knows."""
    return granted_contract(Engine(base_url=server, token=token, caller=MCP_CALLER))


class _WayBack(socketserver.ThreadingTCPServer):
    """The address on this device where the browser brings the person's answer. Only a request with
    this login's own `state` is an answer; any other is refused and the wait goes on."""

    daemon_threads = True
    block_on_close = False  # a browser holds connections open on which it asks nothing

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Callback)
        self.state = secrets.token_urlsafe(32)
        self.url = f"http://127.0.0.1:{self.server_address[1]}{_CALLBACK_PATH}"
        self.answers: queue.SimpleQueue[dict[str, list[str]]] = queue.SimpleQueue()

    def __enter__(self) -> _WayBack:
        threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self.shutdown()
        self.server_close()

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Say nothing of a connection that broke: its trace could show the code."""

    def answer(self, wait_seconds: float) -> dict[str, list[str]]:
        """The first answer to this login, by the names of what it says."""
        try:
            return self.answers.get(timeout=wait_seconds)
        except queue.Empty:
            raise CallError("not_signed_in", "no answer came back from the browser in time; the "
                                             "address must be opened on this device") from None


class _Callback(BaseHTTPRequestHandler):
    timeout = 10
    server: _WayBack

    def do_GET(self) -> None:
        """Take the answer of this login, and refuse every other request."""
        path, _, query = self.path.partition("?")
        try:
            said = urllib.parse.parse_qs(query, keep_blank_values=True, max_num_fields=20)
        except ValueError:
            said = {}
        states = said.get("state", [])
        mine = path == _CALLBACK_PATH and len(states) == 1 and secrets.compare_digest(
            states[0].encode(), self.server.state.encode())
        text = ("Your answer is with the nora command. You can close this page and go back to it."
                if mine else "No sign-in waits for this.").encode()
        try:
            self.send_response(200 if mine else 400)
            for name, value in (("Content-Type", "text/plain; charset=utf-8"),
                                ("Content-Length", str(len(text))), ("Cache-Control", "no-store"),
                                ("Referrer-Policy", "no-referrer"), ("Connection", "close")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(text)
        finally:  # it is an answer even when the browser did not stay to read the page
            if mine:
                self.server.answers.put(said)

    def log_message(self, format: str, *args: Any) -> None:
        """Write no line for a request, since its address holds the code."""


def run_mcp_login(
    *, server: str, instance: str | None = None, name: str = CLIENT_NAME,
    kinds: Sequence[str] = (), open_browser: Callable[[str], Any] | None = webbrowser.open,
    wait_seconds: float = APPROVAL_SECONDS, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    stderr: TextIO | None = None,
) -> int:
    """Ask the person, in their browser on this device, to let outside models call `server` for
    them, for reads and the operation `kinds` named, and keep the grant for `nora mcp`. `name` is
    what the person is shown, and `instance` what the sign-in is kept as."""
    err = sys.stderr if stderr is None else stderr
    try:
        _sign_in(server, instance, name, kinds, open_browser, wait_seconds, timeout_seconds, err)
    except CallError as exc:
        err.write(f"{exc.outcome.replace('_', ' ')}: {printable(exc.why)}\n")
        return read_exit(exc.outcome)
    return EXIT_OK


def _sign_in(
    server: str, instance: str | None, client_name: str, kinds: Sequence[str],
    open_browser: Callable[[str], Any] | None, wait: float, timeout: float, err: TextIO,
) -> None:
    origin = origin_of(server)
    if origin is None or not may_be_called(origin):
        raise CallError("wrong_use", f"{INVALID_ADDRESS}; it must be https, or http on this device")
    if not client_name.strip():
        raise CallError("wrong_use", "--name must not be blank")
    if wrong := [kind for kind in kinds if not _KIND.fullmatch(kind)]:
        raise CallError("wrong_use", f"{wrong[0]!r} is no operation kind; pass contract.kind, for "
                                     "example files.archive")
    kept_as = name_of(origin, instance)
    if (taken := MCP_SIGN_INS.taken(origin, kept_as)) is not None:
        raise CallError("wrong_use", taken)
    meta = _issuer_of(origin, timeout)
    with _WayBack() as back:
        asked = {"scope": " ".join(dict.fromkeys([RENEWAL_SCOPE, *kinds]))}
        client, why = register(meta, {
            **asked, "client_name": client_name, "redirect_uris": [back.url],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"]}, timeout)
        if client is None:
            raise CallError("unavailable", f"{origin} did not register this client ({why})")
        removable = is_removable(origin, client)
        kept = False
        try:
            if not removable:
                raise CallError("unavailable", "the issuer gives no way to end the sign-in again")
            tokens = _approved(meta, client["client_id"], back, asked, open_browser, wait,
                               timeout, err)
            opened = prove(origin, tokens["access_token"]).operations
            MCP_SIGN_INS.save(origin, {"server": origin, "instance": kept_as, **client,
                                       **token_fields(tokens)})
            kept = True
        except (OSError, ValueError) as exc:
            raise CallError("unavailable", "the sign-in could not be kept "
                                           f"({type(exc).__name__})") from None
        finally:
            # An address that may not be asked is not asked to end it either.
            if not kept and not (removable and unregister(client, timeout) in (204, 404)):
                err.write("the unfinished sign-in could not be ended at the issuer; if you "
                          "approved it, end it from your devices in Nora\n")
    err.write(f"signed in to {origin} for outside models, kept as {kept_as!r}; "
              f"it may read, and do: {', '.join(sorted(opened)) or 'nothing'}\n")
    if missing := sorted(set(kinds) - set(opened)):
        err.write(f"not granted: {', '.join(missing)}\n")


def _issuer_of(origin: str, timeout: float) -> dict[str, Any]:
    meta, why = discover(origin, (
        "registration_endpoint", "authorization_endpoint", "token_endpoint"),
        timeout)
    if meta is None:
        raise CallError("unavailable", f"cannot find how to sign in to {origin} ({why})")
    methods = meta.get("code_challenge_methods_supported")
    if not isinstance(methods, list) or "S256" not in methods:
        raise CallError("unavailable", "the issuer does not say that it checks a proof key (S256)")
    return meta


def _approved(
    meta: dict[str, Any], client_id: str, back: _WayBack, asked: dict[str, str],
    open_browser: Callable[[str], Any] | None, wait: float, timeout: float, err: TextIO,
) -> dict[str, Any]:
    """The tokens of the grant, once the person approved it in the browser."""
    verifier = secrets.token_urlsafe(64)
    url = _with_query(meta["authorization_endpoint"], {
        "response_type": "code", "client_id": client_id, "redirect_uri": back.url, **asked,
        "state": back.state, "code_challenge": challenge_of(verifier),
        "code_challenge_method": "S256", "resource": meta["resource"],
        "audience": meta["resource"]})
    err.write("Open this address on this device, in the browser where you are signed in to Nora:\n"
              f"{url}\n")
    err.flush()
    if open_browser is not None:
        with contextlib.suppress(webbrowser.Error, OSError):  # the address is written above
            open_browser(url)
    said = back.answer(wait)
    if "error" in said:
        if said["error"] == ["access_denied"]:
            raise CallError("denied", "the sign-in was refused in the browser")
        raise CallError("unavailable", f"the issuer ended the sign-in ({said['error'][0][:80]})")
    if len(said.get("code", [])) != 1:
        raise CallError("unavailable", "the issuer answered without a code")
    reply = exchange("POST", meta["token_endpoint"], timeout_seconds=timeout, form={
        "grant_type": "authorization_code", "code": said["code"][0], "redirect_uri": back.url,
        "client_id": client_id, "code_verifier": verifier, "resource": meta["resource"]})
    tokens = reply.body if isinstance(reply.body, dict) else {}
    if reply.status != 200 or not all(isinstance(tokens.get(name), str) and tokens[name]
                                      for name in ("access_token", "refresh_token")):
        why = reply.why or (f"HTTP {reply.status}" if reply.status != 200 else "tokens are missing")
        raise CallError("unavailable", f"the issuer gave no token that can be renewed ({why})")
    return tokens


def challenge_of(verifier: str) -> str:
    """The S256 code challenge of a PKCE verifier."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _with_query(url: str, fields: dict[str, str]) -> str:
    return url + ("&" if "?" in url else "?") + urllib.parse.urlencode(fields)
