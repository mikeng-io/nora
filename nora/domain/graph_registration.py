"""Identity and inherited scope of computed graph rows."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from nora.domain.lineage import PRESENCE, ROW, SOCIAL, Lineage, LineageEntry, message, unresolved

Exposure = Literal["external", "location", "internal", "operator"]
SourceKind = Literal["page", "account", "place"]
EXPOSURE_ORDER = ("external", "location", "internal", "operator")
DEPLOYED_ROLLUP_PERSONS = frozenset({"rollup_colocation", "rollup_outing"})
_SPEECH = frozenset({
    "messages", "message_edit", "message_reaction", "message_delete", "graph_exchange",
})
_POSTS = frozenset({"social_item", "social_item_count", "social_item_state", "social_poll"})
_ROOMLESS_WITHOUT_LIMITS = frozenset({
    "claim", "entity", "intention", "source_health", "claim_support", "lesson_tally",
    "intention_verdict",
})


def may_disclose(exposure: str, location: bool | None = None) -> bool:
    return exposure == "external" or (exposure == "location" and location is True)


def aggregate_minimum_exposure(source: str, lineage: Lineage) -> Exposure:
    if source.startswith("presence_") or source in DEPLOYED_ROLLUP_PERSONS:
        return "location"
    has_presence = any(entry.kind == PRESENCE for entry in lineage.section(ROW))
    return "internal" if has_presence else "external"


def identities_column(table: str) -> str:
    return "persons" if table in DEPLOYED_ROLLUP_PERSONS else "identities"


def source_lineage(
    source: str, *, origin: str | None, lineage: Lineage, unit_pass: bool,
    subject: str | None = None, is_dm: bool = False, has_place_tag: bool = False,
) -> Lineage:
    """Resolve the limits carried by a graph source."""
    if source in _SPEECH and (not is_dm or unit_pass):
        entry = unresolved(origin) if is_dm or origin is None else message(origin)
    elif (source in _POSTS or source == "presence_event") and (
        not unit_pass or subject is not None or origin is not None or lineage.sections
    ):
        entry = LineageEntry(PRESENCE if source == "presence_event" else SOCIAL, subject, origin)
    elif not lineage.sections and (
        origin is not None or (unit_pass and source not in _ROOMLESS_WITHOUT_LIMITS)
    ):
        entry = unresolved(origin)
    else:
        return lineage
    entries: tuple[LineageEntry, ...] = (entry,)
    if source == "social_item" and has_place_tag:
        entries += (LineageEntry(PRESENCE, subject, origin),)
    return lineage.union(Lineage.of({ROW: entries}))


class StaleBaseError(Exception):
    """A revision named a base that already has a successor."""


def stay_identity(row: Mapping[Any, Any]) -> dict[str, Any]:
    """Identify a stay by its subject, interval and position."""
    return {name: row[name] for name in ("subject_id", "started_ts", "ended_ts", "lat", "lng")}


def aggregate_graph_id(
    family: str, key: tuple[Any, ...], interval: tuple[datetime, datetime] | None,
) -> str:
    """Return a graph id for a semantic key and its interval, if any."""
    identity = json.dumps((family, key, interval), default=str, ensure_ascii=False)
    return f"aggregate:{hashlib.sha256(identity.encode()).hexdigest()}"


@dataclass(frozen=True, slots=True)
class InputScope:
    excluded_identities: tuple[str, ...]
    exposure: Exposure
    lineage: Lineage


def _excluded(entries: Iterable[LineageEntry]) -> Iterable[str]:
    for entry in entries:
        yield from entry.exclude_persons
        yield from _excluded(entry.reads)


def inherited_scope(
    inputs: Iterable[InputScope], *, build_lineage: Lineage, minimum: Exposure,
) -> InputScope:
    """Retain every input restriction and the most restrictive exposure."""
    exclusions = set(_excluded(build_lineage.section(ROW)))
    lineage = build_lineage
    exposure = minimum
    for source in inputs:
        exclusions.update(source.excluded_identities)
        exclusions.update(_excluded(source.lineage.section(ROW)))
        if EXPOSURE_ORDER.index(source.exposure) > EXPOSURE_ORDER.index(exposure):
            exposure = source.exposure
        lineage = lineage.union(source.lineage)
    return InputScope(tuple(sorted(exclusions)), exposure, lineage)
