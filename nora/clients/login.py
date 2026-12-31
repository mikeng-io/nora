"""Stdlib-only `nora login {server}` / `nora logout {server}`: this device's client sign-in.

Login registers the device at the issuer the server names and waits for the person's
approval in the browser; the sign-in is kept where only this user can read it. Logout
removes the registration at the issuer, which ends the sign-in, and forgets it.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import stat
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TextIO

from .exits import EXIT_NOT_SIGNED_IN, EXIT_OK, EXIT_UNAVAILABLE, EXIT_WRONG_USE
from .transport import DEFAULT_TIMEOUT_SECONDS, exchange, validated_origin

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
    """One exchange with the server or its issuer, as `(status, body, why)`."""
    reply = exchange(method, url, form=form, json_body=json_body, token=token,
                     timeout_seconds=timeout_seconds)
    return reply.status, reply.body, reply.why


def sign_in_dir() -> Path:
    """Where sign-ins are kept: `$NORA_SIGN_IN_DIR`, else the user's config directory."""
    if os.environ.get(SIGN_IN_DIR_ENV):
        return Path(os.environ[SIGN_IN_DIR_ENV])
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "nora" / "sign-ins"


def _origin(server: str) -> str | None:
    found = validated_origin(server)
    return None if found is None else f"{found[0]}://{found[1]}"


def _file_for(origin: str) -> Path:
    return sign_in_dir() / (hashlib.sha256(origin.encode()).hexdigest()[:32] + ".json")


def _folder() -> Path:
    folder = sign_in_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


def _kept(origin: str) -> bool:
    try:
        return _file_for(origin).is_file()
    except OSError:  # a folder this user cannot read holds no sign-in of theirs
        return False


def _save(origin: str, record: dict[str, Any]) -> None:
    fd, temporary = tempfile.mkstemp(dir=_folder(), suffix=".tmp")  # new, 0600, O_EXCL
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    os.replace(temporary, _file_for(origin))


@contextlib.contextmanager
def _locked(origin: str) -> Iterator[None]:
    """Hold this server's sign-in alone: a rotated refresh token used twice ends it."""
    lock = _folder() / (_file_for(origin).stem + ".lock")
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _name_of(origin: str, record: dict[str, Any]) -> str:
    """What a sign-in is kept as: the name given at login, else its server's own host."""
    name = record.get("instance")
    return name if isinstance(name, str) and name else urllib.parse.urlsplit(origin).netloc


def kept_sign_ins() -> dict[str, str]:
    """The server of each sign-in this device keeps, by the name it is kept under."""
    found: dict[str, str] = {}
    try:
        paths = sorted(sign_in_dir().glob("*.json"))
    except OSError:  # a folder this user cannot read holds no sign-in of theirs
        return found
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        server = record.get("server") if isinstance(record, dict) else None
        # Only the file of that very server speaks for it; whether it may be used is asked later.
        if isinstance(server, str) and _origin(server) == server and _file_for(server) == path:
            found.setdefault(_name_of(server, record), server)
    return found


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
    *, server: str, instance: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    stderr: TextIO | None = None, sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Sign this device in to `server`, approved by the person in their browser, and keep the
    sign-in under the name `instance`, or the server's host where none is given."""
    err = sys.stderr if stderr is None else stderr
    origin = _origin(server)
    if origin is None:
        err.write(f"wrong use: invalid server address {server!r}; pass https://host\n")
        return EXIT_WRONG_USE
    if _file_for(origin).exists():
        err.write(f"wrong use: already signed in to {origin}; run 'nora logout {origin}' first\n")
        return EXIT_WRONG_USE
    name = _name_of(origin, {"instance": instance})
    if name in (kept := kept_sign_ins()):
        err.write(f"wrong use: {name!r} is the sign-in at {kept[name]}; give another --instance\n")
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
        "server": origin, "instance": name, "resource": meta["resource"],
        "token_endpoint": meta["token_endpoint"],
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
    err.write(f"signed in to {origin}, kept as {name!r}\n")
    return EXIT_OK


def _token_fields(tokens: dict[str, Any]) -> dict[str, Any]:
    return {"access_token": tokens["access_token"], "refresh_token": tokens.get("refresh_token"),
            "expires_at": time.time() + float(tokens.get("expires_in") or 0)}


