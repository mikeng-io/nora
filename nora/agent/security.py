"""R-28's identifier and coordinate screens for Google Places and Routes.

Runtime composition defaults `[content_checks] enabled` to false. The original
phone/UUID/coordinate, place/person-name and location-audience predicates remain
available in enabled mode. Credentials and LeakGuard are independent of this
switch; admission, unit scope, location opt-in and availability still apply.

`scan_identifiers` is re-exported here rather than redefined: its body
lives in `nora.agent.egress`, paired there with `scan_reply` over a shared
pattern table, and that module's docstring says the split between the two
predicates is deliberate and that a third name for either job is how the wrong
one gets called later. Re-exporting keeps one source of truth.

`looks_like_coordinate` lives here so callers outside `tools.py` can use it
without reaching into that tool-definitions module for one regex predicate.

`screen_and_resolve_place` screens queries and returned place data for
the `place_read` tool and the location route adapters.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Protocol

from .egress import scan_identifiers as scan_identifiers
from .egress import scan_outside
from .room import _key

log = logging.getLogger(__name__)

# A decimal lat,lng pair — «22.31,114.16» / «22.4106, 114.1245». BOTH numbers
# carry a decimal point, which is what tells a coordinate apart from a street
# address («12 Larkspur Rd» is integers): no legitimate place NAME is written this
# way, so a coordinate in a route argument is a leaked machine position, not
# somewhere a person typed. See `looks_like_coordinate`.
# A comma OR plain whitespace between the two numbers: Google Text Search locates a bare pair
# written either way.
_COORD_RE = re.compile(r"-?\d{1,3}\.\d+(?:\s*,\s*|\s+)-?\d{1,3}\.\d+")


def looks_like_coordinate(text: str) -> bool:
    """Whether a route argument is a raw coordinate (R-28).

    This is the outbound barrier for presence: a stored position (from Life360)
    must never leave in a tool ARGUMENT to Google. A person names a place —
    «沙田廣場», «Yoho Mall» — they do not type a decimal lat/lng pair, so
    blocking the pair costs no real query and closes the one exfil shape
    `scan_identifiers`/`_names_a_person` do not see. Range is NOT checked: an
    out-of-range pair is still a leaked coordinate, and blocking it too is the
    safe direction."""
    return _COORD_RE.search(text) is not None


#: What lands on a span in place of text the egress floor refuses. It NAMES the
#: pattern that fired, because «the trace shows nothing» and «the trace refused
#: to show it» are different readings and only one of them is a bug.
TRACE_WITHHELD = "(withheld from the trace: {reason})"


def trace_safe(text: str, *, content_checks: bool = True) -> tuple[str, str]:
    """`(what may go on a span, why the rest did not)`.

    **A trace is an egress.** The collector is a third party over the network,
    and `nora.agent.egress`'s own docstring says an identifier is «never safe to emit
    **or transmit**, whatever the destination». A prompt carries a turn's raw
    tool results — a `location_read` result is a live coordinate — so the two floor
    predicates that guard every other write of that class run here too.

    **Reused, not reinvented**, and deliberately the same pair
    `nora.agent.dream_screen` calls rather than `screen` itself: `screen` counts
    `nora_dream_screened_total{adaptor}`, and a trace decision incrementing a
    Dreamer series would make that counter answer two questions at once.
    `scan_identifiers` and not `scan_reply`, for `dream_screen`'s stated reason
    — `scan_reply`'s model-name pattern matches nine ordinary English words and
    is only ever right for text addressed to the group.

    **Fails closed at whole-text granularity**, which is the known cost: one
    coordinate anywhere in a prompt withholds the whole prompt. The provenance
    survives it — a caller stamps a `*_sha256` either way and the turn's own
    row is retained in Postgres — so the text is re-derivable by reference
    exactly when it is not readable inline. Per-block redaction would be finer
    but is a larger change.

    **It lives HERE rather than in `nora.obs.tracing`** because `nora.obs` sits
    BELOW `nora.agent` in the import contract, so the tracing helper cannot
    reach these predicates. The screen is therefore the CALLER's obligation at
    every generation span (`docs/operations/observability.md`), and `generation`'s
    `prompt`/`completion` parameters take already-screened text.
    """
    offence = scan_identifiers(text, content_checks=content_checks)
    if offence is not None:
        return TRACE_WITHHELD.format(reason=offence), offence
    if (content_checks and looks_like_coordinate(text)):
        return TRACE_WITHHELD.format(reason="coordinate"), "coordinate"
    return text, ""


def _names_a_person(text: str, names: frozenset[str]) -> bool:
    """Whether a venue/route argument names a known person. Substring,
    because a home address is phrased AROUND a name (「陳生屋企」), not as
    one. It is the third leg of the same outbound screen with
    `scan_identifiers` and `looks_like_coordinate`."""
    key = _key(text)
    return any(name in key for name in names)


class _PlaceSource(Protocol):
    async def place_read(self, name: str) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class PlaceScreenResult:
    """`screen_and_resolve_place`'s outcome. `status` is one of `"refused"`
    (screened out before any call — see `reason`), `"unavailable"` (no
    `route_source`, or the call itself raised), or `"resolved"` (the call
    completed; `data` is Google's own reply, already return-path-screened —
    it may still carry `data["status"]` of `"ok"`/`"ambiguous"`/
    `"not_found"`, which is the caller's to interpret)."""

    status: str
    reason: str | None = None
    data: dict[str, Any] | None = None


def _refused_before_the_call(
    query: str, person_names: frozenset[str] | None, *, content_checks: bool = True
) -> str | None:
    """Why a place query may not leave the host, or `None`: an identifier or a coordinate
    (`identifier`), or a known person's name (`person`). The outbound half of R-28, shared
    by `screen_and_resolve_place` and `screen_and_locate_place` so the two cannot drift."""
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
    """`screen_and_resolve_place`'s twin for a SERVICE that needs the coordinate: the
    same outbound screen, the call wrapped so it never raises, and the same return-path screen on
    Google's name, but the reply carries `lat` and `lng`. Only a caller that stores the pair may
    use it; its result must never reach a tool result (DEC-24)."""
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
    """Resolve a place query and screen the provider's response.

    The query passes the identifier and coordinate screens and, when
    supplied, the known person-name screen before reaching the provider.
    An absent provider or failed lookup returns `unavailable`.
    Identifiers are screened from returned names and addresses. Addresses
    that consist of raw coordinates are also stripped when checks are enabled.
    """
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
