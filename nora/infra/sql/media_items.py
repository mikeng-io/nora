"""Derive one item per distinct visual attachment consistently across live writes, replay and
registration so item edges agree.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

import sqlalchemy as sa

from nora.domain.graph_stimuli import REPLAY_ITEM_STIMULI, GraphStimulus
from nora.domain.media import MediaBlob, parse_media_type
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.graph_writes import check_edge
from nora.infra.sql.schema import MESSAGES

_PLANES = (
    "origin_room", "identities", "lineage", "exposure",
    "occurred_at", "asserted_at", "valid_from", "valid_to", "rev_code",
    "rev_instruction", "rev_skill", "rev_config", "rev_identity", "rev_policy",
)
_COLUMNS = ", ".join(_PLANES)
_MESSAGE_PLANES = ", ".join(f"m.{name}" for name in _PLANES if name != "lineage")
_ITEM_PLANES = ", ".join(f"s.{name}" for name in _PLANES)
_EDGE_PLANES = ", ".join(f"mi.{name}" for name in _PLANES)

# A message with no lineage of its own is room-scoped: its media item names
# the room, so the search index admits it only where that room's words may go.
_SIGHTINGS = f"""
    WITH sightings AS MATERIALIZED (
        SELECT DISTINCT ON (m.id, blob.value->>'sha256')
               m.id AS message_id, m.unit, {_MESSAGE_PLANES},
               CASE WHEN m.lineage IN ('{{{{}}}}'::jsonb, '[]'::jsonb)
                    THEN jsonb_build_array(jsonb_build_array(
                        'message', NULL, m.platform || ':' || m.conversation_id))
                    ELSE m.lineage END AS lineage,
               blob.value->>'sha256' AS sha256,
               coalesce(blob.value->>'media_type', '') AS media_type,
               coalesce((blob.value->>'size')::bigint, 0) AS size,
               blob.value->>'filename' AS filename,
               coalesce(blob.value->>'role', '') AS role,
               'item:' || encode(sha256(convert_to(
                   json_build_array('media_item',
                       json_build_array(m.id, blob.value->>'sha256'))::text,
                   'UTF8')), 'hex') AS graph_id
        FROM messages m
        CROSS JOIN LATERAL nora_attachment_digests(m.media_json) digest
        JOIN LATERAL jsonb_array_elements(m.media_json::jsonb) blob
          ON blob.value->>'sha256' = digest
        WHERE m.unit IS NOT NULL AND m.graph_id IS NOT NULL {{where}}
          AND m.state = 'live' AND m.hidden_at IS NULL
          AND split_part(coalesce(blob.value->>'media_type', ''), '/', 1) IN ('image', 'video')
          AND EXISTS (SELECT FROM registry r WHERE r.unit = m.unit AND r.id = m.graph_id
                      AND r.state = 'live')
          AND NOT nora_graph_revoked(m.unit, m.graph_id, 'messages', m.id::text)
          AND NOT nora_media_revoked(m.unit, blob.value->>'sha256')
        ORDER BY m.id, blob.value->>'sha256'
    )
"""  # noqa: S608 -- fixed column names

# Registry rows first, as their own statement, so every trigger on the item
# sees its identity. A registered identity, live or tombstoned, is never
# registered again: a forgotten or expired item stays gone.
_ITEM_REGISTRY = _SIGHTINGS + """
    INSERT INTO registry (id, unit, kind, table_name, registered_at)
    SELECT s.graph_id, s.unit, 'item', 'media_item', coalesce(s.asserted_at, now())
    FROM sightings s
    WHERE NOT EXISTS (SELECT FROM registry r WHERE r.unit = s.unit AND r.id = s.graph_id)
    ON CONFLICT DO NOTHING
"""  # noqa: S608 -- fixed column names
_ITEMS = _SIGHTINGS + f"""
    INSERT INTO media_item (
        message_id, sha256, media_type, size, filename, role, graph_id, unit,
        kind, basis, state, writer, {_COLUMNS}
    )
    SELECT s.message_id, s.sha256, s.media_type, s.size, s.filename, s.role, s.graph_id,
           s.unit, 'item', 'observed', 'live', 'SqlRecordStore', {_ITEM_PLANES}
    FROM sightings s
    WHERE EXISTS (SELECT FROM registry r WHERE r.unit = s.unit AND r.id = s.graph_id
                  AND r.state = 'live')
    ON CONFLICT DO NOTHING
"""  # noqa: S608 -- fixed column names

# The edge written below, from a message's item to its media item.
_TYPE, _BASIS = "carries", "observed"
check_edge(_TYPE, _BASIS, "item", "item")

# Every registered media item has its edge, so items restored from history
# and items derived here end the same; the edge is dated by its message.
_CARRIED = """
    WITH carried AS MATERIALIZED (
        SELECT mi.*, m.graph_id AS message_graph,
               'item-edge:' || encode(sha256(convert_to(
                   json_build_array('carries', m.graph_id, mi.graph_id)::text,
                   'UTF8')), 'hex') AS edge_id
        FROM media_item mi JOIN messages m ON m.id = mi.message_id
        WHERE mi.unit IS NOT NULL AND mi.graph_id IS NOT NULL AND mi.state = 'live'
          AND m.graph_id IS NOT NULL {where}
    )
