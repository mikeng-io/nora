"""Ground media references and map locations for publication."""

from __future__ import annotations

import asyncio
import copy
import re
from collections.abc import Awaitable, Callable
from typing import Any

from nora.agent.egress import scan_identifiers
from nora.agent.security import PlaceLocator, screen_and_locate_place
from nora.documents.check import Finding
from nora.domain.media import code_matches, parse_media_type, resolve_room_media, room_sightings
from nora.domain.ports import MediaObjectStore, RecordStore
from nora.domain.quote_window import nothing_closed

_HEX = re.compile(r"^[0-9a-f]{6,64}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_HANDLES_SHOWN = 5

#: How many places one publish looks up at once. Each is a billed Places call, so the
#: fan-out is bounded even though a Map may name up to 50.
_LOCATE_CONCURRENCY = 5

#: How many DISTINCT places one publish may look up, over every Map in it. Each is a billed
#: Places call, and the schema bounds a Map at 50 but not how many Maps a document holds.
_MAX_PLACES_PER_PUBLISH = 50

#: Findings a Map can return, like the checker's own cap, so 50 unknown names are not 50 lines.
_MAX_PLACE_FINDINGS = 10


def _nodes(document: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Every node and the JSON Pointer of its props, without relying on a bounded depth."""
    found: list[tuple[str, dict[str, Any]]] = []
    stack: list[tuple[dict[str, Any], str]] = [(document["root"], "/root")]
    while stack:
        node, where = stack.pop()
        found.append((f"{where}/props", node))
        for index, child in enumerate(node.get("children") or []):
            stack.append((child, f"{where}/children/{index}"))
    return sorted(found, key=lambda pair: pair[0])


def document_images(document: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Everything that names a picture by `media`, in a document or a card, with its pointer."""
    found: list[tuple[str, dict[str, Any]]] = []
    for at, node in _nodes(document):
        stack: list[tuple[Any, str]] = [(node.get("props"), at)]
        while stack:
            value, where = stack.pop()
            if isinstance(value, dict):
                if "media" in value:
                    found.append((where, value))
                stack.extend((item, f"{where}/{key}") for key, item in value.items())
            elif isinstance(value, list):
                stack.extend((item, f"{where}/{index}") for index, item in enumerate(value))
    return sorted(found, key=lambda pair: pair[0])


def document_places(document: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Every public place a Map or a stop of a card's Plan names, with its pointer."""
    found: list[tuple[str, dict[str, Any]]] = []
    for at, node in _nodes(document):
        props = node.get("props") or {}
        if node.get("type") == "Map":
            found.extend((f"{at}/places/{i}", p) for i, p in enumerate(props.get("places", ())))
        elif node.get("type") == "Plan":
            found.extend((f"{at}/stops/{i}/place", stop["place"])
                         for i, stop in enumerate(props["stops"]) if "place" in stop)
    return found


async def sightings(
    *,
    records: RecordStore,
    media: MediaObjectStore,
    room_ids: Callable[[str, str], frozenset[str]],
    now_ms: Callable[[], int],
    window: int,
    platform: str,
    conversation_id: str,
    code: str,
    closed: Callable[[str, str], Awaitable[frozenset[int]]],
) -> set[str] | None:
    """Return distinct matching hashes in this room. None signals a failed read or a truncated scan
    without matches."""
    found: set[str] = set()
    truncated = False
    try:
        ids = room_ids(platform, conversation_id) | {conversation_id}
        now, left_out = now_ms(), await closed(platform, conversation_id)
        for cid in sorted(ids):
            # Share the sandbox resolver's recent window and 90-day room history keyed by message
            # row.
            seen = await room_sightings(
                records, platform=platform, conversation_id=cid, now_ms=now, window=window,
                media=media, closed=left_out,
            )
            truncated = truncated or seen.truncated
            for sha, sighting in code_matches(seen.sightings, code).items():
                # Images only (this block's own rule): a clip or a voice note is not a
                # picture, and a shared item's cover is a preview of someone else's post.
                if (
                    _SHA.match(sha)
                    and not sighting.cover
                    and parse_media_type(sighting.media_type)[0] == "image"
                ):
                    found.add(sha)
            # What Nora made or kept in this room is in the index, not in a message row.
            look = await resolve_room_media(
                media, code=code, platform=platform, conversation_id=cid
            )
            if not look.available:
                return None
            found.update(sha for sha in look.objects if _SHA.match(sha))
    except Exception:  # noqa: BLE001 - a store that is down is `unavailable`, not a guess
        return None
    if truncated and not found:
        return None
    return found


async def resolve_media(
    *,
    records: RecordStore,
    media: MediaObjectStore,
    room_ids: Callable[[str, str], frozenset[str]],
    now_ms: Callable[[], int],
    window: int,
    platform: str,
    conversation_id: str,
    document: dict[str, Any],
    room_unit: Callable[[str, str], str | None] | None = None,
    closed: Callable[[str, str], Awaitable[frozenset[int]]] = nothing_closed,
) -> tuple[dict[str, Any], tuple[str, ...], list[Finding], bool]:
    """Rewrite every picture's code to its full sha256. Returns the rewritten
    document, the shas it names, the findings, and whether a store was down."""
    scope_media = getattr(media, "for_audience", None)
    if scope_media is not None and room_unit is not None:
        unit = room_unit(platform, conversation_id)
        if unit is not None:
            media = scope_media(unit)
    rewritten = copy.deepcopy(document)
    findings: list[Finding] = []
    named: list[str] = []
    cache: dict[str, str | None] = {}
    for where, picture in document_images(rewritten):
        code = str(picture["media"])
        path = f"{where}/media"
        if not _HEX.match(code):
            findings.append(
                Finding(path, "media_code", "must be a media code: 6 to 64 hex characters")
            )
            continue
        if code not in cache:
            seen = await sightings(
                records=records, media=media, room_ids=room_ids, now_ms=now_ms,
                window=window, platform=platform, conversation_id=conversation_id,
                code=code, closed=closed,
            )
            if seen is None:
                return document, (), [], True
            if len(seen) == 1:
                cache[code] = next(iter(seen))
            else:
                cache[code] = None
                shown = ", ".join(sorted(s[:8] for s in seen)[:_HANDLES_SHOWN])
                if not seen:
                    message = "no matching picture in this room's recent messages"
                    findings.append(Finding(path, "media_unknown", message))
                else:
                    message = (
                        f"{code} matches {len(seen)} pictures in this room ({shown}); "
                        "use a longer code"
                    )
                    findings.append(Finding(path, "media_ambiguous", message))
                continue
        sha = cache[code]
        if sha is None:
            findings.append(
                Finding(path, "media_unknown", f"no single picture for code {code}")
            )
        else:
            picture["media"] = sha
            named.append(sha)
    return rewritten, tuple(sorted(set(named))), findings, False


async def ground_maps(
    *,
    place_locator: PlaceLocator | None,
    content_checks: bool,
    document: dict[str, Any],
    person_names: frozenset[str] | None,
    live_addresses: frozenset[str] | None = None,
) -> tuple[dict[str, Any], list[Finding], bool]:
    """Resolve coordinates by name independently of model-supplied geometry. A place that does not
    resolve to exactly one is a finding, never a guess; the last value marks the locator down."""
    rewritten = copy.deepcopy(document)
    places = document_places(rewritten)
    if not places:
        return rewritten, [], False
    findings: list[Finding] = []
    resolved: dict[str, dict[str, Any] | None] = {}
    gate = asyncio.Semaphore(_LOCATE_CONCURRENCY)
    live = {a.strip().casefold() for a in (live_addresses or ()) if a.strip()}

    def key(name: str) -> str:
        return " ".join(name.split()).casefold()

    async def look(name: str) -> None:
        folded = key(name)
        if any(a in folded or folded in a for a in live):
            # Reject addresses revealed by place_read this turn because mapping would publish a live
            # position.
            resolved[key(name)] = {"status": "refused", "reason": "live_position"}
            return
        async with gate:
            got = await screen_and_locate_place(
                name, place_locator=place_locator, person_names=person_names,
                content_checks=content_checks,
            )
        resolved[key(name)] = got.data if got.status == "resolved" else {"status": got.status}
        if got.status == "refused":
            resolved[key(name)] = {"status": "refused", "reason": got.reason}

    first_spelling: dict[str, str] = {}
    for _, p in places:
        first_spelling.setdefault(key(str(p.get("name", ""))), str(p.get("name", "")))
    if len(first_spelling) > _MAX_PLACES_PER_PUBLISH:
        return rewritten, [Finding(
            "", "place_limit",
            f"a document may map at most {_MAX_PLACES_PER_PUBLISH} different places in total, "
            f"and this one names {len(first_spelling)}; keep the ones that matter",
        )], False
    await asyncio.gather(*(look(n) for n in first_spelling.values()))
    if any((resolved[k] or {}).get("status") == "unavailable" for k in first_spelling):
        return document, [], True
    for _, node in _nodes(rewritten):
        if node.get("type") == "Map":
            node["props"].pop("route", None)
    for path, place in places:
        got = resolved[key(str(place.get("name", "")))] or {}
        status = got.get("status")
        if status == "ok" and "lat" in got and "lng" in got:
            place["lat"], place["lng"] = got["lat"], got["lng"]
            continue
        place.pop("lat", None)
        place.pop("lng", None)
        name = str(place.get("name", ""))
        if status == "ambiguous":
            could = ", ".join(
                c
                for c in (str(c) for c in got.get("could_be", [])[:3])
                if scan_identifiers(c, content_checks=content_checks)
                is None  # as `place_read` screens its candidates
            )
            findings.append(Finding(
                path, "place_ambiguous",
                f"{name!r} matches several places ({could}); name it more fully",
            ))
        elif status == "refused":
            findings.append(Finding(
                path, "place_refused",
                "a Map shows public places by name; a person's home or position, an "
                "identifier or a coordinate cannot be mapped",
            ))
        else:
            findings.append(Finding(
                path, "place_unknown",
                f"no place found for {name!r}; name a place a map knows",
            ))
    return rewritten, findings[:_MAX_PLACE_FINDINGS], False
