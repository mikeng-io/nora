"""Find what was said, shown or where at first hand that a note repeats."""

from collections import defaultdict
from collections.abc import Collection, Sequence

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.lineage import split_room
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.schema import MESSAGES, METADATA, PRESENCE_DERIVED_PLACES, PRESENCE_STAYS
from nora.memory.domain.matters import tells, words_of

_TEXTS = {
    "messages": ("body",), "social_item": ("caption", "alt_text", "location"),
    "presence_stays": ("address",), "presence_derived_places": ("label",),
    "rollup_colocation": ("place_label",), "rollup_outing": ("place_label", "district", "city"),
}


async def repeated(
    conn: AsyncConnection, unit: str, ids: Collection[str], said: Sequence[str],
    rooms: Collection[str], cited: Collection[str],
) -> frozenset[str]:
    s, m, stay, place = GRAPH_SEARCH.c, MESSAGES.c, PRESENCE_STAYS.c, PRESENCE_DERIVED_PLACES.c
    parts = [
        *(sa.select(t.c.graph_id, t.c[name]).where(t.c.unit == unit, t.c.graph_id.in_(ids))
          for table, names in _TEXTS.items() for t in (METADATA.tables[table],) for name in names),
        sa.select(s.graph_id, s.text).where(s.unit == unit, s.graph_id.in_(ids),
                                            s.table_name.in_(("graph_exchange", "media_item"))),
        sa.select(stay.graph_id, place.label).where(
            stay.unit == unit, stay.graph_id.in_(ids), place.id == stay.place_id)]
    words: dict[str, set[str]] = defaultdict(set)
    for key, text in await conn.execute(sa.union_all(*parts)):
        words[key].update(set(said).intersection(words_of(text or "")))
    near = {key for key in words if tells(said, words[key])}
    if not near:
        return frozenset()
    asked = set[str]().union(*(words[key] for key in near))
    known = set[str]().union(*(words[key] for key in cited & words.keys()))
    # Chinese has no case and no trigrams, so its plan must see the words: a reused one is slow.
    for body in await conn.scalars(sa.select(m.body).where(
            m.unit == unit, sa.tuple_(m.platform, m.conversation_id).in_(map(split_room, rooms)),
            m.hidden_at.is_(None), m.delivery_status.not_in(("failed", "withheld")),
            sa.or_(sa.false(), *((m.body.like if w[0] >= "\u3400" else m.body.ilike)(
                sa.literal(f"%{w}%", literal_execute=True)) for w in asked - known)))):
        known.update(asked.intersection(words_of(body)))
    return frozenset(key for key in near if tells(said, words[key] - known))
