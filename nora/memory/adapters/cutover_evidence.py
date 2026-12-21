"""Find what production did, since the finished copy, to the evidence the imported graph cites.

The original items of both databases are compared row by row, because production may have removed a
message without a trace. What was made from them is judged by a trace in the finished copy: its
withdrawn items go into a forget request there, and the running rules mark what came from them.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.social_stream import HIDING_STATES
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.cognitive_graph_schema import (
    EXPIRED_COVERAGE,
    FORGET_REQUEST,
    GRAPH_EXCHANGE,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.history import CAPTURE_SETTING
from nora.infra.sql.item_registration import item_graph_id
from nora.infra.sql.schema import (
    MESSAGE_DELETE,
    METADATA,
    PLATFORM_OBJECT_STATE,
    PLATFORM_OBSERVATION,
    PRESENCE_FIXES,
    ROW_HISTORY,
    SOCIAL_ITEM_STATE,
    SOURCE_HEALTH,
)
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
#: The original items, messages first, because their edits and reactions follow them.
_COMPARED = ("messages", *(t for t in BACKFILL_ITEM_SOURCES if t != "messages"))


@dataclass(slots=True)
class ProductionChanges:
    """The standing of every item production no longer holds as the finished copy does."""

    standing: dict[Key, Standing] = field(default_factory=dict)
    listed: set[ListedItem] = field(default_factory=set)
    expired: dict[tuple[str, str, str | None], Span] = field(default_factory=dict)
    #: Posts taken down or hidden, by network and item id.
    withdrawn_posts: frozenset[Key] = frozenset()
    #: Messages someone deleted, by id.
    unsent: frozenset[int] = frozenset()
    #: The standing of each compared message, by id, for its edits and reactions.
    messages: dict[int, Standing] = field(default_factory=dict)

    def add_expired(self, source: str, row: Mapping[str, Any]) -> None:
        at = row["occurred_at"] or row["asserted_at"]
        for identity in row["identities"] or (None,):
            key = row["unit"], source, identity
            first, last = self.expired.get(key, (at, at))
            self.expired[key] = min(first, at), max(last, at)


async def compare_items(
    source: AsyncConnection, target: AsyncConnection, *,
    stop: datetime, horizon_days: Mapping[str, int], translations: Mapping[Key, str],
    rulings: Rulings,
) -> ProductionChanges:
    """Compare every registered item of the finished copy with production's row of the same key.

    The design page says which rows count as withdrawn, expired or replaced. Any other is listed.
    """
    changes = ProductionChanges(
        withdrawn_posts=await _withdrawn_posts(target), unsent=await _unsent(target),
    )
    by_message = changes.messages
    unsent = changes.unsent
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
            # A forget request may name the copy's id or production's own copy of the row.
            forgotten = await _revoked(target, {
                *((row["unit"], row["graph_id"]) for row in batch),
                *((row["unit"], paired) for row in batch
                  if (paired := translations.get((row["unit"], row["graph_id"]))) is not None),
                *((there["unit"], there["graph_id"]) for there in held.values()
                  if there["unit"] is not None and there["graph_id"] is not None),
            })
            for row in batch:
                key = row["unit"], row["graph_id"]
                there = held.get(tuple(row[col] for col in pk))
                gone = removed.get(row_key_json(row, pk))
                parent = by_message.get(row["message_id"]) if touches else None
                withdrawn = (
                    (there is not None and there["hidden"]) or (gone is not None and gone.hidden)
                    or (name == "messages" and row["id"] in unsent)
                    or _of_withdrawn_post(row, changes) or key in forgotten
                    or (there is not None and (there["unit"], there["graph_id"]) in forgotten)
                    or (key[0], translations.get(key)) in forgotten
                )
                if key in translations and not withdrawn:
                    continue
                standing: Standing
                if withdrawn:
                    standing = "withdrawn"
                elif parent is not None:
                    standing = parent
                elif there is not None:
                    if (there["unit"], there["graph_id"]) == key:
                        continue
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
    await _pruned_in_copy(source, target, changes, translations)
    return changes


@dataclass(frozen=True, slots=True)
class _Gone:
    """An original a database no longer holds, as its history names it."""

    unit: str
    graph_id: str
    table: str
    key: Mapping[str, Any]
    message: int | None
    post: Key | None


async def _pruned_in_copy(
    source: AsyncConnection, target: AsyncConnection, changes: ProductionChanges,
    translations: Mapping[Key, str],
) -> None:
    """Withdraw the originals the copy pruned that either side hid, deleted, took down or forgot."""
    h = ROW_HISTORY.c
    query = sa.select(h.id.label("history_id"), h.table_name, h.row_key, *_GONE_FIELDS).where(
        h.op == "delete", h.table_name.in_(_COMPARED),
        h.image["unit"].astext.is_not(None), h.image["graph_id"].astext.is_not(None),
    ).order_by(h.id).limit(_CHUNK)
    last = 0
    while rows := (await source.execute(query.where(h.id > last))).mappings().all():
        last = rows[-1]["history_id"]
        gone = {
            item.graph_id: item for item in map(_gone, rows)
            if (item.unit, item.graph_id) not in changes.standing
            and (item.unit, item.graph_id) not in translations
        }
        for graph_id in await _withdrawn_gone(source, target, list(gone.values()), changes):
            changes.standing[gone[graph_id].unit, graph_id] = "withdrawn"


#: What a history image names of an original, beyond its key.
_GONE_FIELDS = tuple(
    ROW_HISTORY.c.image[key].astext.label(key)
    for key in ("unit", "graph_id", "id", "message_id", *_POST)
)


def _gone(row: Mapping[str, Any] | sa.RowMapping) -> _Gone:
    message = row["id"] if row["table_name"] == "messages" else row["message_id"]
    post = (row["network"], row["item_id"]) if row["item_id"] is not None else None
    return _Gone(
        row["unit"], row["graph_id"], row["table_name"], row["row_key"],
        int(message) if message is not None else None, post,
    )


async def _withdrawn_gone(
    source: AsyncConnection, target: AsyncConnection, gone: Sequence[_Gone],
    changes: ProductionChanges,
) -> set[str]:
    """Which gone originals were hidden, deleted, taken down or forgotten, on either side."""
    out = {
        item.graph_id for item in gone
        if (item.message is not None and item.message in changes.unsent)
        or (item.message is not None and changes.messages.get(item.message) == "withdrawn")
        or (item.post is not None and item.post in changes.withdrawn_posts)
    }
    # A forget request may name the item, or the message it belongs to.
    items = {(item.unit, item.graph_id) for item in gone}
    children: dict[Key, set[str]] = defaultdict(set)
    for item in gone:
        if item.message is not None and item.table != "messages":
            children[item.unit, item_graph_id("messages", (item.message,), item.unit)].add(
                item.graph_id,
            )
    for named in await _revoked(target, items | set(children)):
        if named in items:
            out.add(named[1])
        out.update(children.get(named, ()))
    asked: dict[tuple[str, str], set[str]] = defaultdict(set)
    for item in gone:
        asked[item.table, row_key_json(item.key, tuple(item.key))].add(item.graph_id)
        if item.message is not None:
            asked["messages", row_key_json({"id": item.message}, ("id",))].add(item.graph_id)
    by_table: dict[str, list[str]] = defaultdict(list)
    for name, key in asked:
        by_table[name].append(key)
    h = ROW_HISTORY.c
    for conn in (source, target):
        for name, keys in sorted(by_table.items()):
            for chunk in chunks(sorted(keys), _CHUNK):
                found = await conn.scalars(sa.select(h.row_key).distinct().where(
                    h.table_name == name,
                    h.row_key.in_([sa.cast(sa.literal(key), pg.JSONB) for key in chunk]),
                    sa.or_(
                        sa.func.coalesce(h.image["state"].astext == "hidden", sa.false()),
                        h.image["hidden_at"].astext.is_not(None),
                    ),
                ))
                for key in found:
                    out.update(asked.get((name, row_key_json(key, tuple(key))), ()))
    return out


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


#: Items made from other items: the trace in the finished copy judges them, never their absence.
_DERIVED = frozenset({MEDIA_ITEM.name, GRAPH_EXCHANGE.name, *AGGREGATE_FAMILIES})
#: Derived evidence production's own marks also speak for. An exchange isn't asked there: it
#: counts a member that merely expired as revoked, and the trace carries what production withdrew.
_PRODUCTION_ASKS = frozenset({MEDIA_ITEM.name, *AGGREGATE_FAMILIES}) - {GRAPH_EXCHANGE.name}
_TRACE_AUTHOR = "cutover-trace"


async def withdraw_in_copy(source: AsyncConnection, changes: ProductionChanges) -> int:
    """File one forget request per unit for its withdrawn items, inside the caller's transaction.

    The running rules then mark what came from them: media by its bytes, an exchange by its
    members, a rollup by its rooms and time. The caller rolls the transaction back.
    """
    by_unit: dict[str, list[str]] = defaultdict(list)
    for (unit, graph_id), standing in changes.standing.items():
        if standing == "withdrawn":
            by_unit[unit].append(graph_id)
    # The rules that mark derived rows stand still while history is off.
    await source.execute(sa.select(sa.func.set_config(CAPTURE_SETTING, "on", True)))
    for unit, targets in sorted(by_unit.items()):
        graph_id = f"cutover-trace:{unit}"
        await source.execute(sa.insert(REGISTRY).values(
            id=graph_id, unit=unit, kind="item", table_name=FORGET_REQUEST.name,
        ))
        await source.execute(sa.insert(FORGET_REQUEST).values(
            graph_id=graph_id, unit=unit, kind="item", basis="observed", writer=_TRACE_AUTHOR,
            author=_TRACE_AUTHOR, targets=sorted(targets), delete_now=False,
        ))
    return len(by_unit)


async def evidence_standing(
    source: AsyncConnection, target: AsyncConnection, unit: str, cited: Mapping[str, str],
    changes: ProductionChanges, rulings: Rulings,
) -> dict[str, Standing]:
    """Judge each cited id: an original in production, derived evidence in the traced copy.

    `source` must hold the forget requests of `withdraw_in_copy`.
    """
    by_table: dict[str, list[str]] = defaultdict(list)
    for graph_id, name in cited.items():
        by_table[name].append(graph_id)
    out: dict[str, Standing] = {}
    # A tombstone from before tables were recorded names none.
    out.update(dict.fromkeys(by_table.pop("", ()), "expired"))
    for name, ids in sorted(by_table.items()):
        table = METADATA.tables[name]
        derived = name in _DERIVED
        held = await _readable(source if derived else target, unit, table, sorted(ids), changes)
        images = await _images(source, unit, table, sorted(ids)) if derived else {}
        marked = await _marked(source, unit, name, images) if derived else set()
        if table is PLATFORM_OBJECT_STATE:
            marked |= await _folded_withdrawn(source, unit, ids, changes)
        if name in _PRODUCTION_ASKS:
            marked |= await _marked(target, unit, name, images) - await _key_moved(
                target, unit, table, images,
            )
        for graph_id in ids:
            known = None if derived else changes.standing.get((unit, graph_id))
            if known is not None:
                out[graph_id] = known
            elif graph_id in marked:
                out[graph_id] = "withdrawn"
            elif graph_id in held:
                out[graph_id] = "readable" if held[graph_id] else "withdrawn"
            elif not derived or (
                graph_id in images and name in (MEDIA_ITEM.name, GRAPH_EXCHANGE.name)
            ):
                # The finished copy let it go, and the trace finds nothing withdrawn in it.
                out[graph_id] = "expired"
            else:
                # Nothing left in the copy says what this was made from.
                item = ListedItem("lost_row", unit, graph_id)
                changes.listed.add(item)
                out[graph_id] = "expired" if rulings.verdicts.get(item) == "expired" else (
                    "withdrawn"
                )
    # An original both sides let go is judged by its history: it may have been hidden first.
    for name, ids in sorted(by_table.items()):
        if name not in _DERIVED:
            gone_ids = sorted(graph_id for graph_id in ids if out.get(graph_id) == "expired")
            hidden, unknown = await _hidden_before_it_went(
                source, target, unit, METADATA.tables[name], gone_ids, changes,
            )
            out.update(dict.fromkeys(hidden, "withdrawn"))
            for graph_id in unknown:
                # No history on either side says what it was.
                item = ListedItem("lost_row", unit, graph_id)
                changes.listed.add(item)
                out[graph_id] = "expired" if rulings.verdicts.get(item) == "expired" else (
                    "withdrawn"
                )
    # A hide or a forget request on the cited id itself, on either side, wins over any finding.
    asked = {(unit, graph_id) for graph_id, found in out.items() if found != "withdrawn"}
    revoked = await _revoked(source, asked) | await _revoked(target, asked)
    out.update(dict.fromkeys((graph_id for _, graph_id in revoked), "withdrawn"))
    return out


async def _hidden_before_it_went(
    source: AsyncConnection, target: AsyncConnection, unit: str, table: sa.Table,
    ids: Sequence[str], changes: ProductionChanges,
) -> tuple[set[str], set[str]]:
    """Which originals neither side holds were hidden or taken down, and which no history names."""
    if not ids:
        return set(), set()
    h = ROW_HISTORY.c
    gone: dict[str, _Gone] = {}
    for conn in (source, target):
        for chunk in chunks(ids, _CHUNK):
            rows = (await conn.execute(sa.select(h.table_name, h.row_key, *_GONE_FIELDS).where(
                h.table_name == table.name, h.image["unit"].astext == unit,
                h.image["graph_id"].astext.in_(chunk),
            ).order_by(h.recorded_at.desc(), h.id.desc()))).mappings()
            for row in rows:
                gone.setdefault(row["graph_id"], _gone(row))
    withdrawn = await _withdrawn_gone(source, target, list(gone.values()), changes)
    return withdrawn, set(ids) - set(gone)


async def _revoked(conn: AsyncConnection, keys: Iterable[Key]) -> set[Key]:
    """Which ids, held or gone, a hide or a forget request in that database names."""
    out: set[Key] = set()
    for chunk in chunks(sorted(keys), _CHUNK):
        asked = sa.func.unnest(
            sa.literal([unit for unit, _ in chunk], pg.ARRAY(sa.Text)),
            sa.literal([graph_id for _, graph_id in chunk], pg.ARRAY(sa.Text)),
        ).table_valued("unit", "graph_id").render_derived()
        out.update((unit, graph_id) for unit, graph_id in await conn.execute(
            sa.select(asked.c.unit, asked.c.graph_id).where(
                sa.func.nora_graph_revoked(asked.c.unit, asked.c.graph_id),
            ),
        ))
    return out


#: The fields of a derived row that say what it was made from.
_ORIGIN_FIELDS = ("sha256", "members", "id", "subject_id", "place_id")


async def _images(
    source: AsyncConnection, unit: str, table: sa.Table, ids: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """What each derived row was made from: its row in the finished copy, else its last history."""
    c, h = table.c, ROW_HISTORY.c
    fields = [c[key] for key in _ORIGIN_FIELDS if key in c]
    out: dict[str, dict[str, Any]] = {}
    if table is GRAPH_EXCHANGE:
        return await _every_member(source, unit, ids)
    for chunk in chunks(ids, _CHUNK):
        for row in (await source.execute(sa.select(c.graph_id, *fields).where(
            c.unit == unit, c.graph_id.in_(chunk),
        ))).mappings():
            out[row["graph_id"]] = {key: row[key] for key in _ORIGIN_FIELDS if key in row}
        missing = [graph_id for graph_id in chunk if graph_id not in out]
        if not missing:
            continue
        rows = await source.execute(sa.select(
            h.image["graph_id"].astext, *(h.image[key] for key in _ORIGIN_FIELDS),
        ).where(
            h.table_name == table.name, h.image["unit"].astext == unit,
            h.image["graph_id"].astext.in_(missing),
        ).order_by(h.recorded_at.desc(), h.id.desc()))
        for graph_id, *values in rows:
            out.setdefault(graph_id, {
                key: value for key, value in zip(_ORIGIN_FIELDS, values, strict=True)
                if value is not None
            })
    return out


#: What folds platform observations into one object's state (an observation's kind is its
#: state's).
_FOLD = ("platform", "account_key", "conversation_id", "thread", "source_kind", "object_ref")


async def _fold_keys(
    source: AsyncConnection, table: sa.Table, unit: str, ids: Sequence[str],
) -> set[tuple[Any, ...]]:
    """The fold keys of rows held or recorded in history, with their graph ids."""
    c, h = table.c, ROW_HISTORY.c
    out: set[tuple[Any, ...]] = set()
    for chunk in chunks(ids, _CHUNK):
        for row in await source.execute(sa.select(c.graph_id, *(c[key] for key in _FOLD)).where(
            c.unit == unit, c.graph_id.in_(chunk),
        )):
            out.add(tuple(row))
        for row in await source.execute(sa.select(
            h.image["graph_id"].astext, *(h.image[key].astext for key in _FOLD),
        ).where(
            h.table_name == table.name, h.image["unit"].astext == unit,
            h.image["graph_id"].astext.in_(chunk),
        )):
            out.add(tuple(row))
    return out


async def _folded_withdrawn(
    source: AsyncConnection, unit: str, ids: Sequence[str], changes: ProductionChanges,
) -> set[str]:
    """The object states, held or let go, that folded a withdrawn observation."""
    withdrawn = sorted(
        graph_id for (owner, graph_id), standing in changes.standing.items()
        if owner == unit and standing == "withdrawn"
    )
    if not withdrawn:
        return set()
    folds = {key[1:] for key in await _fold_keys(source, PLATFORM_OBSERVATION, unit, withdrawn)}
    return {
        key[0] for key in await _fold_keys(source, PLATFORM_OBJECT_STATE, unit, ids)
        if key[1:] in folds
    }


async def _every_member(
    source: AsyncConnection, unit: str, ids: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """Every message an exchange ever held: retiring or folding one again drops members."""
    e, h = GRAPH_EXCHANGE.c, ROW_HISTORY.c
    members: dict[str, set[str]] = defaultdict(set)
    for chunk in chunks(ids, _CHUNK):
        for graph_id, held in await source.execute(sa.select(e.graph_id, e.members).where(
            e.unit == unit, e.graph_id.in_(chunk),
        )):
            members[graph_id].update(held or ())
        for graph_id, held in await source.execute(sa.select(
            h.image["graph_id"].astext, h.image["members"],
        ).where(
            h.table_name == GRAPH_EXCHANGE.name, h.image["unit"].astext == unit,
            h.image["graph_id"].astext.in_(chunk),
        )):
            members[graph_id].update(held or ())
    return {graph_id: {"members": sorted(refs)} for graph_id, refs in members.items() if refs}


_ASKED = "SELECT e.key FROM jsonb_each(CAST(:asked AS jsonb)) AS e WHERE "
_ASK_MEDIA = sa.text(_ASKED + "nora_media_revoked(:unit, e.value->>'sha256')")
_ASK_EXCHANGE = sa.text(_ASKED + "nora_exchange_revoked(:unit, e.value->'members')")
_ASK_AGGREGATE = sa.text(
    _ASKED + "nora_aggregate_unavailable(:unit, :family, CASE WHEN e.value ? 'id' "
    "THEN e.value->>'id' ELSE jsonb_build_array(e.value->'subject_id', "
    "e.value->'place_id')::text END)",
)


async def _marked(
    conn: AsyncConnection, unit: str, name: str, images: Mapping[str, Mapping[str, Any]],
) -> set[str]:
    """Which derived rows that database's rules mark: bytes, members, or an aggregate's key."""
    if name == MEDIA_ITEM.name:
        ask = _ASK_MEDIA
    elif name == GRAPH_EXCHANGE.name:
        ask = _ASK_EXCHANGE
    elif _has_key(METADATA.tables[name]):
        ask = _ASK_AGGREGATE
    else:
        return set()
    out: set[str] = set()
    for chunk in chunks(sorted(images), _CHUNK):
        asked = json.dumps({graph_id: images[graph_id] for graph_id in chunk}, default=str)
        out.update(await conn.scalars(ask, {"unit": unit, "family": name, "asked": asked}))
    return out


async def _key_moved(
    target: AsyncConnection, unit: str, table: sa.Table, images: Mapping[str, Mapping[str, Any]],
) -> set[str]:
    """The aggregates whose key production gave to another row, so its mark is about that one."""
    c = table.c
    names = ("id",) if "id" in c else ("subject_id", "place_id")
    if not set(names) <= set(c.keys()):
        return set()
    keys = [c[name] for name in names]
    wanted = {tuple(image.get(name) for name in names): graph_id
              for graph_id, image in images.items()}
    out: set[str] = set()
    for chunk in chunks(sorted(wanted, key=str), _CHUNK):
        where = keys[0].in_([key[0] for key in chunk]) if len(keys) == 1 else (
            sa.tuple_(*keys).in_(chunk)
        )
        for *key, graph_id in await target.execute(
            sa.select(*keys, c.graph_id).where(c.unit == unit, where),
        ):
            if (cited := wanted.get(tuple(key))) is not None and cited != graph_id:
                out.add(cited)
    return out


def _has_key(table: sa.Table) -> bool:
    return "id" in table.c or {"subject_id", "place_id"} <= set(table.c.keys())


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


async def collect_pruned_readings(
    source: AsyncConnection, target: AsyncConnection, changes: ProductionChanges,
) -> None:
    """Add the span of each source reading and location fix production pruned since the copy.

    Neither is graph evidence, so nothing else follows from them. A row counts as pruned when
    production holds no row with its id and time, because both sides number new rows alike.
    """
    for table, when, unit_of in (
        (SOURCE_HEALTH, SOURCE_HEALTH.c.at_ms, lambda row: [(u, None) for u in row["units"] or ()]),
        (PRESENCE_FIXES, PRESENCE_FIXES.c.ts, lambda row: (
            [(row["unit"], row["person_id"])] if row["unit"] is not None else []
        )),
    ):
        c = table.c
        columns = [c.id, when, *(c[key] for key in ("units", "unit", "person_id") if key in c)]
        async for batch in keyset_batches(source, table, columns=columns):
            held: set[tuple[int, int]] = set()
            for chunk in chunks([row["id"] for row in batch], _CHUNK):
                held.update((await target.execute(
                    sa.select(c.id, when).where(c.id.in_(chunk)),
                )).tuples())
            for row in batch:
                if (row["id"], row[when.key]) in held:
                    continue
                at = _from_millis(row[when.key])
                for unit, identity in unit_of(row):
                    key = unit, table.name, identity
                    first, last = changes.expired.get(key, (at, at))
                    changes.expired[key] = min(first, at), max(last, at)


def _from_millis(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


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
