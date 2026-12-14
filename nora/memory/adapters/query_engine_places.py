"""Mark whose home or workplace a selected presence row stands at, inside the read's scope."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.retrieval_scope import scoped_names
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.retrieval import RetrievalUnavailableError


@dataclass(frozen=True, slots=True)
class PlaceMark:
    """Content a row adds, and the identities its added content must not reach."""

    content: Mapping[str, object]
    excluded: tuple[str, ...] = ()


async def place_marks(read: SqlGraphRead, rows: Mapping[str, GraphRow]) -> dict[str, PlaceMark]:
    """A co-location's `at_home_of` as the names this read may show; an unnamed id is left out."""
    homes = {
        key: tuple(cast(list[str], row.image.get("at_home_of") or ()))
        for key, row in rows.items()
        if row.source == "rollup_colocation" and row.image is not None and not row.deleted_source
    }
    if not any(homes.values()):
        return {}
    if (audience := read._audience) is None:
        raise RetrievalUnavailableError("reading_room_unavailable")
    names = await scoped_names(
        audience.access, audience.scope, (person for ids in homes.values() for person in ids),
    )
    return {
        key: PlaceMark({"at_home_of": shown})
        for key, ids in homes.items()
        if (shown := [names[person] for person in ids if person in names])
    }
