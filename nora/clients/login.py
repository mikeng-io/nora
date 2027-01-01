"""Stdlib-only `nora login {server}` / `nora logout {server}`: this device's client sign-in.

Login registers the device at the issuer the server names and waits for the person's
approval in the browser; the sign-in is kept where only this user can read it. Logout
removes the registration at the issuer, which ends the sign-in, and forgets it.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from typing import Any, TextIO

from .exits import EXIT_NOT_SIGNED_IN, EXIT_OK, EXIT_UNAVAILABLE, EXIT_WRONG_USE
from .issuer import (
    RENEWAL_SCOPE,
    discover,
    is_removable,
    may_be_asked,
    origin_of,
    register,
    unregister,
)
from .output import printable
from .sign_ins import SignIns, name_of, token_fields
from .transport import DEFAULT_TIMEOUT_SECONDS, exchange, may_be_called

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
CLIENT_NAME = "nora command line"
#: The command line's own sign-ins, which speak for the person with all they may read.
COMMAND_LINE_SIGN_INS = SignIns(
    client_class="command_line", folder_name="sign-ins", folder_env="NORA_SIGN_IN_DIR",
    command="nora")


def kept_sign_ins() -> dict[str, str]:
    """The server of each sign-in the command line keeps, by the name it is kept under."""
    return COMMAND_LINE_SIGN_INS.by_name()


def signed_in_token(
    server: str, *, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[str | None, str | None, int]:
    """The command line's access token for `server`, as `SignIns.token` gives it."""
    return COMMAND_LINE_SIGN_INS.token(server, timeout_seconds=timeout_seconds)


def run_logout(
    *, server: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    stderr: TextIO | None = None,
) -> int:
    """End the command line's sign-in at `server`, as `SignIns.end` does."""
    return COMMAND_LINE_SIGN_INS.end(server, timeout_seconds=timeout_seconds, stderr=stderr)


def _wait_for_token(
    meta: dict[str, Any], client_id: str, device: dict[str, Any], *, timeout: float,
    sleep: Callable[[float], None], clock: Callable[[], float],
) -> tuple[dict[str, Any] | None, str]:
    interval = float(device.get("interval") or 5)
    deadline = clock() + float(device.get("expires_in") or 600)
    while clock() < deadline:
        sleep(interval)
        reply = exchange("POST", meta["token_endpoint"], timeout_seconds=timeout, form={
            "grant_type": DEVICE_GRANT, "device_code": device["device_code"],
            "client_id": client_id})
        body = reply.body
        error = body.get("error") if isinstance(body, dict) else None
        if (reply.status == 200 and isinstance(body, dict)
                and isinstance(body.get("access_token"), str)):
            return body, ""
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        return None, error or reply.why or f"HTTP {reply.status}"
    return None, "the code expired before it was approved"


def run_login(
    *, server: str, instance: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    stderr: TextIO | None = None, sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Sign this device in to `server`, approved by the person in their browser, and keep the
    sign-in under the name `instance`, or the server's host where none is given."""
    err = sys.stderr if stderr is None else stderr
    origin = origin_of(server)
    if origin is None or not may_be_called(origin):
        err.write("wrong use: invalid server address; pass https://host, or http on this device\n")
        return EXIT_WRONG_USE
    name = name_of(origin, instance)
    if (taken := COMMAND_LINE_SIGN_INS.taken(origin, name)) is not None:
        err.write(f"wrong use: {taken}\n")
        return EXIT_WRONG_USE
    meta, missing = discover(origin, (
        "registration_endpoint", "device_authorization_endpoint", "token_endpoint"),
        timeout_seconds)
    if meta is None:
        err.write(f"unavailable: cannot find how to sign in to {origin} ({missing})\n")
        return EXIT_UNAVAILABLE
    client, why = register(meta, {
        "client_name": CLIENT_NAME, "grant_types": [DEVICE_GRANT, "refresh_token"],
        "scope": RENEWAL_SCOPE}, timeout_seconds)
    if client is None:
        err.write(f"unavailable: {origin} did not register this device ({why})\n")
        return EXIT_UNAVAILABLE
    if not is_removable(origin, client):  # nor is that address asked to end it
        err.write(f"unavailable: {origin} gives no way to end the sign-in again\n")
        return EXIT_UNAVAILABLE
    reply = exchange("POST", meta["device_authorization_endpoint"],
                     timeout_seconds=timeout_seconds, form={
        "client_id": client["client_id"], "scope": RENEWAL_SCOPE, "audience": meta["resource"]})
    device = reply.body
    if reply.status != 200 or not isinstance(device, dict) or not device.get("device_code"):
        unregister(client, timeout_seconds)
        err.write(f"unavailable: {origin} did not start a sign-in ({reply.why or reply.status})\n")
        return EXIT_UNAVAILABLE
    page = device.get("verification_uri")
    if not isinstance(page, str) or not may_be_asked(origin)(page):
        unregister(client, timeout_seconds)
        err.write(f"unavailable: {origin} names no usable page to approve the sign-in on\n")
        return EXIT_UNAVAILABLE
    err.write(f"Open {printable(page)} where you are signed in to Nora,\n"
              f"and type this code: {printable(str(device.get('user_code')))}\n")
    tokens, failed = _wait_for_token(meta, client["client_id"], device,
                                     timeout=timeout_seconds, sleep=sleep, clock=clock)
    if tokens is None:
        unregister(client, timeout_seconds)
        err.write(f"not signed in: {printable(str(failed))}\n")
        return EXIT_NOT_SIGNED_IN
    COMMAND_LINE_SIGN_INS.save(
        origin, {"server": origin, "instance": name, **client, **token_fields(tokens)})
    err.write(f"signed in to {origin}, kept as {name!r}\n")
    return EXIT_OK


def add_sign_in_subcommands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
    *,
    login: Callable[[argparse.Namespace], Any],
    logout: Callable[[argparse.Namespace], Any],
) -> None:
    """Register `nora login {server}` and `nora logout {server}` with the given commands."""
    login_cmd = subparsers.add_parser(
        "login", parents=[parent], help="sign this device in to a Nora, approved in your browser")
    login_cmd.add_argument("server", help="the Nora's address, for example https://nora.example")
    login_cmd.add_argument(
        "--instance", default=None,
        help="the name to keep this sign-in under (default: the server's host)")
    login_cmd.set_defaults(func=login)
    logout_cmd = subparsers.add_parser(
        "logout", parents=[parent], help="end this device's sign-in at a Nora")
    logout_cmd.add_argument("server", help="the Nora's address")
    logout_cmd.set_defaults(func=logout)
