"""Stdlib-only `nora login {server}` and `nora logout {server}`: a client sign-in at one Nora.

`nora login` finds the server's issuer from the resource metadata it publishes, registers
this device as its own client, starts OAuth's device authorization and waits while the
person types the code shown here into the browser where they are signed in. The sign-in is
kept in a file only this user can read; a file anyone else can read is refused, never used.
`nora logout` removes the registration at the issuer, which ends the sign-in, checks that
Nora now refuses it, and forgets it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from .api import (
    CONTRACT_PATH,
    DEFAULT_TIMEOUT_SECONDS,
    EXIT_NOT_SIGNED_IN,
    EXIT_OK,
    EXIT_UNAVAILABLE,
    EXIT_WRONG_USE,
    _NoRedirectHandler,
    _validated_origin,
)

SIGN_IN_DIR_ENV = "NORA_SIGN_IN_DIR"
RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
ISSUER_METADATA_PATH = "/.well-known/oauth-authorization-server"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
CLIENT_NAME = "nora command line"
SCOPE = "offline_access"
_REFRESH_MARGIN_SECONDS = 30

Answer = tuple[int | None, Any, str | None]


def _call(
    method: str, url: str, *, form: dict[str, str] | None = None,
    json_body: Any = None, token: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> Answer:
    """One HTTP exchange: no redirect is followed and no ambient proxy is used."""
    if not url.startswith(("http://", "https://")):
        return None, None, "unsupported scheme"
    headers = {"Accept": "application/json"}
    data: bytes | None = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif json_body is not None:
        data = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310
    try:
        with opener.open(req, timeout=timeout_seconds) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return None, None, str(getattr(exc, "reason", exc))
    if not raw.strip():
        return status, None, None
    try:
        return status, json.loads(raw), None
    except (json.JSONDecodeError, UnicodeDecodeError):
        return status, None, "non-JSON response"


def sign_in_dir() -> Path:
    """Where sign-ins are kept: `$NORA_SIGN_IN_DIR`, else the user's config directory."""
    if os.environ.get(SIGN_IN_DIR_ENV):
        return Path(os.environ[SIGN_IN_DIR_ENV])
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "nora" / "sign-ins"


def _origin(server: str) -> str | None:
    found = _validated_origin(server)
    return None if found is None else f"{found[0]}://{found[1]}"


def _file_for(origin: str) -> Path:
    return sign_in_dir() / (hashlib.sha256(origin.encode()).hexdigest()[:32] + ".json")


def _save(origin: str, record: dict[str, Any]) -> None:
    folder = sign_in_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    target = _file_for(origin)
    temporary = target.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    os.replace(temporary, target)


def _load(origin: str) -> tuple[dict[str, Any] | None, str | None]:
    """The kept sign-in, or why it cannot be used. `(None, None)` when there is none."""
    path = _file_for(origin)
    try:
        info = path.stat()
    except FileNotFoundError:
        return None, None
    if info.st_mode & (stat.S_IRWXG | stat.S_IRWXO) or info.st_uid != os.getuid():
        return None, f"refusing {path}: anyone but you can read it; run 'nora logout {origin}'"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, f"refusing {path}: unreadable; run 'nora logout {origin}'"
    return (record, None) if isinstance(record, dict) else (None, f"refusing {path}: malformed")


def _discover(origin: str, timeout: float) -> tuple[dict[str, Any] | None, str]:
    """The issuer this Nora names, and its metadata, each checked to be what it says."""
    status, body, why = _call("GET", origin + RESOURCE_METADATA_PATH, timeout_seconds=timeout)
    if status != 200 or not isinstance(body, dict):
        return None, why or f"resource metadata answered HTTP {status}"
    servers = body.get("authorization_servers")
    if body.get("resource") not in (origin, origin + "/") or not isinstance(servers, list):
        return None, "resource metadata does not name this server"
    issuer = servers[0] if servers and isinstance(servers[0], str) else ""
    if _origin(issuer) is None:
        return None, "resource metadata names no usable issuer"
    status, meta, why = _call("GET", issuer.rstrip("/") + ISSUER_METADATA_PATH,
                              timeout_seconds=timeout)
    if status != 200 or not isinstance(meta, dict) or meta.get("issuer") != issuer:
        return None, why or "issuer metadata does not name the issuer"
    for key in ("registration_endpoint", "device_authorization_endpoint", "token_endpoint"):
        if not isinstance(meta.get(key), str) or not meta[key].startswith(("http://", "https://")):
            return None, f"issuer offers no {key.replace('_', ' ')}"
    return {**meta, "resource": body["resource"]}, ""


def _wait_for_token(
    meta: dict[str, Any], client_id: str, device: dict[str, Any], *, timeout: float,
    sleep: Callable[[float], None], clock: Callable[[], float],
) -> tuple[dict[str, Any] | None, str]:
    interval = float(device.get("interval") or 5)
    deadline = clock() + float(device.get("expires_in") or 600)
    while clock() < deadline:
        sleep(interval)
        status, body, why = _call("POST", meta["token_endpoint"], timeout_seconds=timeout, form={
            "grant_type": DEVICE_GRANT, "device_code": device["device_code"],
            "client_id": client_id})
        error = body.get("error") if isinstance(body, dict) else None
        if status == 200 and isinstance(body, dict) and isinstance(body.get("access_token"), str):
            return body, ""
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        return None, error or why or f"HTTP {status}"
    return None, "the code expired before it was approved"


