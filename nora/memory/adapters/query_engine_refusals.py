"""Tell a row this audience will never be shown from one it is refused only for now."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from nora.domain.acquaintances import LINES, Before
from nora.domain.lineage import ACQUAINTANCE, PLAY, PORTAL, PRESENCE, SOCIAL, Lineage, split_room
from nora.memory.adapters.query_engine_rows import GraphReadError, read_live_structure
from nora.memory.domain.query_engine import LINKS_UNREAD, REVISIONS_FOLLOWED, REVISIONS_UNREAD
from nora.memory.domain.retrieval import RetrievalUnavailableError

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_session import SqlGraphRead, _Audience


async def latest_revisions(read: SqlGraphRead, ids: tuple[str, ...]) -> dict[str, str]:
    """Each id's current revision, itself when nothing replaced it. Scope is not asked of the
    revisions between: a row is judged at its current one."""
    current = {key: key for key in ids}
    for _ in range(REVISIONS_FOLLOWED + 1):
        following = await read._successors(tuple(dict.fromkeys(current.values())))
        moved = {root: following[key] for root, key in current.items() if key in following}
        if not moved:
            return current
        current.update(moved)
    raise GraphReadError(REVISIONS_UNREAD)


async def refused_for_good(read: SqlGraphRead, ids: tuple[str, ...]) -> frozenset[str]:
    """Of `ids`, the rows that are gone, and those refused by nothing that can recover by itself.
    A row the replay clock withholds is not refused."""
    audience = read._audience
    if audience is None or read._time.system_at is not None:
        return frozenset()
    routes, versions = await read_live_structure(read._conn, read._unit, ids, read._time)
    blocked = await read._load_social_preferences(versions)
    refused = set()
    for key in ids:
        route = routes.get(key)
        if route is None or route.tombstoned or route.revoked:
            refused.add(key)
            continue
        if key not in versions:
            raise GraphReadError("row_version_unavailable")
        image, revoked = versions[key]
        if revoked or image.get("state") == "hidden" or (
            not read._permits(route, image, False, social_blocked=key in blocked)
            and not _may_recover(audience, route.source, image)
        ):
            refused.add(key)
    return frozenset(refused)


def link_carries(read: SqlGraphRead, link: str, origin: str | None, lineage: Any) -> bool:
    """Whether the readers may know a link that a statement of its own followed; both its ends are
    asked about apart. Raises where nobody could look."""
    clearance = read._clearance
    if clearance is None:
        return read._audience is None
    if clearance.permits(lineage, origin=origin, source="edge", record=link):
        return True
    if clearance.unsure(lineage, origin=origin, source="edge", record=link):
        raise RetrievalUnavailableError(LINKS_UNREAD)
    return False


def hides_somebody(before: Before, source: str, image: Mapping[str, Any]) -> bool:
    """Whether nobody could look if a row tells of a reader: of an acquaintance, or in a line."""
    if before.lines_unread and source in LINES:
        return True
    return before.unread and any(
        entry.kind == ACQUAINTANCE
        for entry in Lineage.from_json(image.get("lineage")).entries())


def _may_recover(audience: _Audience, source: str, image: Mapping[str, Any]) -> bool:
    """Whether what refuses `image` may be a member, room or roster that is unknown just now."""
    scope, live = audience.scope, audience.reading.live
    origin = image.get("origin_room")
    entries = tuple(Lineage.from_json(image.get("lineage"), origin=origin).entries())
    kinds = {entry.kind for entry in entries}
    refs = tuple(ref for ref in (origin, *(entry.origin for entry in entries)) if ref)
    unit = scope.clearance is not None and scope.clearance.unit
    if scope.clearance is not None and hides_somebody(scope.clearance.before, source, image):
        return True
    # What the unit's people decide: it opens once everybody here is known to be of the unit.
    of_unit = PLAY in kinds or (not unit and (not refs or SOCIAL in kinds))
    if audience.target.unknown_members or (of_unit and scope.unsettled) or (
            _rests_on_unnamed(audience, refs, of_unit)):
        return True
    if not scope.whole_unit and (
        live is None or not live.available or live.degraded or live.unnamed > 0
        or PRESENCE in kinds  # rests on circles, which are read apart
    ):
        return True
    return any(
        ref not in scope.room_keys and _unsettled(ref, scope.unsettled)
        for ref in refs
    )


def _rests_on_unnamed(audience: _Audience, refs: tuple[str, ...], of_unit: bool) -> bool:
    """Whether a room with somebody unknown on its list could change the answer."""
    # Such a room is the one that is read, one the row is from, or one whose people are counted.
    unnamed = [room for room in audience.target.rooms if room.unnamed]
    if audience.scope.whole_unit:
        return bool(unnamed) and of_unit
    here = audience.target.room
    return (here is not None and here.unnamed) or any(
        of_unit or any(room.is_room(ref) for ref in refs)
        for room in unnamed)


def _unsettled(ref: str, unsettled: frozenset[str]) -> bool:
    platform, room = split_room(ref)
    server, separator, _ = room.partition("/")
    return platform == PORTAL or room in unsettled or f"{server}{separator}" in unsettled
