"""Screen outbound location requests and trace attributes. Optional content checks leave credential
and doctrine safeguards in force."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Protocol

from .egress import scan_identifiers as scan_identifiers
from .egress import scan_outside
from .room import name_key

log = logging.getLogger(__name__)

# Require decimal points on both coordinates to avoid treating ordinary numeric pairs as positions.
_COORD_RE = re.compile(r"-?\d{1,3}\.\d+(?:\s*,\s*|\s+)-?\d{1,3}\.\d+")


def looks_like_coordinate(text: str) -> bool:
    """Detect coordinate pairs even outside valid ranges because forwarding them in a route argument
    could still disclose a location."""
    return _COORD_RE.search(text) is not None


#: What lands on a span in place of text the egress floor refuses. It NAMES the
#: pattern that fired, because «the trace shows nothing» and «the trace refused
#: to show it» are different readings and only one of them is a bug.
TRACE_WITHHELD = "(withheld from the trace: {reason})"


def trace_safe(text: str, *, content_checks: bool = True) -> tuple[str, str]:
    """Treat tracing as external disclosure. Return only safe attributes and a reason for
    omissions. Fails closed on the whole text: one coordinate withholds the entire prompt."""
    offence = scan_identifiers(text, content_checks=content_checks)
    if offence is not None:
        return TRACE_WITHHELD.format(reason=offence), offence
    if (content_checks and looks_like_coordinate(text)):
        return TRACE_WITHHELD.format(reason="coordinate"), "coordinate"
    return text, ""


def _names_a_person(text: str, names: frozenset[str]) -> bool:
    """Match substrings because a person's name may be embedded in an address."""
    key = name_key(text)
    return any(name in key for name in names)


class _PlaceSource(Protocol):
    async def place_read(self, name: str) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class PlaceScreenResult:
    """Distinguish local refusal from provider failure or a completed search. Resolved data may
    still carry Google's own ok, ambiguous or not_found status for the caller."""

    status: str
    reason: str | None = None
    data: dict[str, Any] | None = None


def _refused_before_the_call(
    query: str, person_names: frozenset[str] | None, *, content_checks: bool = True
) -> str | None:
    """Return the blocked identifier or person category, or None if the query may leave."""
    if scan_outside(query, content_checks=content_checks) is not None or (
        content_checks and looks_like_coordinate(query)
    ):
        return "identifier"
    if person_names is not None and (content_checks and _names_a_person(query, person_names)):
        return "person"
    return None


class PlaceLocator(Protocol):
    async def locate(self, name: str) -> dict[str, Any]: ...


async def screen_and_locate_place(
    query: str,
    *,
    place_locator: PlaceLocator | None,
    person_names: frozenset[str] | None = None,
    content_checks: bool = True,
) -> PlaceScreenResult:
    """Screen the outbound query and returned name and contain provider errors. Only storage callers
    may receive coordinates, which must never appear in a tool result."""
    reason = _refused_before_the_call(query, person_names, content_checks=content_checks)
    if reason is not None:
        return PlaceScreenResult(status="refused", reason=reason)
    if place_locator is None:
        return PlaceScreenResult(status="unavailable")
    try:
        out = await place_locator.locate(query)
    except Exception:
        log.exception("screen_and_locate_place: locate call failed")
        return PlaceScreenResult(status="unavailable")
    out = dict(out)
    if scan_identifiers(str(out.get("name", "")), content_checks=content_checks) is not None:
        out.pop("name", None)
    return PlaceScreenResult(status="resolved", data=out)


async def screen_and_resolve_place(
    query: str,
    *,
    route_source: _PlaceSource | None,
    person_names: frozenset[str] | None = None,
    content_checks: bool = True,
) -> PlaceScreenResult:
    """Screen both the outgoing query and the provider's response before returning a place."""
    reason = _refused_before_the_call(query, person_names, content_checks=content_checks)
    if reason is not None:
        return PlaceScreenResult(status="refused", reason=reason)
    if route_source is None:
        return PlaceScreenResult(status="unavailable")
    try:
        out = await route_source.place_read(query)
    except Exception:
        log.exception("screen_and_resolve_place: place_read call failed")
        return PlaceScreenResult(status="unavailable")
    out = dict(out)
    if scan_identifiers(str(out.get("name", "")), content_checks=content_checks) is not None:
        out.pop("name", None)
    addr = str(out.get("address", ""))
    if scan_identifiers(addr, content_checks=content_checks) is not None or (
        content_checks and looks_like_coordinate(addr)
    ):
        out.pop("address", None)
    return PlaceScreenResult(status="resolved", data=out)