def run_login(
    *, server: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    stderr: TextIO | None = None, sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Sign this device in to `server`, approved by the person in their browser."""
    err = sys.stderr if stderr is None else stderr
    origin = _origin(server)
    if origin is None:
        err.write(f"wrong use: invalid server address {server!r}; pass https://host\n")
        return EXIT_WRONG_USE
    meta, missing = _discover(origin, timeout_seconds)
    if meta is None:
        err.write(f"unavailable: cannot find how to sign in to {origin} ({missing})\n")
        return EXIT_UNAVAILABLE
    status, client, why = _call("POST", meta["registration_endpoint"],
                                timeout_seconds=timeout_seconds, json_body={
        "client_name": CLIENT_NAME, "grant_types": [DEVICE_GRANT, "refresh_token"],
        "token_endpoint_auth_method": "none", "scope": SCOPE, "audience": [meta["resource"]]})
    if status != 201 or not isinstance(client, dict) or not client.get("client_id"):
        err.write(f"unavailable: {origin} did not register this device ({why or status})\n")
        return EXIT_UNAVAILABLE
    record: dict[str, Any] = {
        "server": origin, "resource": meta["resource"], "token_endpoint": meta["token_endpoint"],
        "client_id": client["client_id"],
        "registration_client_uri": client.get("registration_client_uri"),
        "registration_access_token": client.get("registration_access_token")}
    status, device, why = _call("POST", meta["device_authorization_endpoint"],
                                timeout_seconds=timeout_seconds, form={
        "client_id": client["client_id"], "scope": SCOPE, "audience": meta["resource"]})
    if status != 200 or not isinstance(device, dict) or not device.get("device_code"):
        _unregister(record, timeout_seconds)
        err.write(f"unavailable: {origin} did not start a sign-in ({why or status})\n")
        return EXIT_UNAVAILABLE
    err.write(f"Open {device.get('verification_uri')} where you are signed in to Nora,\n"
              f"and type this code: {device.get('user_code')}\n")
    tokens, failed = _wait_for_token(meta, client["client_id"], device,
                                     timeout=timeout_seconds, sleep=sleep, clock=clock)
    if tokens is None:
        _unregister(record, timeout_seconds)
        err.write(f"not signed in: {failed}\n")
        return EXIT_NOT_SIGNED_IN
    _save(origin, {**record, **_token_fields(tokens)})
    err.write(f"signed in to {origin}\n")
    return EXIT_OK


def _token_fields(tokens: dict[str, Any]) -> dict[str, Any]:
    return {"access_token": tokens["access_token"], "refresh_token": tokens.get("refresh_token"),
            "expires_at": time.time() + float(tokens.get("expires_in") or 0)}


def _unregister(record: dict[str, Any], timeout: float) -> bool:
    uri, token = record.get("registration_client_uri"), record.get("registration_access_token")
    if not isinstance(uri, str) or not isinstance(token, str):
        return False
    status, _, _ = _call("DELETE", uri, token=token, timeout_seconds=timeout)
    return status in (204, 401, 404)  # gone, or already gone


def signed_in_token(
    server: str, *, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[str | None, str | None, int]:
    """The access token kept for `server`, refreshed when it has run out. Returns
    `(token, None, 0)`, `(None, None, 0)` when there is no sign-in, or `(None, why, exit)`."""
    origin = _origin(server)
    if origin is None:
        return None, None, EXIT_OK
    record, why = _load(origin)
    if why is not None:
        return None, why, EXIT_NOT_SIGNED_IN
    if record is None:
        return None, None, EXIT_OK
    if float(record.get("expires_at") or 0) - _REFRESH_MARGIN_SECONDS > time.time():
        return str(record.get("access_token") or ""), None, EXIT_OK
    status, body, why = _call("POST", str(record.get("token_endpoint")), form={
        "grant_type": "refresh_token", "refresh_token": str(record.get("refresh_token") or ""),
        "client_id": str(record.get("client_id") or "")}, timeout_seconds=timeout_seconds)
    if status == 200 and isinstance(body, dict) and isinstance(body.get("access_token"), str):
        _save(origin, {**record, **_token_fields(body)})
        return body["access_token"], None, EXIT_OK
    if status in (400, 401):
        return None, f"the sign-in at {origin} has ended; run 'nora login {origin}'", \
            EXIT_NOT_SIGNED_IN
    return None, f"cannot renew the sign-in at {origin} ({why or status})", EXIT_UNAVAILABLE


def run_logout(
    *, server: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    stderr: TextIO | None = None,
) -> int:
    """End this device's sign-in at `server`, check Nora refuses it, then forget it. When
    that cannot be done, the file is still removed and the sign-in may still be live."""
    err = sys.stderr if stderr is None else stderr
    origin = _origin(server)
    if origin is None:
        err.write(f"wrong use: invalid server address {server!r}; pass https://host\n")
        return EXIT_WRONG_USE
    path = _file_for(origin)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        err.write(f"not signed in to {origin}\n")
        return EXIT_OK
    except (OSError, json.JSONDecodeError):
        record = {}
    ended = isinstance(record, dict) and _unregister(record, timeout_seconds)
    refused = False
    if ended:
        token = str(record.get("access_token") or "")
        status, _, _ = _call("GET", origin + CONTRACT_PATH, token=token,
                             timeout_seconds=timeout_seconds)
        refused = status == 401
    path.unlink(missing_ok=True)
    if refused:
        err.write(f"signed out of {origin}\n")
        return EXIT_OK
    err.write(f"unavailable: could not end the sign-in at {origin}; it may still be live, "
              "so end it from your devices in Nora\n")
    return EXIT_UNAVAILABLE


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
    login_cmd.set_defaults(func=login)
    logout_cmd = subparsers.add_parser(
        "logout", parents=[parent], help="end this device's sign-in at a Nora")
    logout_cmd.add_argument("server", help="the Nora's address")
    logout_cmd.set_defaults(func=logout)
