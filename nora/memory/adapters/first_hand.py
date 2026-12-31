"""Which first-hand texts (`TEXTS`) a row to be stored repeats by the words it says (`said`)."""

from collections.abc import Collection, Iterator, Mapping
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.lineage import SAID, split_room
from nora.domain.media import LABELS
from nora.infra.sql.cognitive_graph_schema import EDGE
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.schema import MESSAGES
from nora.memory.domain.admission_ports import AdmissionUnavailableError
from nora.memory.domain.matters import is_chinese, tells, words_of
from nora.memory.domain.time_trigger import aware_instant

#: Fields of a stored row that hold an id, a time or a word of a closed list. All others are said.
CODED = frozenset(EDGE.c.keys()) | frozenset((  # noqa: SIM905
    "part grade attribute sort part_of_day owed_by owed_to owner repeats form done_when_form "
    "holds_while_form drop_when_form delivery_mode ending source_ref_kind source_ref_value tools "
    "circle place zone created_by recurrence identity_id platform room graph_id path act_id "
    "family about field op").split())
#: A line, and a talk of several lines.
SPOKEN = frozenset({"messages", "graph_exchange"})
_READ = """(SELECT string_agg(concat_ws(' ', o.title, o.description, CASE WHEN o.media_type
    LIKE 'audio/%' OR o.title || o.description = '' THEN o.content END), ' ')
    FROM media_objects o WHERE o.sha256 IN (SELECT {}))"""
_OFFER = """CASE WHEN source_kind = 'offer' THEN
    CAST(jsonb_path_query_array({}, '$.**?(@.type()=="string")') AS text) END"""
#: All that a source says. A test names every other source that can be shown, and why it is none.
TEXTS = {
    "messages": f"""concat_ws(' ', body, {_READ.format("nora_attachment_digests(media_json)")},
        (SELECT string_agg(e.body, ' ') FROM message_edit e WHERE e.message_id = t.id))""",  # noqa: S608
    "message_edit": "body", "graph_exchange": "text", "media_item": _READ.format("t.sha256"),
    "social_item": f"""concat_ws(' ', caption, alt_text, location,
        {_READ.format("unnest(string_to_array(media_ref, ','))")}, (SELECT string_agg(s.place, ' ')
        FROM social_item_state s WHERE s.network = t.network AND s.item_id = t.item_id))""",  # noqa: S608
    "presence_stays": """concat_ws(' ', address,
        (SELECT p.label FROM presence_derived_places p WHERE p.id = t.place_id))""",
    "presence_derived_places": "label", "rollup_colocation": "place_label",
    "rollup_outing": "concat_ws(' ', place_label, district, city)",
    **dict.fromkeys(("activity_event", "activity_session", "rollup_coplay"),
                    "concat_ws(' ', activity, title)"),
    "platform_observation": _OFFER.format("payload"),
    "platform_object_state": _OFFER.format("source_state"),
}
_SHOWN = " UNION ALL ".join((
    "SELECT id, NULL FROM registry WHERE unit = :unit AND id = ANY(:ids) AND state <> 'live' "
    "AND table_name = ANY(:sources)",
    *(f"SELECT graph_id, coalesce({text}, '') FROM {source} t WHERE unit = :unit "  # noqa: S608
      "AND graph_id = ANY(:ids)" for source, text in TEXTS.items())))


def said(value: object) -> Iterator[str]:
    if isinstance(value, str) and aware_instant(value) is None:
        yield from (word for word in words_of(value) if len(word) > 1 or not is_chinese(word))
    elif isinstance(value, (Mapping, list, tuple)):
        for held in ([held for name, held in value.items() if name not in CODED]
                     if isinstance(value, Mapping) else value):
            yield from said(held)


async def repeated(
    conn: AsyncConnection, unit: str, ids: Collection[str], row: Mapping[str, Any],
    rooms: Collection[str], cited: Collection[str],
) -> frozenset[str]:
    says, shown, m = list(said(row)), dict[str, set[str]](), MESSAGES.c
    if not tells(says, says):  # It retires or links something, and says nothing itself.
        return frozenset()
    for key, text in await conn.execute(
            sa.text(_SHOWN), {"unit": unit, "ids": list(ids), "sources": list(TEXTS)}):
        if text is None:  # Deleted since, so nobody can tell whether the row repeats it.
            raise AdmissionUnavailableError(commit_uncertain=False)
        shown[key] = shown.get(key, set()) | set(says).intersection(words_of(text))
    near = {key for key in shown if tells(says, shown[key])}
    known = set[str]().union(*(shown[key] for key in cited & shown.keys()))
    asked = set[str]().union(*(shown[key] for key in near)) - known
    if not asked:
        return frozenset()
    # Chinese has no case and no trigrams, so its plan must see the words: a reused one is slow.
    for body in await conn.scalars(sa.select(m.body).where(
            m.unit == unit, sa.tuple_(m.platform, m.conversation_id).in_(map(split_room, rooms)),
            m.hidden_at.is_(None), m.state == "live", graph_visible(MESSAGES),
            sa.or_(m.is_nora == 0, m.delivery_status == "sent"),
            sa.or_(*((m.body.like if is_chinese(word) else m.body.ilike)(
                sa.literal(f"%{word}%", literal_execute=True)) for word in asked)))):
        known.update(asked.intersection(words_of(body)))
    return frozenset(key for key in near if tells(says, shown[key] - known))


def lineage_of_words(table: sa.Table) -> sa.ColumnElement[Any]:
    """The lineage of a line or a talk, which names it as words only where people wrote all of it:
    Nora's own lines may repeat anything, and what was read from a file or heard was not said."""
    def wrote(m: Any) -> sa.ColumnElement[bool]:
        return sa.and_(
            m.is_nora == 0, m.conversation_type == "group",
            *(sa.func.coalesce(c, "[]").in_(("[]", "null", "")) for c in (
                m.media_json, m.external_files_json)),
            sa.not_(sa.func.coalesce(m.raw_json, "").op("~")(r'"voice"\s*:\s*true')),
            sa.not_(sa.func.coalesce(m.body, "").op("~")(rf"\[({'|'.join(sorted(LABELS))})[] :]")))
    lineage, entry = table.c.lineage, sa.func.jsonb_build_array
    words = wrote(table.c) if table.name == "messages" else None
    if words is None:
        m = MESSAGES.alias("written").c
        words = sa.select(sa.func.count()).where(
            m.unit == table.c.unit, m.graph_id == sa.any_(table.c.members), wrote(m),
        ).scalar_subquery() == sa.func.cardinality(table.c.members)
    no_limit = lineage == sa.cast(sa.literal("{}"), JSONB)
    return sa.case(
        (words & no_limit, entry(entry("message", SAID, table.c.origin_room))), else_=lineage)


def with_words(table: sa.Table, image: Any) -> Any:
    """A whole row as it is read, with `lineage_of_words` in place of the stored one."""
    return image if table.name not in SPOKEN else image.op("||")(sa.func.jsonb_build_object(
        "lineage", lineage_of_words(table), type_=JSONB))
