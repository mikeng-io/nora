"""Find what production did, since the finished copy, to the evidence the imported graph cites.

Both databases are compared row by row, because production may have removed a message without a
trace, and an exchange or a media item of a hidden message isn't built again. Only the finished copy
still says which messages an exchange held.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.social_stream import HIDING_STATES
from nora.infra.sql.aggregate_revocations import aggregate_key, aggregate_unavailable
from nora.infra.sql.cognitive_graph_schema import EXPIRED_COVERAGE, GRAPH_EXCHANGE, MEDIA_ITEM
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.schema import MESSAGE_DELETE, METADATA, ROW_HISTORY, SOCIAL_ITEM_STATE
from nora.memory.adapters.cutover_import_io import chunks, keyset_batches, pk_columns
from nora.memory.adapters.support_revocation import derived_revoked
from nora.memory.domain.cutover_plan import row_key_json
from nora.memory.domain.cutover_withdrawal import ListedItem, Rulings, Standing
from nora.memory.domain.registration import (
    AGGREGATE_FAMILIES,
    BACKFILL_ITEM_SOURCES,
    DERIVED_SUPPORT_SOURCES,
)

Key = tuple[str, str]
Span = tuple[datetime, datetime]
_CHUNK = 2_000
#: The columns that name a social post, in its own row and in those about it.
_POST = ("network", "item_id")
#: Messages come first, because their edits, reactions and media follow them.
_COMPARED = ("messages", *(t for t in BACKFILL_ITEM_SOURCES if t != "messages"), "media_item")


@dataclass(slots=True)
class ProductionChanges:
    """The standing of every item production no longer holds as the finished copy does."""

    standing: dict[Key, Standing] = field(default_factory=dict)
    listed: set[ListedItem] = field(default_factory=set)
    expired: dict[tuple[str, str, str | None], Span] = field(default_factory=dict)
    #: Posts taken down or hidden, by network and item id.
    withdrawn_posts: frozenset[Key] = frozenset()

    def add_expired(self, source: str, row: Mapping[str, Any]) -> None:
        at = row["occurred_at"] or row["asserted_at"]
        for identity in row["identities"] or (None,):
            key = row["unit"], source, identity
            first, last = self.expired.get(key, (at, at))
            self.expired[key] = min(first, at), max(last, at)


async def compare_items(
    source: AsyncConnection, target: AsyncConnection, *,
    stop: datetime, horizon_days: Mapping[str, int], translations: Collection[Key],
    rulings: Rulings,
) -> ProductionChanges:
    """Compare every registered item of the finished copy with production's row of the same key.

    The design page says which rows count as withdrawn, expired or replaced. Any other is listed.
    """
    changes = ProductionChanges(withdrawn_posts=await _withdrawn_posts(target))
    by_message: dict[int, Standing] = {}
    unsent = await _unsent(target)
    for name in _COMPARED:
        table = METADATA.tables[name]
        c = table.c
        pk = pk_columns(table)
        touches = "message_id" in c
        days = horizon_days.get(name)
        columns = [c[key] for key in dict.fromkeys((
            *pk, "unit", "graph_id", "occurred_at", "asserted_at", "identities",
            *(("message_id",) if touches else ()),
            *(key for key in (*_POST, "expires_at") if key in c),
        ))]
        async for batch in keyset_batches(
            source, table, columns=columns,
            where=sa.and_(c.unit.is_not(None), c.graph_id.is_not(None), c.state != "tombstoned"),
        ):
            held = await _held(target, table, pk, batch)
            removed = await _removed(target, table, pk, [
                row for row in batch if tuple(row[col] for col in pk) not in held
            ])
            # A forgotten message takes its edits, reactions and media with it.
            forgotten = set() if name != "messages" else await _revoked(
                target, [(row["unit"], row["graph_id"]) for row in batch],
            )
            for row in batch:
                key = row["unit"], row["graph_id"]
                if key in translations:
                    continue
                there = held.get(tuple(row[col] for col in pk))
                gone = removed.get(row_key_json(row, pk))
                parent = by_message.get(row["message_id"]) if touches else None
                standing: Standing
                if (
                    (there is not None and there["hidden"]) or (gone is not None and gone.hidden)
                    or (name == "messages" and row["id"] in unsent)
                    or _of_withdrawn_post(row, changes) or key in forgotten
                ):
                    standing = "withdrawn"
                elif parent is not None:
                    standing = parent
                elif there is not None:
                    if (there["unit"], there["graph_id"]) == key:
                        continue
                    standing = "replaced"
                elif name == "media_item":
                    standing = "replaced"
                elif (
                    gone is not None and days is not None and min(gone.at, stop)
                    - (row["occurred_at"] or row["asserted_at"]) > timedelta(days=days)
                ) or (
                    # A page also leaves when its own time is up, and nothing can hide one.
                    name == "fetched_pages"
                    and row["expires_at"] <= (stop if gone is None else min(gone.at, stop))
                ):
                    standing = "expired"
                else:
                    item = ListedItem("lost_row", *key)
                    changes.listed.add(item)
                    ruled = rulings.verdicts.get(item)
                    standing = "expired" if ruled == "expired" else "withdrawn"
                changes.standing[key] = standing
                if name == "messages":
                    by_message[row["id"]] = standing
                if standing == "expired" and there is None:
                    changes.add_expired(name, row)
    return changes


async def _held(
    target: AsyncConnection, table: sa.Table, pk: tuple[str, ...],
    batch: Sequence[Mapping[str, Any]],
) -> dict[tuple[Any, ...], sa.RowMapping]:
    c = table.c
    hidden = c.state == "hidden"
    if "hidden_at" in c:
        hidden = hidden | c.hidden_at.is_not(None)
    cols = [c[key] for key in pk]
    held: dict[tuple[Any, ...], sa.RowMapping] = {}
    for chunk in chunks([tuple(row[key] for key in pk) for row in batch], _CHUNK):
        where = (
            cols[0].in_([k[0] for k in chunk]) if len(cols) == 1
            else sa.tuple_(*cols).in_(chunk)
        )
        for row in (await target.execute(
            sa.select(*cols, c.unit, c.graph_id, hidden.label("hidden")).where(where),
        )).mappings():
            held[tuple(row[key] for key in pk)] = row
    return held


@dataclass(frozen=True, slots=True)
class _Removal:
    """What history says of a missing row: the time of its removal, and if it was hidden."""

    at: datetime
    hidden: bool


async def _unsent(target: AsyncConnection) -> frozenset[int]:
    """The messages someone deleted, also where the record of it left with its message."""
    h = ROW_HISTORY.c
    return frozenset(await target.scalars(sa.select(h.image["message_id"].as_integer()).distinct()
                     .where(h.table_name == MESSAGE_DELETE.name)))


async def _withdrawn_posts(target: AsyncConnection) -> frozenset[Key]:
    """The posts taken down or hidden: a state row says so, and the post's own row doesn't."""
    image = ROW_HISTORY.c.image
    rows = await target.execute(sa.select(*(image[key].astext for key in _POST)).distinct().where(
        ROW_HISTORY.c.table_name == SOCIAL_ITEM_STATE.name,
        image["source_state"].astext.in_(HIDING_STATES),
    ))
    return frozenset((network, item_id) for network, item_id in rows)


def _of_withdrawn_post(
    row: Mapping[str, Any] | sa.RowMapping, changes: ProductionChanges,
) -> bool:
    return _POST[1] in row and (row[_POST[0]], row[_POST[1]]) in changes.withdrawn_posts


async def _removed(
    target: AsyncConnection, table: sa.Table, pk: tuple[str, ...],
    gone: Sequence[Mapping[str, Any]],
) -> dict[str, _Removal]:
    """Read the recorded removal of each row, by its key."""
    h = ROW_HISTORY.c
    out: dict[str, _Removal] = {}
    for chunk in chunks([row_key_json(row, pk) for row in gone], _CHUNK):
        rows = await target.execute(sa.select(
            h.row_key, h.recorded_at,
            sa.or_(
                sa.func.coalesce(h.image["state"].astext == "hidden", sa.false()),
                h.image["hidden_at"].astext.is_not(None),
            ),
        ).where(
            h.table_name == table.name, h.superseded_at.is_(None), h.op == "delete",
            h.row_key.in_([sa.cast(sa.literal(key), pg.JSONB) for key in chunk]),
        ))
        out.update({
            row_key_json(key, pk): _Removal(at, bool(hidden)) for key, at, hidden in rows
        })
    return out


async def evidence_standing(
    source: AsyncConnection, target: AsyncConnection, unit: str, cited: Mapping[str, str],
    changes: ProductionChanges,
) -> dict[str, Standing]:
    """Judge each cited id, given the table its registry entry names."""
    by_table: dict[str, list[str]] = defaultdict(list)
    for graph_id, name in cited.items():
        by_table[name].append(graph_id)
    out: dict[str, Standing] = {}
    # A tombstone from before tables were recorded names none.
    out.update(dict.fromkeys(by_table.pop("", ()), "expired"))
    for name, ids in sorted(by_table.items()):
        held = await _readable(target, unit, METADATA.tables[name], sorted(ids), changes)
        members = await _members(source, unit, ids) if name == "graph_exchange" else {}
        for graph_id in ids:
            known = changes.standing.get((unit, graph_id))
            if name == "graph_exchange":
                known = _exchange_standing(
                    [changes.standing.get((unit, m)) for m in members.get(graph_id, ())],
                    readable=held.get(graph_id),
                )
            if known is not None:
                out[graph_id] = known
            elif graph_id in held:
                out[graph_id] = "readable" if held[graph_id] else "withdrawn"
            else:
                # The finished copy had already let an item go, or an aggregate was built again.
                out[graph_id] = "replaced" if name in AGGREGATE_FAMILIES else "expired"
    gone = {graph_id for graph_id, found in out.items() if found in ("expired", "replaced")}
    withdrawn = {graph_id for _, graph_id in await _revoked(target, {(unit, ref) for ref in gone})}
    for name, ids in sorted(by_table.items()):
        left = sorted(gone.intersection(ids) - withdrawn)
        if name == MEDIA_ITEM.name:
            withdrawn |= await _revoked_media(source, target, unit, left)
        elif name in AGGREGATE_FAMILIES and _has_key(METADATA.tables[name]):
            withdrawn |= await _revoked_aggregates(source, target, unit, name, left)
    out.update(dict.fromkeys(withdrawn, "withdrawn"))
    return out


async def _revoked(target: AsyncConnection, keys: Iterable[Key]) -> set[Key]:
    """Which ids, held or gone, a hide or a forget request in the result names."""
    out: set[Key] = set()
    for chunk in chunks(sorted(keys), _CHUNK):
        asked = sa.func.unnest(
            sa.literal([unit for unit, _ in chunk], pg.ARRAY(sa.Text)),
            sa.literal([graph_id for _, graph_id in chunk], pg.ARRAY(sa.Text)),
        ).table_valued("unit", "graph_id").render_derived()
        out.update((unit, graph_id) for unit, graph_id in await target.execute(
            sa.select(asked.c.unit, asked.c.graph_id).where(
                sa.func.nora_graph_revoked(asked.c.unit, asked.c.graph_id),
            ),
        ))
    return out


async def _revoked_media(
    source: AsyncConnection, target: AsyncConnection, unit: str, gone: Sequence[str],
) -> set[str]:
    """The missing media whose bytes were withdrawn, perhaps with another message."""
    c = MEDIA_ITEM.c
    out: set[str] = set()
    for chunk in chunks(gone, _CHUNK):
        digests = dict((await source.execute(sa.select(c.graph_id, c.sha256).where(
            c.unit == unit, c.graph_id.in_(chunk),
        ))).tuples().all())
        asked = sa.func.unnest(
            sa.literal(sorted(set(digests.values())), pg.ARRAY(sa.Text)),
        ).column_valued("sha256")
        revoked = set(await target.scalars(
            sa.select(asked).where(sa.func.nora_media_revoked(unit, asked)),
        ))
        out.update(graph_id for graph_id, digest in digests.items() if digest in revoked)
    return out


async def _revoked_aggregates(
    source: AsyncConnection, target: AsyncConnection, unit: str, name: str, gone: Sequence[str],
) -> set[str]:
    """The missing aggregates that either side marks as built from withdrawn input."""
    table = METADATA.tables[name]
    c, key = table.c, aggregate_key(table.c)
    out: set[str] = set()
    for chunk in chunks(gone, _CHUNK):
        rows = (await source.execute(sa.select(
            c.graph_id, key, aggregate_unavailable(table),
        ).where(c.unit == unit, c.graph_id.in_(chunk)))).tuples().all()
        asked = sa.func.unnest(
            sa.literal(sorted(native for _, native, _ in rows), pg.ARRAY(sa.Text)),
        ).column_valued("native")
        # A row that holds the key now is another one, so the mark isn't about the missing row.
        marked = set(await target.scalars(sa.select(asked).where(
            sa.func.nora_aggregate_unavailable(unit, name, asked), ~sa.exists().where(key == asked),
        )))
        out.update(graph_id for graph_id, native, unavailable in rows
                   if unavailable or native in marked)
    return out


def _has_key(table: sa.Table) -> bool:
    return "id" in table.c or {"subject_id", "place_id"} <= set(table.c.keys())


def _exchange_standing(
    members: Sequence[Standing | None], *, readable: bool | None,
) -> Standing | None:
    """An exchange leaves with any message withdrawn from it, also where a new one took its id."""
    if "withdrawn" in members:
        return "withdrawn"
    if readable is None and "expired" in members:
        return "expired"
    return None


async def _members(
    source: AsyncConnection, unit: str, ids: Sequence[str],
) -> dict[str, Sequence[str]]:
    e = GRAPH_EXCHANGE.c
    out: dict[str, Sequence[str]] = {}
    for chunk in chunks(ids, _CHUNK):
        rows = await source.execute(
            sa.select(e.graph_id, e.members).where(e.unit == unit, e.graph_id.in_(chunk)),
        )
        out.update({row.graph_id: row.members for row in rows})
    return out


async def _readable(
    target: AsyncConnection, unit: str, table: sa.Table, ids: Sequence[str],
    changes: ProductionChanges,
) -> dict[str, bool]:
    """Map each id production still holds to whether a read may show it."""
    c = table.c
    readable = sa.and_(c.state == "live", visible_to_reads(table))
    if table.name in DERIVED_SUPPORT_SOURCES:
        readable = sa.and_(readable, ~derived_revoked(table.name))
    elif table.name in AGGREGATE_FAMILIES and _has_key(table):
        readable = sa.and_(readable, ~aggregate_unavailable(table))
    out: dict[str, bool] = {}
    for chunk in chunks(ids, _CHUNK):
        rows = (await target.execute(sa.select(
            c.graph_id, readable.label("readable"), *(c[key] for key in _POST if key in c),
        ).where(
            c.unit == unit, c.graph_id.in_(chunk), c.state != "tombstoned",
        ))).mappings()
        out.update({
            row["graph_id"]: bool(row["readable"]) and not _of_withdrawn_post(row, changes)
            for row in rows
        })
    return out


async def record_expired_coverage(target: AsyncConnection, changes: ProductionChanges) -> int:
    """Record the span of what expired, as the running Nora does when it prunes."""
    rows = [
        {"unit": unit, "source": source, "identity": identity, "from": first, "to": last}
        for (unit, source, identity), (first, last) in sorted(
            changes.expired.items(), key=lambda item: tuple(part or "" for part in item[0]),
        )
    ]
    for chunk in chunks(rows, _CHUNK):
        await target.execute(sa.insert(EXPIRED_COVERAGE), chunk)
    return len(rows)