"""
_EDGE_REGISTRY = _CARRIED + """
    INSERT INTO registry (id, unit, kind, table_name, registered_at)
    SELECT c.edge_id, c.unit, 'edge', 'edge', coalesce(c.asserted_at, now()) FROM carried c
    WHERE NOT EXISTS (SELECT FROM registry r WHERE r.unit = c.unit AND r.id = c.edge_id)
    ON CONFLICT DO NOTHING
"""  # noqa: S608 -- fixed column names
_EDGES = _CARRIED + f"""
    INSERT INTO edge (id, unit, kind, basis, state, writer, type, src_id, dst_id, {_COLUMNS})
    SELECT mi.edge_id, mi.unit, 'edge', '{_BASIS}', 'live', 'SqlRecordStore', '{_TYPE}',
           mi.message_graph, mi.graph_id, {_EDGE_PLANES}
    FROM carried mi
    WHERE EXISTS (SELECT FROM registry r WHERE r.unit = mi.unit AND r.id = mi.edge_id
                  AND r.state = 'live')
    ON CONFLICT DO NOTHING
"""  # noqa: S608 -- fixed column names


# Each new item's search trigger takes that item's visibility lock until commit,
# so a bulk derivation first holds every item's visibility in one lock instead.
_HOLD = "SELECT nora_graph_visibility_hold()"


def derivation(
    *, one_message: bool = False, returning: bool = False,
) -> tuple[sa.TextClause, ...]:
    """The statements in order: the four writes, after the visibility hold
    unless `one_message` binds `:message_id`; `returning` makes the item
    statement return each item it added."""
    items = "AND m.id = :message_id" if one_message else ""
    edges = "AND mi.message_id = :message_id" if one_message else ""
    added = _ITEMS + " RETURNING message_id, unit, graph_id" if returning else _ITEMS
    hold = () if one_message else (sa.text(_HOLD),)
    return hold + tuple(sa.text(statement.format(where=where)) for statement, where in (
        (_ITEM_REGISTRY, items), (added, items), (_EDGE_REGISTRY, edges), (_EDGES, edges),
    ))


async def derive_media_items(conn: Any, *, message_id: int | None = None) -> int:
    """Derive the missing items and edges; returns the items added."""
    params = {} if message_id is None else {"message_id": message_id}
    *hold, registry, items, edge_registry, edges = derivation(
        one_message=message_id is not None, returning=True,
    )
    for statement in (*hold, registry):
        await conn.execute(statement, params)
    added = (await conn.execute(items, params)).all()
    await conn.execute(edge_registry, params)
    await conn.execute(edges, params)
    await _raise_stimuli(conn, added)
    return len(added)


async def _raise_stimuli(conn: Any, added: Sequence[Any]) -> int:
    # Each added item takes its message's stimulus, of the same kind and instant;
    # a message that raised none (Nora's own) gives its items none. Returns how many it raised.
    by_message: dict[int, list[Any]] = defaultdict(list)
    for item in added:
        by_message[item.message_id].append(item)
    if not by_message:
        return 0
    m, s = MESSAGES.c, GRAPH_STIMULUS.c
    raised = await conn.execute(
        sa.select(m.id, s.kind, s.eligible_at, s.room, s.identity, s.cues, s.occurrence,
                  s.platform)
        .select_from(GRAPH_STIMULUS.join(MESSAGES, (m.unit == s.unit) & (m.graph_id == s.graph_id)))
        .where(m.id.in_(tuple(by_message)), s.kind.in_(REPLAY_ITEM_STIMULI))
        .order_by(m.id, s.kind, s.occurrence),
    )
    count = 0
    for message in raised:
        for item in by_message[message.id]:
            await SqlGraphStimuli.append_in(conn, GraphStimulus(
                item.unit, message.kind, item.graph_id, message.eligible_at, "media_item",
                message.room, message.identity, tuple(message.cues),
                occurrence=message.occurrence, platform=message.platform,
            ))
            count += 1
    return count


def carries_visual(blobs: Iterable[MediaBlob]) -> bool:
    return any(parse_media_type(blob.media_type)[0] in ("image", "video") for blob in blobs)


async def write_media_items(conn: Any, message_id: int, blobs: Iterable[MediaBlob]) -> None:
    """Derive one appended message's items inside its own transaction."""
    if carries_visual(blobs) and await conn.scalar(
        sa.text("SELECT to_regclass('media_item') IS NOT NULL"),
    ):
        await derive_media_items(conn, message_id=message_id)
