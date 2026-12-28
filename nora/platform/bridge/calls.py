"""One bridge's part of Nora's API, as Nora calls it: the `platform` contract and the bridge's
own health, over HTTP."""

from __future__ import annotations

import base64
import contextlib
import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

import aiohttp
from opentelemetry.trace.propagation.tracecontext import (
    TraceContextTextMapPropagator,
)

from nora.domain.actions import NeverSentError
from nora.platform.bridge.contract import MAX_MEMBERS_PAGE, milliseconds

_SUBMIT_SECONDS, _READ_SECONDS, _FILE_SECONDS = 30, 10, 60
#: How long a connection may take to open. Apart from the rest, so that its end says nothing went.
_CONNECT_SECONDS = 5
#: More pages than any room has: a cursor that never ends is no list.
_MAX_PAGES = 200


class BridgeUnavailableError(RuntimeError):
    """Transport failure reaching the bridge — distinct from a platform
    rejection, and never reinterpreted as a delivered or refused send."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        #: The HTTP status the bridge answered, when it answered at all: a 503 to who she is, before
        #: the login, is what `bridge_not_ready` reads.
        self.status = status


class BridgeAwayError(BridgeUnavailableError, NeverSentError):
    """Nothing was begun, as without a connection nothing goes out, so it can be asked again."""


class BridgeNotSetUpError(BridgeUnavailableError):
    """The bridge is there and waits for its credential or account: no fault, and waiting for its
    start cures nothing."""


class BridgeAccountGoneError(BridgeUnavailableError):
    """The bridge waits for a credential on a platform that was up before: a fault, and `reason`
    says whether the record proves it."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class BridgeEndpoint:
    """Where a bridge answers, and the credential it knows Nora by."""

    base_url: str
    token: str


@dataclass(frozen=True)
class Listed:
    """A whole list as the bridge told it, or that it has no such room or server."""

    items: tuple[dict[str, Any], ...]
    found: bool = True
    observed_ms: int | None = None


@dataclass(frozen=True)
class ServerListing:
    """A server's rooms by the last part of their id, its open threads' rooms, and the headings."""

    channels: dict[str, str]
    threads: dict[str, str]
    categories: dict[str, str]


def server_listing(rooms: tuple[dict[str, Any], ...]) -> ServerListing:
    """What `rooms` `within` a server says. A room without a name is left out, as nothing could
    say it by one."""
    named = {str(room["id"]).rpartition("/")[2]: room for room in rooms if room.get("name")}
    return ServerListing(
        {key: str(room["name"]) for key, room in named.items()},
        {str(thread): key for key, room in named.items() for thread in room.get("threads") or ()},
        {key: str(room["category"]) for key, room in named.items() if room.get("category")})


def moment_ms(value: object) -> int | None:
    """A time of the wire in milliseconds, None when it is none."""
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    return milliseconds(at) if at.tzinfo is not None else None


def held_twice(credentials: Iterable[tuple[str, str]]) -> list[str]:
    """The settings, by name, whose credential another of them has too: what one bridge was shown
    would open the other. One name that two of them give is such a case as well."""
    given = [(name, value) for name, value in credentials if value]
    values = [value for _, value in given]
    return sorted({name for name, value in given if values.count(value) > 1})


