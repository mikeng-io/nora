"""Shared transport for the Ory clients — one `request` that answers in
typed results and never follows a redirect.

The discipline is `authorization.md`'s: a verdict whose status and body
disagree is `unavailable`, and a redirect is refused rather than followed —
a proxy must not be able to launder a denial into a success shape.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import aiohttp
from yarl import URL


class OryTransportError(Exception):
    """A call that never reached a usable answer: connect refused, timeout,
    redirect, malformed body, or a status the caller did not ask about."""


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
    answer the caller declared points: its `Location` and its `Link` (never logged)."""

    status: HttpStatus
    body: Any = None
    detail: str = ""
    location: str | None = field(default=None, repr=False)
    link: str | None = field(default=None, repr=False)


async def request(
    session: aiohttp.ClientSession,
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
        ) as response:
            status = response.status
            raw = await response.read()
            location, link = response.headers.get("Location"), response.headers.get("Link")
    except (TimeoutError, aiohttp.ClientError, ConnectionError, OSError) as exc:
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

    mapped = expected_map.get(status)
    if mapped is None:
        return HttpResult(HttpStatus.UNAVAILABLE, body=body, detail=f"status:{status}")
    return HttpResult(mapped, body=body, detail=f"status:{status}", link=link)
