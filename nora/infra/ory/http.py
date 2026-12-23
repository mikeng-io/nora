"""Shared transport for the Ory clients: one `request` that answers in typed results and never
follows a redirect, because a proxy must not launder a denial into a success shape. A verdict
whose status and body disagree is `unavailable`. Behind a gateway that asks for signed calls,
`SignedSession` stands in for the session and each call is signed as it is sent.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
from urllib.parse import quote, urlencode

import aiohttp
from yarl import URL


class OryTransportError(Exception):
    """A call that never reached a usable answer: connect refused, timeout,
    redirect, malformed body, or a status the caller did not ask about."""


class OrySignInError(Exception):
    """This process has nothing to sign its calls to Ory with; the message names the setting."""


#: Given the method, the address, the headers set here and the body, all as they are sent, the
#: headers to send in their place, signature included.
Sign = Callable[[str, str, Mapping[str, str], bytes], Awaitable[Mapping[str, str]]]


@dataclass(frozen=True)
class SignedSession:
    """A session whose Ory calls are each signed by `sign`, for a gateway that lets in no other."""

    session: aiohttp.ClientSession
    sign: Sign = field(repr=False)


OrySession = aiohttp.ClientSession | SignedSession


class HttpStatus(Enum):
    """A declared denial is a valid answer. Reserve unavailable for responses that cannot
    establish a verdict.
    """

    OK = "ok"
    ABSENT = "absent"
    DENIED = "denied"
    CONFLICT = "conflict"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class HttpResult:
    """One answered call: the mapped status, the parsed JSON body when one
    validated, a machine-readable detail for the failure statuses, and where an
    answer the caller declared points: its `Location` (never logged)."""

    status: HttpStatus
    body: Any = None
    detail: str = ""
    location: str | None = field(default=None, repr=False)
    next_page: str | None = None  # the page token of the answer's `Link: rel="next"`


def _spelled_out(url: str | URL, params: Mapping[str, str] | None) -> URL:
    """The address with its query escaped as a signature has it: a space is `%20`, never `+`."""
    query = urlencode(params or {}, quote_via=quote, safe="")
    return URL(f"{url}?{query}" if query else str(url), encoded=True)


def _signing(sign: Sign, named: Collection[str]) -> aiohttp.ClientMiddlewareType:
    """Sign the request aiohttp has made ready, so that nothing changes after it is signed."""

    async def _signed(
        ready: aiohttp.ClientRequest, send: aiohttp.ClientHandlerType,
    ) -> aiohttp.ClientResponse:
        body = await ready.body.as_bytes() if ready.body else b""
        headers = {name: ready.headers[name] for name in named if name in ready.headers}
        try:
            ready.headers.update(await sign(ready.method, str(ready.url), headers, body))
        except Exception as exc:  # noqa: BLE001 — its own words may hold the sign-in
            raise OryTransportError(type(exc).__name__) from None
        return await send(ready)

    return _signed


async def request(
    session: OrySession,
    method: str,
    url: str | URL,
    *,
    params: dict[str, str] | None = None,
    json_body: Any = None,
    form_body: Mapping[str, str] | None = None,
    api_key: str | None = None,
    headers: Mapping[str, str] | None = None,
    timeout_seconds: float = 5.0,
    expected: frozenset[int] | dict[int, HttpStatus] | None = None,
) -> HttpResult:
    """Accept only declared statuses and required body shapes because malformed JSON cannot
    establish a trustworthy outcome.
    """
    req_headers = {"Accept": "application/json"}
    if api_key:
        req_headers["Authorization"] = f"Bearer {api_key}"
    if json_body is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    if expected is None:
        expected_map: dict[int, HttpStatus] = {}
    elif isinstance(expected, frozenset):
        expected_map = dict.fromkeys(expected, HttpStatus.OK)
    else:
        expected_map = dict(expected)
    signing: dict[str, Any] = {}
    if signed := isinstance(session, SignedSession):
        signing["middlewares"] = (_signing(session.sign, {*req_headers, "Content-Type"}),)
        url, params, session = _spelled_out(url, params), None, session.session
    try:
        async with session.request(
            method,
            url,
            params=params,
            json=json_body,
            data=None if form_body is None else dict(form_body),
            headers=req_headers,
            timeout=aiohttp.ClientTimeout(total=timeout_seconds),
            allow_redirects=False,
            **signing,
        ) as response:
            status = response.status
            link = response.links.get("next")
            following = None if link is None else link.get("url")
            raw = await response.read()
            location = response.headers.get("Location")
    except (TimeoutError, aiohttp.ClientError, OSError, OryTransportError) as exc:
        return HttpResult(
            HttpStatus.UNAVAILABLE, detail=f"transport:{type(exc).__name__}"
        )

    if 300 <= status < 400:
        if status in expected_map:  # read, never followed; its body is a page for a person
            return HttpResult(expected_map[status], detail=f"status:{status}", location=location)
        return HttpResult(HttpStatus.UNAVAILABLE, detail=f"redirect:{status}")

    body: Any = None
    if raw and raw.strip():
        try:
            body = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return HttpResult(HttpStatus.UNAVAILABLE, detail="malformed-body")

    if signed and status in (403, 404) and not (isinstance(body, dict) and "error" in body):
        # The gateway's own refusal, because Ory names an error in each of its own.
        return HttpResult(HttpStatus.UNAVAILABLE, detail=f"gateway:{status}")

    mapped = expected_map.get(status)
    if mapped is None:
        return HttpResult(HttpStatus.UNAVAILABLE, body=body, detail=f"status:{status}")
    return HttpResult(
        mapped, body=body, detail=f"status:{status}",
        next_page=following.query.get("page_token") if isinstance(following, URL) else None)