class BridgeCalls:
    """The calls to one bridge over one session, which opens with the first and ends at `close`."""

    def __init__(self, endpoint: BridgeEndpoint) -> None:
        self._endpoint = endpoint
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> BridgeCalls:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _call(
        self, method: str, path: str, *, seconds: float = _READ_SECONDS, **sent: Any,
    ) -> tuple[int, Any, bytes]:
        """Status, JSON when it is that, and the bytes; raises when nothing whole came back."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers={
                "Authorization": f"Bearer {self._endpoint.token}"})
        # The trace goes in a header alone, so it changes nothing of what is asked.
        headers = dict(sent.pop("headers", {}))
        with contextlib.suppress(Exception):  # tracing is never load-bearing
            TraceContextTextMapPropagator().inject(headers)
        try:
            async with self._session.request(
                    method, self._endpoint.base_url.rstrip("/") + path, headers=headers,
                    allow_redirects=False, timeout=aiohttp.ClientTimeout(
                        total=seconds, connect=_CONNECT_SECONDS),
                    **sent) as answer:
                raw = await answer.read()
                told = None
                if answer.content_type == "application/json":
                    with contextlib.suppress(ValueError):
                        told = await answer.json()
                return answer.status, told if isinstance(told, dict) else {}, raw
        except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError) as exc:
            raise BridgeAwayError(f"{method}: {type(exc).__name__}") from exc
        except (TimeoutError, aiohttp.ClientError) as exc:
            raise BridgeUnavailableError(f"{method}: {type(exc).__name__}") from exc

    async def _collection(
        self, method: str, path: str, **sent: Any,
    ) -> tuple[Listed, str | None]:
        """One page of a collection, and where the next begins."""
        status, told, _raw = await self._call(method, path, **sent)
        if status != 200:
            raise BridgeUnavailableError(f"{path.split('?')[0]} -> {status}", status=status)
        if told.get("outcome") == "nothing_found":
            return Listed((), found=False), None
        page = told.get("payload")
        items = page.get("items") if isinstance(page, dict) else None
        if (told.get("outcome") != "ok" or not isinstance(items, list)
                or page.get("complete") is not True
                or not all(isinstance(item, dict) for item in items)):
            raise BridgeUnavailableError(f"{path} told no whole page")
        cursor = page.get("next_cursor")
        return (Listed(tuple(items), observed_ms=moment_ms(told.get("when"))),
                cursor if isinstance(cursor, str) else None)

    async def own_accounts(self) -> tuple[dict[str, Any], ...]:
        """Nora's accounts there; raises until the bridge knows them."""
        listed, _next = await self._collection("GET", "/v1/platform/own-accounts")
        return listed.items

    async def players(self) -> dict[str, dict[str, Any]]:
        """What the player of each server plays, by the server; raises when it cannot be told."""
        listed, _next = await self._collection("GET", "/v1/voice/lists")
        return {str(item.get("id")): item for item in listed.items}

    async def health(self) -> dict[str, dict[str, Any]]:
        """The parts of the bridge's own health, by name; raises when it does not answer."""
        listed, _next = await self._collection("GET", "/v1/system/health")
        return {str(part.get("id")): part for part in listed.items}

    async def all_of(self, collection: str, **asked: Any) -> Listed | None:
        """The whole answer to one question, None when any of it cannot be had."""
        paged = {"limit": MAX_MEMBERS_PAGE} if collection == "members" else {}
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        first: int | None = None
        try:
            for _ in range(_MAX_PAGES):
                listed, following = await self._collection(
                    "POST", "/v1/platform/queries", seconds=_SUBMIT_SECONDS,
                    json={"collection": collection, **asked, **paged,
                          **({"cursor": cursor} if cursor else {})})
                if not listed.found:
                    return listed
                items.extend(listed.items)
                first = listed.observed_ms if first is None else first
                if following is None:
                    return Listed(tuple(items), observed_ms=first)
                cursor = following
        except BridgeUnavailableError:
            return None
        return None

    async def submit(
        self, operation: Mapping[str, Any], *, contract: str = "platform",
    ) -> tuple[str, dict[str, Any]]:
        """What became of an operation and what its result says. Raises when no outcome came: it
        may have been done all the same."""
        status, told, _raw = await self._call(
            "POST", f"/v1/{contract}/operations", seconds=_SUBMIT_SECONDS, json=dict(operation))
        outcome, item = told.get("outcome"), told.get("payload")
        if not isinstance(outcome, str):
            raise BridgeUnavailableError(f"operation -> {status}", status=status)
        return outcome, item if isinstance(item, dict) else {}

    async def operation(
        self, operation_id: str, *, contract: str = "platform",
    ) -> dict[str, Any] | None:
        """The record of an operation, None when there is none; raises when nobody can say."""
        status, told, _raw = await self._call(
            "GET", f"/v1/{contract}/operations/{quote(operation_id, safe='')}")
        if status != 200:
            raise BridgeUnavailableError(f"operation record -> {status}", status=status)
        item = told.get("payload")
        return item if told.get("outcome") == "ok" and isinstance(item, dict) else None

    async def put_file(self, key: str, data: bytes) -> None:
        """Have the bridge hold a file; raises unless it does."""
        digest = base64.b64encode(hashlib.sha256(data).digest()).decode()
        status, _told, _raw = await self._call(
            "PUT", f"/v1/platform/blobs/{key}", seconds=_FILE_SECONDS, data=data,
            headers={"Content-Digest": f"sha-256=:{digest}:"})
        if status != 200:
            raise BridgeUnavailableError(f"file -> {status}", status=status)

    async def get_file(self, key: str) -> bytes | None:
        """The bytes under a key, None when the bridge holds none; raises when it cannot say."""
        status, _told, raw = await self._call(
            "GET", f"/v1/platform/blobs/{quote(key, safe='')}", seconds=_FILE_SECONDS)
        if status == 404:
            return None
        if status != 200:
            raise BridgeUnavailableError(f"file -> {status}", status=status)
        return raw