def _unregister(record: dict[str, Any], timeout: float) -> int | None:
    """Remove this device's registration; the issuer's status, or `None` without one."""
    uri, token = record.get("registration_client_uri"), record.get("registration_access_token")
    if not isinstance(uri, str) or not isinstance(token, str):
        return None
    return _call("DELETE", uri, token=token, timeout_seconds=timeout)[0]


def _live_token(
    origin: str, record: dict[str, Any], timeout: float,
) -> tuple[str | None, int]:
    """A live access token, renewed and saved when needed, under the caller's lock."""
    kept, expires_at = record.get("access_token"), record.get("expires_at")
    if (isinstance(kept, str) and kept and isinstance(expires_at, int | float)
            and expires_at - _REFRESH_MARGIN_SECONDS > time.time()):
        return kept, 200
    status, body, _ = _call("POST", str(record.get("token_endpoint")), form={
        "grant_type": "refresh_token", "refresh_token": str(record.get("refresh_token") or ""),
        "client_id": str(record.get("client_id") or "")}, timeout_seconds=timeout)
    if status == 200 and isinstance(body, dict) and isinstance(body.get("access_token"), str):
        # An issuer that does not rotate the refresh token leaves it out: the kept one stands.
        _save(origin, {**record, **_token_fields({"refresh_token": record.get("refresh_token"),
                                                  **body})})
        return body["access_token"], 200
    return None, status or 0


def signed_in_token(
    server: str, *, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[str | None, str | None, int]:
    """The access token kept for `server`, refreshed when it has run out. Returns
    `(token, None, 0)`, `(None, None, 0)` when there is no sign-in, or `(None, why, exit)`."""
    origin = _origin(server)
    if origin is None or not _kept(origin):
        return None, None, EXIT_OK  # no sign-in: nothing is locked or created
    with _locked(origin):
        record, why = _load(origin)  # read under the lock: another process may have renewed it
        if why is not None:
            return None, why, EXIT_NOT_SIGNED_IN
        if record is None:
            return None, None, EXIT_OK
        token, status = _live_token(origin, record, timeout_seconds)
    if token is not None:
        return token, None, EXIT_OK
    if status in (400, 401):
        return None, f"the sign-in at {origin} has ended; run 'nora login {origin}'", \
            EXIT_NOT_SIGNED_IN
    return None, f"cannot renew the sign-in at {origin} (status {status})", EXIT_UNAVAILABLE


def run_logout(
    *, server: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    stderr: TextIO | None = None,
) -> int:
    """End this device's sign-in at `server` by removing its registration at the issuer, then
    forget it. When the issuer could not be asked, the sign-in is kept so logout can run again."""
    err = sys.stderr if stderr is None else stderr
    origin = _origin(server)
    if origin is None:
        err.write(f"wrong use: invalid server address {server!r}; pass https://host\n")
        return EXIT_WRONG_USE
    path = _file_for(origin)
    if not path.exists():
        err.write(f"not signed in to {origin}\n")
        return EXIT_OK
    with _locked(origin):
        record = _record_to_end(path)
        status = _unregister(record, timeout_seconds) if record is not None else 401
        if status in (204, 404, 401):
            path.unlink(missing_ok=True)
    if status in (204, 404):
        err.write(f"signed out of {origin}\n")
        return EXIT_OK
    # A refused or unusable registration can never end it from here: kept, it would only stop
    # the next login.
    err.write(f"unavailable: could not end the sign-in at {origin}; " + (
        "it is forgotten here and may still be live, so end it from your devices in Nora\n"
        if status == 401 else f"it is kept, so run 'nora logout {origin}' again\n"))
    return EXIT_UNAVAILABLE


def _record_to_end(path: Path) -> dict[str, Any] | None:
    """The kept sign-in when it names its registration and no other user could have written it."""
    try:
        info = path.stat()
        if info.st_uid != os.getuid() or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return None  # another user could have written where the token goes: call nothing
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    uri, token = record.get("registration_client_uri"), record.get("registration_access_token")
    named = isinstance(uri, str) and uri.startswith(("http://", "https://")) \
        and isinstance(token, str) and bool(token)
    return record if named else None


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
