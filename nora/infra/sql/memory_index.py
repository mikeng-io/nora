"""Project retained sources for explicit replay, recovery and offline rebuilds.
Savepoints isolate projection failures from source writes. Queue failures by
exception class because driver messages can expose bodies. Keep identities on
edges and raw coordinates out of searchable text."""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NamedTuple

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.character_card import format_line
from nora.domain.culture import split_culture_key
from nora.domain.media import blobs_from_media_json
from nora.domain.media_join import shas_in
from nora.domain.memory_index import (
    ATTACHMENT_KINDS,
    HUB_KINDS,
    ProjectionOutcome,
    social_label,
)
from nora.domain.models import parse_mentions_json
from nora.domain.rollup import days_touched, episode_key, iso, local_date, room_key
from nora.domain.social_stream import HIDING_STATES
from nora.infra.sql.embed_schedule import EMBED_MAX_ATTEMPTS as EMBED_MAX_ATTEMPTS
from nora.infra.sql.embed_schedule import embed_due, failed_attempts
from nora.infra.sql.schema import (
    CULTURE,
    CULTURE_REVISION,
    EMBEDDING_DIMENSIONS,
    EVENT_REVISION,
    EVENT_RSVPS,
    EVENTS,
    LESSON,
    LESSON_REVISION,
    MEDIA_OBJECTS,
    MEMO,
    MEMO_REVISION,
    MEMORY_EDGE,
    MEMORY_INDEX_STATE,
    MEMORY_NODE,
    MEMORY_NODE_EMBEDDABLE,
    MEMORY_PROJECTION_QUEUE,
    MESSAGE_EDIT,
    MESSAGES,
    NOTE,
    NOTE_REVISION,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    PROFILE_LINE,
    ROLLUP_BUILD,
    ROLLUP_DAYBOOK,
    ROLLUP_OUTING,
    SOCIAL_ITEM,
    SOCIAL_ITEM_STATE,
)
from nora.infra.sql.social_item_writes import current_place
from nora.infra.sql.tag_traces import body_turn_lineage

__all__ = [
    "EMBED_MAX_ATTEMPTS",
    "INDEXED_WRITES",
    "REBUILD_LOCK_KEY",
    "EmbedCounts",
    "Embeddable",
    "IndexImage",
    "IndexStatus",
    "RebuildRefusedError",
    "RebuildReport",
    "adopt_worker_state",
    "apply_index_image",
    "clear_embeddings",
    "drain_queue",
    "drop",
    "embed_counts",
    "embed_failed",
    "embed_pick",
    "embed_store",
    "image_digest",
    "index_image",
    "index_status",
    "media_types",
    "project",
    "project_episodes",
    "rebuild",
    "reproject_episodes",
    "reproject_media",
    "social_source_id",
    "story_frame_embedded",
]


log = logging.getLogger("nora.infra.sql.memory_index")

# Map mutations to the affected node kind because edits and media readings can change
# another table's projection.
INDEXED_WRITES: dict[str, str] = {
    "messages": "message",
    "message_edit": "message",
    "media_objects": "media",
    "note": "note",
    "note_revision": "note",
    "memo": "memo",
    "memo_revision": "memo",
    "lesson": "lesson",
    "lesson_revision": "lesson",
    "events": "event",
    "event_revision": "event",
    "event_rsvps": "event",
    "culture": "character",
    "culture_revision": "character",
    "rollup_outing": "outing",
    "presence_stays": "stay",
    "presence_trips": "trip",
    # The build pointer: switching it changes which build's outings, stays
    # and trips have nodes (all three kinds).
    "rollup_build": "outing",
    # A social item, its gone-or-hidden state, and a perception landing (the
    # reading it wrote is in `media_objects`, reprojected there as well).
    "social_item": "social",
    "social_item_state": "social",
    "social_perception": "social",
    # A Profile line (45 §1), projected by the store's write paths.
    "profile_line": "profile_line",
}

_METRIC = "nora_memory_projection_total"


async def project(
    conn: AsyncConnection, kind: str, source_id: str | int, *,
    metrics: Any = None, strict: bool = False,
) -> None:
    """Upsert `kind`'s node for `source_id` and its column edges, or drop
    them when the source is hidden or gone. A message brings its attachments
    with it, so an attachment is never projected on its own."""
    sid = str(source_id)
    await _guarded(conn, kind, [sid], lambda: _PROJECTORS[kind](conn, sid), metrics, strict=strict)


async def reproject_media(
    conn: AsyncConnection, sha256: str, *, metrics: Any = None,
) -> None:
    """Copy the reading of `sha256` into every attachment of those bytes. A
    reading that lands before its message is ingested is copied by that
    message's own `project` instead; this is the reading landing after."""
    await _guarded(conn, "media", [sha256], lambda: _reproject_media(conn, sha256), metrics)


async def drop(
    conn: AsyncConnection, kind: str, ids: Iterable[str | int], *,
    metrics: Any = None, strict: bool = False,
) -> None:
    """Remove `kind`'s nodes for `ids` and the edges they own (`_delete`); a
    message takes its attachments with it."""
    # ponytail: deletion custody follows the rows while the legacy tables hold
    # them; the tables layer removes this last deliberate legacy consumer.
    sids = [str(i) for i in ids]
    if not sids:
        return
    await _guarded(conn, kind, sids, lambda: _drop(conn, kind, sids), metrics, strict=strict)


async def _guarded(
    conn: AsyncConnection, kind: str, source_ids: list[str],
    work: Callable[[], Awaitable[None]], metrics: Any, *, strict: bool = False,
) -> None:
    """Apply a projection in a savepoint, clearing its queue entry on success."""
    from nora.infra.sql.graph_projection import context
    graph_context = context(conn)
    if metrics is None and graph_context is not None:
        metrics = graph_context.metrics
    outcome: ProjectionOutcome = "ok"
    try:
        async with conn.begin_nested():
            await work()
            from nora.infra.sql.graph_projection import project_rollups, project_source
            for source_id in source_ids:
                await project_source(conn, kind, source_id)
            if kind in ("outing", "stay", "trip"):
                await project_rollups(conn)
            await conn.execute(sa.delete(MEMORY_PROJECTION_QUEUE).where(
                MEMORY_PROJECTION_QUEUE.c.kind == kind,
                _among(MEMORY_PROJECTION_QUEUE.c.source_id, source_ids),
            ))
    except Exception as exc:
        if strict:
            raise
        log.warning(
            "memory projection failed (%s, %s); queued for the next pass",
            kind, type(exc).__name__,
        )
        outcome = await _queue(conn, kind, source_ids, type(exc).__name__)
    if metrics is not None:
        metrics.inc(_METRIC, kind=kind, outcome=outcome)


async def _queue(
    conn: AsyncConnection, kind: str, source_ids: list[str], error: str,
) -> ProjectionOutcome:
    """Queue by source, using a digest to retry all attachments sharing the bytes."""
    ids = list(dict.fromkeys(source_ids))
    # One array over unnest: a VALUES row per id passes asyncpg's 32,767 at ~10,900 ids.
    stmt = pg_insert(MEMORY_PROJECTION_QUEUE).from_select(
        ["kind", "source_id", "last_error"],
        sa.select(
            sa.literal(kind, sa.Text),
            sa.func.unnest(sa.bindparam("ids", ids, type_=pg.ARRAY(sa.Text))),
            sa.literal(error, sa.Text),
        ),
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[MEMORY_PROJECTION_QUEUE.c.kind, MEMORY_PROJECTION_QUEUE.c.source_id],
        set_={
            "attempts": MEMORY_PROJECTION_QUEUE.c.attempts + 1,
            "last_error": stmt.excluded.last_error,
        },
    )
    try:
        async with conn.begin_nested():
            await conn.execute(stmt)
    except Exception as exc:  # noqa: BLE001 — counted `lost`; the store write stands
        log.warning(
            "memory projection queue write failed (%s, %s); only a rebuild finds it",
            kind, type(exc).__name__,
        )
        return "lost"
    return "queued"


# --- messages and their attachments ------------------------------------------


def _attachment_id(message_id: str, sha256: str) -> str:
    """Scope each digest to its message because identical bytes can have different audiences."""
    return f"{message_id}:{sha256}"


def _reading(title: str, description: str, content: str) -> str:
    """Combine the three media reading fields in display order for search."""
    return "\n".join(part for part in (title, description, content) if part)


async def _project_message(conn: AsyncConnection, source_id: str) -> None:
    # Newest edit BY ARRIVAL (`id`), `nora.infra.sql.record_store._latest_edit`'s
    # rule: the last edit written is the current text.
    latest = (
        sa.select(MESSAGE_EDIT.c.id, MESSAGE_EDIT.c.body,
                  MESSAGE_EDIT.c.mention_persons_json)
        .where(MESSAGE_EDIT.c.message_id == MESSAGES.c.id)
        .order_by(MESSAGE_EDIT.c.id.desc())
        .limit(1)
        .lateral("latest_edit")
    )
    row = (await conn.execute(
        sa.select(
            MESSAGES.c.platform, MESSAGES.c.conversation_id, MESSAGES.c.ts,
            MESSAGES.c.body, MESSAGES.c.is_nora, MESSAGES.c.person_id,
            MESSAGES.c.media_json, MESSAGES.c.hidden_at,
            MESSAGES.c.mention_persons_json,
            latest.c.id.label("edit_id"), latest.c.body.label("edit_body"),
            latest.c.mention_persons_json.label("edit_mention_persons_json"),
        )
        .select_from(MESSAGES.outerjoin(latest, sa.true()))
        .where(MESSAGES.c.id == int(source_id))
    )).first()
    if row is None or row.hidden_at is not None:
        # Gone (pruned) or deleted on the platform: never a hit again (15
        # «Three rules»). Nothing derived from it is withdrawn.
        await _drop(conn, "message", [source_id])
        return
    room = room_key(row.platform, row.conversation_id)
    text = (row.edit_body if row.edit_id is not None else row.body) or ""
    # Her own words are authored by Nora; a human row by the person
    # the roster resolved, once it has (`set_person_id` re-projects).
    author: tuple[str, str, str] | None = None
    if row.is_nora:
        author = ("nora", "nora", "messages.is_nora")
    elif row.person_id:
        author = ("person", row.person_id, "messages.person_id")

    await _upsert_node(
        conn, kind="message", source_id=source_id, origin_room=room,
        text=text, at_ms=row.ts,
    )
    await _hub(conn, "room", room, origin_room=room)
    edges = [("message", source_id, "in_room", "room", room, "messages.conversation_id")]
    if author is not None:
        await _hub(conn, author[0], author[1])
        edges.append(("message", source_id, "authored_by", author[0], author[1], author[2]))

    # Derive mention edges only from IDs resolved at ingest. Prose names cannot prove identity.
    edit_mentions = row.edit_mention_persons_json if row.edit_id is not None else None
    mentions_raw = edit_mentions if edit_mentions is not None else row.mention_persons_json
    mentioned = parse_mentions_json(mentions_raw) or frozenset()
    for pid in sorted(mentioned - {row.person_id}):
        await _hub(conn, "person", pid)
        edges.append(
            ("message", source_id, "mentions", "person", pid,
             "messages.mention_persons_json"))

    shas = list(dict.fromkeys(shas_in(row.media_json)))
    wanted = {_attachment_id(source_id, sha): sha for sha in shas}
    held = set((await conn.execute(
        sa.select(MEMORY_EDGE.c.src_id).where(
            MEMORY_EDGE.c.rel == "attached_to",
            MEMORY_EDGE.c.dst_kind == "message", MEMORY_EDGE.c.dst_id == source_id,
        )
    )).scalars())
    await _delete(conn, "media", sorted(held - set(wanted)))
    readings: dict[str, str] = {}
    if shas:
        readings = {
            r.sha256: _reading(r.title, r.description, r.content)
            for r in await conn.execute(
                sa.select(
                    MEDIA_OBJECTS.c.sha256, MEDIA_OBJECTS.c.title,
                    MEDIA_OBJECTS.c.description, MEDIA_OBJECTS.c.content,
                ).where(MEDIA_OBJECTS.c.sha256.in_(shas))
            )
        }
    for att, sha in wanted.items():
        await _upsert_node(
            conn, kind="media", source_id=att, origin_room=room,
            text=readings.get(sha, ""), at_ms=row.ts, sha256=sha,
        )
        edges.append(("media", att, "attached_to", "message", source_id, "messages.media_json"))
        if author is not None:
            edges.append(("media", att, "shared_by", author[0], author[1], author[2]))

    # Outgoing edges are rewritten whole: a re-attributed message must not keep
    # the edge to nobody it had before. A `during` edge is the episode's, which
    # rewrites it when it is projected (S3), so an edit keeps it.
    ends: list[tuple[str, str]] = []
    for kind, ids in (("message", [source_id]), ("media", list(wanted))):
        if ids:
            ends += await _delete_edges(conn, sa.and_(
                MEMORY_EDGE.c.src_kind == kind, _among(MEMORY_EDGE.c.src_id, ids),
                MEMORY_EDGE.c.rel != "during",
            ))
    await _insert_edges(conn, edges)
    # A re-attributed message may have been its former author's last edge.
    await _drop_orphans(conn, ends)


async def _reproject_media(conn: AsyncConnection, sha256: str) -> None:
    row = (await conn.execute(
        sa.select(
            MEDIA_OBJECTS.c.title, MEDIA_OBJECTS.c.description, MEDIA_OBJECTS.c.content,
        ).where(MEDIA_OBJECTS.c.sha256 == sha256)
    )).first()
    text = "" if row is None else _reading(row.title, row.description, row.content)
    # A new reading clears a vector made from the old one and keeps one made
    # from the bytes (`_input_changed`). In an UPDATE the right-hand side
    # reads the row as it was, so the comparison is old text to new.
    await conn.execute(
        sa.update(MEMORY_NODE)
        .where(MEMORY_NODE.c.kind == "media", MEMORY_NODE.c.sha256 == sha256)
        .values(
            text=text, projected_at=sa.func.clock_timestamp(),
            **_cleared_when(_input_changed(text, MEMORY_NODE.c.sha256)),
        )
    )
    # A social item's text holds its media's readings, so each item holding
    # these bytes is projected again, its media with it.
    held = (await conn.execute(
        sa.select(MEMORY_NODE.c.source_id).where(
            MEMORY_NODE.c.kind == "social_media", MEMORY_NODE.c.sha256 == sha256,
        )
    )).scalars()
    for item in sorted({sid.rpartition(":")[0] for sid in held}):
        await _project_social(conn, item)


async def media_types(
    conn: AsyncConnection, attachments: Iterable[tuple[str, str]],
    social: Iterable[tuple[str, str]] = (),
) -> dict[str, str]:
    """Return recorded media types by source ID, using an empty string when the
    owning entry has gone."""
    wanted = dict(attachments)
    out: dict[str, str] = {}
    ids = sorted({int(sid.partition(":")[0]) for sid in wanted})
    if ids:
        held = {
            r.id: r.media_json
            for r in await conn.execute(
                sa.select(MESSAGES.c.id, MESSAGES.c.media_json).where(MESSAGES.c.id.in_(ids))
            )
        }
        for sid, sha in wanted.items():
            blobs = blobs_from_media_json(held.get(int(sid.partition(":")[0])))
            out[sid] = next((b.media_type for b in blobs if b.sha256 == sha), "")
    others = dict(social)
    if others:
        types = dict((await conn.execute(
            sa.select(MEDIA_OBJECTS.c.sha256, MEDIA_OBJECTS.c.media_type)
            .where(MEDIA_OBJECTS.c.sha256.in_(sorted(set(others.values()))))
        )).tuples().all())
        out.update({sid: types.get(sha, "") for sid, sha in others.items()})
    return out


# --- the social stream ---------------------------------------------------------


def social_source_id(network: str, item_id: str) -> str:
    """A social item's node id: its natural key, `(network, item_id)`. A
    network name holds no `:`, so the first one splits it back."""
    return f"{network}:{item_id}"


def _social_media_ids(item: str, shas: Iterable[str]) -> dict[str, str]:
    """Preserve item order and suffix each media ID with its digest."""
    return {_attachment_id(item, sha): sha for sha in dict.fromkeys(shas)}


def _hidden(i: Any) -> Any:
    """Whether the `social_item` row `i` has a `gone` or `hidden` state row."""
    st = SOCIAL_ITEM_STATE
    return sa.exists().where(
        st.c.network == i.c.network, st.c.item_id == i.c.item_id,
        st.c.source_state.in_(HIDING_STATES),
    )


async def _project_social(conn: AsyncConnection, source_id: str) -> None:
    network, _, item_id = source_id.partition(":")
    i = SOCIAL_ITEM
    row = (await conn.execute(
        sa.select(
            i.c.person, i.c.source_kind, i.c.taken_at, i.c.caption, i.c.media_ref,
            i.c.collab, current_place(i).label("location"), _hidden(i).label("stated"),
        ).where(i.c.network == network, i.c.item_id == item_id)
    )).first()
    if row is None or row.stated:
        # Gone, hidden or never recorded: never a hit (§2), like a hidden
        # message; both states hide, so any row of either is enough.
        await _drop(conn, "social", [source_id])
        return
    shas = [sha for sha in (row.media_ref or "").split(",") if sha]
    wanted = _social_media_ids(source_id, shas)
    readings: dict[str, str] = {}
    if wanted:
        readings = {
            r.sha256: _reading(r.title, r.description, r.content)
            for r in await conn.execute(
                sa.select(
                    MEDIA_OBJECTS.c.sha256, MEDIA_OBJECTS.c.title,
                    MEDIA_OBJECTS.c.description, MEDIA_OBJECTS.c.content,
                ).where(MEDIA_OBJECTS.c.sha256.in_(sorted(set(wanted.values()))))
            )
        }
    at_ms = int(row.taken_at.timestamp() * 1000)
    persons = [row.person]
    # Keep location on a separately gated node. Generated alt text can leak
    # places or handles, so exclude it along with tags and mentions.
    await _upsert_node(
        conn, kind="social", source_id=source_id, persons=persons, at_ms=at_ms,
        text=_text(
            social_label(network, row.source_kind, collab=row.collab), row.caption,
            *(readings.get(sha, "") for sha in wanted.values()),
        ),
    )
    held = set((await conn.execute(
        sa.select(MEMORY_EDGE.c.src_id).where(
            MEMORY_EDGE.c.rel == "attached_to", MEMORY_EDGE.c.src_kind == "social_media",
            MEMORY_EDGE.c.dst_kind == "social", MEMORY_EDGE.c.dst_id == source_id,
        )
    )).scalars())
    await _delete(conn, "social_media", sorted(held - set(wanted)))
    await _hub(conn, "person", row.person)
    edges: list[Edge] = [
        ("social", source_id, "authored_by", "person", row.person, "social_item.person"),
    ]
    location = (row.location or "").strip()
    if location:
        await _upsert_node(
            conn, kind="social_location", source_id=source_id, persons=persons,
            at_ms=at_ms, text=location,
        )
        edges.append((
            "social_location", source_id, "attached_to", "social", source_id,
            "social_item.location",
        ))
    else:
        await _delete(conn, "social_location", [source_id])
    for media, sha in wanted.items():
        await _upsert_node(
            conn, kind="social_media", source_id=media, persons=persons, at_ms=at_ms,
            text=readings.get(sha, ""), sha256=sha,
        )
        edges += [
            ("social_media", media, "attached_to", "social", source_id, "social_item.media_ref"),
            ("social_media", media, "shared_by", "person", row.person, "social_item.person"),
        ]
    ends: list[tuple[str, str]] = []
    for kind, ids in (
        ("social", [source_id]), ("social_media", list(wanted)),
        ("social_location", [source_id]),
    ):
        if ids:
            ends += await _delete_edges(conn, sa.and_(
                MEMORY_EDGE.c.src_kind == kind, _among(MEMORY_EDGE.c.src_id, ids),
            ))
    await _insert_edges(conn, edges)
    await _drop_orphans(conn, ends)


async def story_frame_embedded(
    conn: AsyncConnection, frames: Iterable[tuple[str, str]], *, model: str,
) -> set[tuple[str, str]]:
    """Require at least one projected medium and a current vector or terminal outcome for each.
    Without nodes, retain story bytes until the hard expiry limit."""
    by_id = {social_source_id(n, i): (n, i) for n, i in frames}
    if not by_id:
        return set()
    node, e = MEMORY_NODE.c, MEMORY_EDGE.c
    # Never NULL: `bool_and` skips a NULL, so a pending medium whose
    # `embed_error` is NULL would otherwise read as done.
    done = sa.or_(
        sa.and_(node.embedding.isnot(None), node.embedding_model.is_not_distinct_from(model)),
        sa.and_(
            node.embedding.is_(None),
            sa.or_(
                node.embed_attempts >= EMBED_MAX_ATTEMPTS,
                node.embed_error.is_not_distinct_from("empty"),
            ),
        ),
    )
    rows = await conn.execute(
        sa.select(e.dst_id)
        .select_from(MEMORY_EDGE.join(MEMORY_NODE, sa.and_(
            node.kind == e.src_kind, node.source_id == e.src_id,
        )))
        .where(
            e.rel == "attached_to", e.src_kind == "social_media", e.dst_kind == "social",
            _among(e.dst_id, sorted(by_id)),
        )
        .group_by(e.dst_id)
        .having(sa.func.bool_and(done))
    )
    return {by_id[sid] for sid in rows.scalars()}


# --- the Notebook ------------------------------------------------------------

#: The Rollup kinds that are episodes with nodes of their own.
_EPISODES = ("outing", "stay", "trip")
#: A cited Rollup key as a citations column stores it (`nora.domain.memo`).
_ROLLUP_CITATION = re.compile(r"rollup\((?P<kind>[a-z]+)\|(?P<key>[^()]+)\)")

Edge = tuple[str, str, str, str, str, str]

#: An event that will not happen, or was put out of the register, is history
#: rather than a plan: `retired`, still found, never read as current.
_EVENT_RETIRED = frozenset({"cancelled", "lapsed", "evicted"})


def _text(*parts: str | None) -> str:
    return "\n".join(p for p in parts if p)


async def _room_of(conn: AsyncConnection, conversation_id: str) -> str | None:
    """Recover the platform from the Record when a store retains only the conversation ID."""
    platform = (await conn.execute(
        sa.select(MESSAGES.c.platform)
        .where(MESSAGES.c.conversation_id == conversation_id)
        .order_by(MESSAGES.c.id.desc())
        .limit(1)
    )).scalar_one_or_none()
    return None if platform is None else room_key(platform, conversation_id)


def _cites(kind: str, source_id: str, citations: Iterable[str], prov: str) -> list[Edge]:
    """Resolve message and episode citations to their corresponding node keys."""
    out: list[Edge] = []
    for c in dict.fromkeys(c.strip() for c in citations):
        if c.isdigit():
            out.append((kind, source_id, "cites", "message", c, prov))
            continue
        m = _ROLLUP_CITATION.fullmatch(c)
        if m is not None and m["kind"] in _EPISODES:
            out.append((kind, source_id, "cites", m["kind"], m["key"].strip(), prov))
    return out


async def _entry_edges(
    conn: AsyncConnection, kind: str, source_id: str, edges: list[Edge],
) -> None:
    """Replace owned edges only. The target owns supersession links."""
    for _, _, _, dk, di, _ in edges:
        if dk in ("person", "room", "unit", "nora"):
            await _hub(conn, dk, di, origin_room=di if dk == "room" else None)
    ends = await _delete_edges(conn, sa.or_(
        sa.and_(MEMORY_EDGE.c.src_kind == kind, MEMORY_EDGE.c.src_id == source_id,
                MEMORY_EDGE.c.rel != "supersedes"),
        sa.and_(MEMORY_EDGE.c.dst_kind == kind, MEMORY_EDGE.c.dst_id == source_id,
                MEMORY_EDGE.c.rel == "supersedes"),
    ))
    await _insert_edges(conn, edges)
    # An `about` target the entry no longer names may have no edge left.
    await _drop_orphans(conn, ends)


async def _project_note(conn: AsyncConnection, source_id: str) -> None:
    row = (await conn.execute(
        sa.select(
            NOTE.c.unit, NOTE.c.title, NOTE.c.established_in, NOTE.c.retired_at,
            NOTE.c.replaced_by, NOTE.c.event_id, NOTE.c.exclude_persons,
            NOTE_REVISION.c.body, NOTE_REVISION.c.citations, NOTE_REVISION.c.written_at,
        )
        .select_from(NOTE.join(NOTE_REVISION, NOTE_REVISION.c.id == NOTE.c.head_revision_id))
        .where(NOTE.c.id == source_id)
    )).first()
    if row is None:
        await _drop(conn, "note", [source_id])
        return
    state = (
        "live" if row.retired_at is None
        else "superseded" if row.replaced_by is not None else "retired"
    )
    await _upsert_node(
        conn, kind="note", source_id=source_id, unit=row.unit,
        exclude_persons=row.exclude_persons, text=_text(row.title, row.body),
        at_ms=row.written_at, state=state,
        lineage=(await body_turn_lineage(conn, body=row.body, unit=row.unit)).to_json(),
    )
    # `anchor_entity_ids` is the writer's free text, «named the way this group
    # names them», never a resolved `person_id`: an `about` edge from it would
    # name a person hub by a guess. It waits for identity resolution.
    edges: list[Edge] = []
    room = await _room_of(conn, row.established_in)
    if room is not None:
        edges.append(("note", source_id, "in_room", "room", room, "note.established_in"))
    if row.event_id is not None:
        edges.append(("note", source_id, "tracks", "event", str(row.event_id), "note.event_id"))
    if row.replaced_by is not None:
        edges.append((
            "note", str(row.replaced_by), "supersedes", "note", source_id, "note.replaced_by",
        ))
    edges += _cites("note", source_id, row.citations, "note_revision.citations")
    await _entry_edges(conn, "note", source_id, edges)


async def _project_memo(conn: AsyncConnection, source_id: str) -> None:
    top = MEMO_REVISION.alias("top")
    newest = sa.select(sa.func.max(top.c.seq)).where(top.c.memo_id == MEMO.c.id)
    row = (await conn.execute(
        sa.select(
            MEMO.c.unit, MEMO.c.platform, MEMO.c.conversation_id, MEMO_REVISION.c.title,
            MEMO_REVISION.c.body, MEMO_REVISION.c.citations, MEMO_REVISION.c.state,
            MEMO_REVISION.c.written_at,
        )
        .select_from(MEMO.join(MEMO_REVISION, sa.and_(
            MEMO_REVISION.c.memo_id == MEMO.c.id,
            MEMO_REVISION.c.seq == newest.scalar_subquery(),
        )))
        .where(MEMO.c.id == source_id)
    )).first()
    if row is None:
        await _drop(conn, "memo", [source_id])
        return
    await _upsert_node(
        conn, kind="memo", source_id=source_id, unit=row.unit,
        text=_text(row.title, row.body), at_ms=row.written_at,
        state="live" if row.state == "kept" else "retired",
        lineage=(await body_turn_lineage(conn, body=row.body, unit=row.unit)).to_json(),
    )
    room = room_key(row.platform, row.conversation_id)
    edges = [("memo", source_id, "in_room", "room", room, "memo.conversation_id")]
    edges += _cites("memo", source_id, row.citations, "memo_revision.citations")
    await _entry_edges(conn, "memo", source_id, edges)


async def _project_lesson(conn: AsyncConnection, source_id: str) -> None:
    row = (await conn.execute(
        sa.select(
            LESSON.c.unit, LESSON_REVISION.c.body, LESSON_REVISION.c.citations,
            LESSON_REVISION.c.state, LESSON_REVISION.c.written_at,
        )
        .select_from(LESSON.join(LESSON_REVISION, LESSON_REVISION.c.lesson_id == LESSON.c.id))
        .where(LESSON.c.id == source_id)
        .order_by(LESSON_REVISION.c.seq.desc())
        .limit(1)
    )).first()
    if row is None:
        await _drop(conn, "lesson", [source_id])
        return
    await _upsert_node(
        conn, kind="lesson", source_id=source_id, unit=row.unit, text=row.body,
        at_ms=row.written_at, state="live" if row.state == "active" else "retired",
    )
    edges = _cites("lesson", source_id, row.citations, "lesson_revision.citations")
    await _entry_edges(conn, "lesson", source_id, edges)


async def _project_event(conn: AsyncConnection, source_id: str) -> None:
    row = (await conn.execute(
        sa.select(
            EVENTS.c.conversation_id, EVENTS.c.unit_id, EVENTS.c.title, EVENTS.c.when,
            EVENTS.c.created_at, EVENTS.c.status, EVENTS.c.people,
            EVENTS.c.exclude_persons, EVENTS.c.venue_text, EVENTS.c.venue_name,
            EVENTS.c.venue_place_id, EVENTS.c.venue_district, EVENTS.c.venue_city,
            EVENT_REVISION.c.body, EVENT_REVISION.c.citations,
        )
        .select_from(EVENTS.outerjoin(
            EVENT_REVISION, EVENT_REVISION.c.id == EVENTS.c.head_revision_id,
        ))
        .where(EVENTS.c.id == source_id)
    )).first()
    # The venues this event named before: a venue it leaves keeps the chain
    # the events still naming it give it (`_venue_chains`).
    before = set((await conn.execute(
        sa.select(MEMORY_EDGE.c.dst_id).where(
            MEMORY_EDGE.c.src_kind == "event", MEMORY_EDGE.c.src_id == source_id,
            MEMORY_EDGE.c.rel == "about", MEMORY_EDGE.c.dst_kind == "place",
        )
    )).scalars())
    # And the districts they lay in: this event's old area may have been the
    # only one pairing its district with a city.
    was_in = _districts((k, i) for k, i in (await conn.execute(
        sa.select(MEMORY_EDGE.c.dst_kind, MEMORY_EDGE.c.dst_id).where(
            MEMORY_EDGE.c.src_kind == "place", _among(MEMORY_EDGE.c.src_id, sorted(before)),
            MEMORY_EDGE.c.rel == "located_in",
        )
    )).all())
    if row is None:
        await _drop(conn, "event", [source_id])
        await _venue_chains(conn, before, was_in)
        return
    room = await _room_of(conn, row.conversation_id)
    # Events without a unit remain discoverable only in their originating room.
    unit = row.unit_id or None
    origin_room = None if unit else (room or row.conversation_id)
    # Prefer a resolved venue name, retaining the room's wording when resolution fails. Never
    # the resolved address, map link or coordinates.
    venue = row.venue_name or row.venue_text
    await _upsert_node(
        conn, kind="event", source_id=source_id, unit=unit, origin_room=origin_room,
        exclude_persons=row.exclude_persons, text=_text(row.title, row.body, venue),
        at_ms=int((row.when or row.created_at).timestamp() * 1000),
        state="retired" if row.status in _EVENT_RETIRED else "live",
    )
    edges: list[Edge] = [
        ("event", source_id, "in_room", "room", room, "events.conversation_id")
    ] if room is not None else []
    edges += [
        e for part, refs in (row.citations or {}).items()
        for e in _cites("event", source_id, refs, f"event_citations.{part}")
    ]
    rsvps = (await conn.execute(
        sa.select(EVENT_RSVPS.c.person_id).distinct()
        .where(EVENT_RSVPS.c.event_id == source_id)
    )).scalars()
    people = dict.fromkeys(row.people or ())
    edges += [("event", source_id, "about", "person", p, "events.people") for p in people]
    edges += [
        ("event", source_id, "about", "person", p, "event_rsvps.person_id")
        for p in rsvps if p not in people
    ]
    if row.venue_place_id:
        await _named_hub(conn, "place", row.venue_place_id, text=row.venue_name)
        edges.append((
            "event", source_id, "about", "place", row.venue_place_id, "events.venue_place_id",
        ))
    await _entry_edges(conn, "event", source_id, edges)
    await _venue_chains(
        conn, before | ({row.venue_place_id} if row.venue_place_id else set()), was_in,
    )


async def _venue_chains(
    conn: AsyncConnection, venues: Iterable[str], districts: Iterable[str] = (),
) -> None:
    """Use all venue records so write order cannot determine the district."""
    wanted = sorted(venues)
    present = list((await conn.execute(
        sa.select(MEMORY_NODE.c.source_id).where(
            MEMORY_NODE.c.kind == "place", _among(MEMORY_NODE.c.source_id, wanted),
        )
    )).scalars()) if wanted else []
    if not present:
        await _district_cities(conn, districts)
        return
    areas = (await conn.execute(
        sa.select(EVENTS.c.venue_place_id, EVENTS.c.venue_district, EVENTS.c.venue_city)
        .distinct()
        .where(
            _among(EVENTS.c.venue_place_id, present),
            sa.or_(EVENTS.c.venue_district.isnot(None), EVENTS.c.venue_city.isnot(None)),
        )
    )).all()
    ends = await _delete_edges(conn, sa.and_(
        MEMORY_EDGE.c.src_kind == "place", _among(MEMORY_EDGE.c.src_id, present),
        MEMORY_EDGE.c.rel == "located_in",
    ))
    edges: list[Edge] = []
    touched = set(districts) | _districts(ends)
    for venue, district, city in areas:
        edges += await _place_in(conn, "place", venue, district, city, "events.venue_district")
        if district:
            touched.add(district)
    await _insert_edges(conn, edges)
    await _district_cities(conn, touched)
    await _drop_orphans(conn, ends)


_DISTRICT = "district:"


def _districts(ends: Iterable[tuple[str, str]]) -> set[str]:
    """The district names among hub ends an edge delete returned."""
    return {i.removeprefix(_DISTRICT) for k, i in ends if k == "place" and i.startswith(_DISTRICT)}


async def _district_cities(conn: AsyncConnection, districts: Iterable[str]) -> None:
    """Retain every city paired with the district by events or current outings."""
    names = sorted(set(districts))
    if not names:
        return
    pairs = set((await conn.execute(
        sa.select(EVENTS.c.venue_district, EVENTS.c.venue_city).distinct().where(
            _among(EVENTS.c.venue_district, names), EVENTS.c.venue_city.isnot(None),
        )
    )).all())
    build = (await conn.execute(
        sa.select(ROLLUP_BUILD.c.id).where(ROLLUP_BUILD.c.status == "current")
    )).scalar_one_or_none()
    if build is not None:
        # ponytail: unindexed on `district`; the outings of one build are few.
        pairs |= set((await conn.execute(
            sa.select(ROLLUP_OUTING.c.district, ROLLUP_OUTING.c.city).distinct().where(
                ROLLUP_OUTING.c.build_id == build,
                _among(ROLLUP_OUTING.c.district, names), ROLLUP_OUTING.c.city.isnot(None),
            )
        )).all())
    ids = [_area_id("district", n) for n in names]
    present = set((await conn.execute(
        sa.select(MEMORY_NODE.c.source_id).where(
            MEMORY_NODE.c.kind == "place", _among(MEMORY_NODE.c.source_id, ids),
        )
    )).scalars())
    ends = await _delete_edges(conn, sa.and_(
        MEMORY_EDGE.c.src_kind == "place", _among(MEMORY_EDGE.c.src_id, ids),
        MEMORY_EDGE.c.rel == "located_in",
    ))
    edges: list[Edge] = []
    for district, city in sorted(pairs):
        if _area_id("district", district) not in present:
            continue  # nothing lies in it: no hub, no edge
        city_id = _area_id("city", city)
        await _area_hub(conn, city_id, city)
        edges.append(("place", _area_id("district", district), "located_in", "place",
                      city_id, "events.venue_city"))
    await _insert_edges(conn, edges)
    await _drop_orphans(conn, ends)


def _area_id(level: str, name: str) -> str:
    """Include area level so districts and cities with identical names remain distinct."""
    return f"{level}:{name}"


async def _place_in(
    conn: AsyncConnection, kind: str, source_id: str, district: str | None,
    city: str | None, prov: str,
) -> list[Edge]:
    """Link to the most specific available area, preferring district over city."""
    if district:
        target = _area_id("district", district)
        await _area_hub(conn, target, district)
    elif city:
        target = _area_id("city", city)
        await _area_hub(conn, target, city)
    else:
        return []
    return [(kind, source_id, "located_in", "place", target, prov)]


async def _area_hub(conn: AsyncConnection, area_id: str, name: str) -> None:
    """The area name is part of its ID, so the hub needs no rename update."""
    await _held_hub(conn, "place", area_id, text=name)


async def _is_a_unit(conn: AsyncConnection, owner: str) -> bool:
    """Require stored evidence of unit ownership without consulting live policy."""
    # Positive proof only: an account missing from search is a miss, one shown unit-wide a leak.
    found = await conn.execute(sa.select(sa.or_(
        sa.exists().where(CULTURE.c.key.in_([f"{owner}#unit", f"{owner}#nora"])),
        sa.exists().where(NOTE.c.unit == owner),
        sa.exists().where(MEMO.c.unit == owner),
        sa.exists().where(LESSON.c.unit == owner),
        sa.exists().where(EVENTS.c.unit_id == owner),
    )))
    return bool(found.scalar())


async def _project_character(conn: AsyncConnection, source_id: str) -> None:
    form, owner, person = split_culture_key(source_id)
    if form == "character" and not (owner and await _is_a_unit(conn, owner)):
        # Indexed only when its owner is provably a unit: a pre-C2b account keyed by a ROOM
        # (`character_key`) is never indexed, and dropped if it ever was.
        await _drop(conn, "character", [source_id])
        return
    row = (await conn.execute(
        sa.select(
            CULTURE_REVISION.c.body, CULTURE_REVISION.c.written_at,
            CULTURE_REVISION.c.citations, CULTURE_REVISION.c.exclude_persons,
        )
        .select_from(CULTURE.join(
            CULTURE_REVISION, CULTURE_REVISION.c.id == CULTURE.c.head_revision_id,
        ))
        .where(CULTURE.c.key == source_id)
    )).first()
    room = await _room_of(conn, owner) if form == "room" else None
    if row is None or (form == "room" and room is None):
        # No head, or a room the Record cannot name: no scope to give it.
        await _drop(conn, "character", [source_id])
        return
    persons: list[str] = []
    about: tuple[str, str]
    if form == "room":
        about = ("room", str(room))
    elif form == "unit":
        about = ("unit", owner)
    elif form == "nora":
        about = ("nora", "nora")
    else:
        # Readable only where a room lists the person.
        persons = [str(person)]
        about = ("person", str(person))
    await _upsert_node(
        conn, kind="character", source_id=source_id,
        unit=None if form == "room" else owner, origin_room=room, persons=persons,
        exclude_persons=row.exclude_persons, text=row.body, at_ms=row.written_at,
    )
    edges: list[Edge] = [("character", source_id, "about", *about, "culture.key")]
    edges += _cites("character", source_id, row.citations, "culture_revision.citations")
    await _entry_edges(conn, "character", source_id, edges)


# --- Profile (docs/design/cognition/graph.md) -----------------------------------

#: A profile line's episode citation, `response:<send id>`: the send's Record
#: id, so the message's node. And its social citation, `social:<network>:<id>`.
_PROFILE_EPISODE_CITATION = re.compile(r"response:(\d+)")
_PROFILE_SOCIAL_CITATION = re.compile(r"social:([a-z]+):(\S+)")


def _profile_cites(source_id: str, citations: Iterable[str]) -> list[Edge]:
    """Resolve response citations to the original send and social citations to the network item."""
    out = _cites("profile_line", source_id, citations, "profile_line.citations")
    for c in dict.fromkeys(c.strip() for c in citations):
        episode = _PROFILE_EPISODE_CITATION.fullmatch(c)
        if episode is not None:
            out.append((
                "profile_line", source_id, "cites", "message", episode.group(1),
                "profile_line.citations"))
            continue
        social = _PROFILE_SOCIAL_CITATION.fullmatch(c)
        if social is not None:
            out.append((
                "profile_line", source_id, "cites", "social",
                f"{social.group(1)}:{social.group(2)}", "profile_line.citations"))
    return out


async def _project_profile_line(conn: AsyncConnection, source_id: str) -> None:
    """Scope the line to its profile account and preserve its citations as edges."""
    row = (await conn.execute(
        sa.select(
            PROFILE_LINE,
            PROFILE_LINE.c.part, PROFILE_LINE.c.fact_key, PROFILE_LINE.c.fact_value,
            PROFILE_LINE.c.as_of, PROFILE_LINE.c.valid_from, PROFILE_LINE.c.valid_until,
            PROFILE_LINE.c.citations, PROFILE_LINE.c.draws_on, PROFILE_LINE.c.supersedes,
            PROFILE_LINE.c.unit, PROFILE_LINE.c.exclude_persons, PROFILE_LINE.c.written_at,
        ).where(PROFILE_LINE.c.id == source_id)
    )).first()
    if row is None or row.state == "hidden" or (row.part == "facts" and row.fact_key is None):
        await _drop(conn, "profile_line", [source_id])
        return
    successor = (await conn.execute(
        sa.select(PROFILE_LINE.c.id, PROFILE_LINE.c.state)
        .where(PROFILE_LINE.c.supersedes == source_id)
    )).first()
    if successor is not None and successor.state == "hidden":
        await _drop(conn, "profile_line", [source_id])
        return
    form, owner, person = split_culture_key(row.profile_key)
    if form == "character" and not (owner and await _is_a_unit(conn, owner)):
        # `_project_character`'s rule: a pre-C2b ROOM-keyed account is never
        # indexed, and dropped if it ever was.
        await _drop(conn, "profile_line", [source_id])
        return
    room = await _room_of(conn, owner) if form == "room" else None
    if form == "room" and room is None:
        await _drop(conn, "profile_line", [source_id])
        return
    persons: list[str] = []
    about: tuple[str, str]
    if form == "room":
        about = ("room", str(room))
    elif form == "unit":
        about = ("unit", owner)
    elif form == "nora":
        about = ("nora", "nora")
    else:
        # Readable only where a room lists the person.
        persons = [str(person)]
        about = ("person", str(person))
    from nora.infra.sql.profile import row_to_line

    await _upsert_node(
        conn, kind="profile_line", source_id=source_id,
        unit=None if form == "room" else row.unit, origin_room=room,
        persons=persons, exclude_persons=row.exclude_persons,
        text=format_line(row_to_line(row)),
        at_ms=row.as_of if row.as_of is not None else row.written_at,
        state=("superseded" if successor is not None
               else "live" if row.state in ("current", "disputed") else "retired"),
    )
    edges: list[Edge] = [
        ("profile_line", source_id, "about", *about, "profile_line.profile_key")]
    if row.fact_key == "relationship" and isinstance(row.fact_value, dict):
        target = row.fact_value.get("person_id")
        if target:
            edges.append(("profile_line", source_id, "about", "person", target,
                          "profile_line.fact_value"))
    edges += _profile_cites(source_id, row.citations)
    edges += [
        ("profile_line", source_id, "draws_on",
         "relation" if str(d).startswith("relation:") else "profile_line",
         str(d)[len("relation:"):] if str(d).startswith("relation:") else str(d),
         "profile_line.draws_on")
        for d in row.draws_on
    ]
    if row.supersedes is not None:
        edges.append((
            "profile_line", source_id, "supersedes", "profile_line",
            str(row.supersedes), "profile_line.supersedes"))
    if successor is not None:
        edges.append((
            "profile_line", str(successor.id), "supersedes", "profile_line",
            source_id, "profile_line.supersedes"))
    await _entry_edges(conn, "profile_line", source_id, edges)


# --- Rollup episodes ---------------------------------------------------------


class _Episode(NamedTuple):
    """One current-build outing, stay or trip, as its node needs it."""

    kind: str
    key: str
    unit: str | None
    persons: tuple[str, ...]
    start_ms: int
    end_ms: int
    lineage: Any
    #: An outing's areas (`rollup_outing.district`/`city`); a stay or trip has none.
    district: str | None = None
    city: str | None = None


async def project_episodes(
    conn: AsyncConnection, build_id: int, kind: str, keys: Iterable[str], *,
    metrics: Any = None,
) -> None:
    """Project only current-build keys and drop missing ones. Hold the build row for
    share so a concurrent switch cannot leave displaced nodes behind."""
    wanted = list(dict.fromkeys(keys))
    if not wanted:
        from nora.infra.sql.graph_projection import project_rollups
        await _guarded(conn, kind, ["graph-rollups"], lambda: project_rollups(conn), metrics)
        return
    status = (await conn.execute(
        sa.select(ROLLUP_BUILD.c.status).where(ROLLUP_BUILD.c.id == build_id)
        .with_for_update(read=True)
    )).scalar_one_or_none()
    if status != "current":
        return

    async def work() -> None:
        found = await _episodes(conn, kind, build_id, wanted)
        await _drop_episodes(conn, kind, sorted(set(wanted) - {e.key for e in found}))
        await _write_episodes(conn, build_id, found)

    await _guarded(conn, kind, wanted, work, metrics)


async def reproject_episodes(conn: AsyncConnection, *, metrics: Any = None) -> None:
    """Reconcile episode nodes after a build switch, preserving only keys present in
    the new build."""
    for kind in _EPISODES:
        try:
            async with conn.begin_nested():
                build = await _current_build(conn)
                held = set((await conn.execute(
                    sa.select(MEMORY_NODE.c.source_id).where(MEMORY_NODE.c.kind == kind)
                )).scalars())
                found = await _episodes(conn, kind, build, None)
        except Exception as exc:  # noqa: BLE001 — the switch stands; a rebuild repairs
            log.warning(
                "memory projection of a build switch could not read (%s, %s)",
                kind, type(exc).__name__,
            )
            if metrics is not None:
                metrics.inc(_METRIC, kind=kind, outcome="lost")
            continue
        stale = sorted(held - {e.key for e in found})

        async def work(
            kind: str = kind, build: int = build, stale: list[str] = stale,
            found: list[_Episode] = found,
        ) -> None:
            await _drop_episodes(conn, kind, stale)
            await _write_episodes(conn, build, found)

        await _guarded(conn, kind, stale + [e.key for e in found], work, metrics)


class _NoCurrentBuildError(RuntimeError):
    """No build is current: an episode cannot be projected OR dropped, so the
    source stays queued (a fresh database before its first switch)."""


async def _current_build(conn: AsyncConnection) -> int:
    """Hold the current build for share until projection commits."""
    stmt = (
        sa.select(ROLLUP_BUILD.c.id).where(ROLLUP_BUILD.c.status == "current")
        .with_for_update(read=True)
    )
    # Twice: under READ COMMITTED a read that waited on a committing switch re-checks only the
    # superseded row; the second read sees the build switched in. Still none raises, never
    # «nothing», which would drop a node the switch had just written.
    for _ in range(2):
        build = (await conn.execute(stmt)).scalar_one_or_none()
        if build is not None:
            return int(build)
    raise _NoCurrentBuildError("no Rollup build is current")


def _instant(text: str) -> int | None:
    """One end of a key's interval (`iso`) in epoch ms; `None` if malformed."""
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        return None
    return None if at.tzinfo is None else int(at.timestamp() * 1000)


def _episode_projector(kind: str) -> Callable[[AsyncConnection, str], Awaitable[None]]:
    """Resolve a queued key against the current build at retry time."""
    async def run(conn: AsyncConnection, key: str) -> None:
        build = await _current_build(conn)
        found = await _episodes(conn, kind, build, [key])
        if not found:
            await _drop_episodes(conn, kind, [key])
            return
        await _write_episodes(conn, build, found)
    return run


async def _episodes(
    conn: AsyncConnection, kind: str, build: int, keys: list[str] | None,
) -> list[_Episode]:
    """Narrow by subject and time range before matching exact episode keys."""
    table = ROLLUP_OUTING if kind == "outing" else _PRESENCE[kind]
    start = table.c.valid_from_ms if kind == "outing" else table.c.started_ts
    where: list[Any] = [table.c.build_id == build, table.c.state == 'live']
    asked = None if keys is None else set(keys)
    if keys is not None:
        parsed = [p for k in keys if (p := _split_key(k)) is not None]
        if not parsed:
            return []
        subjects = sorted({p[0] for p in parsed})
        where += [
            start >= min(p[1] for p in parsed), start < max(p[1] for p in parsed) + 1000,
        ]
        if kind == "outing":
            where.append(table.c.unit.in_(sorted({s.partition("|")[0] for s in subjects})))
        else:
            where.append(table.c.subject_id.in_(subjects))
    if kind == "outing":
        stmt = sa.select(
            table.c.unit, table.c.persons, table.c.valid_from_ms.label("start"),
            table.c.valid_to_ms.label("end"), table.c.build_lineage, table.c.district,
            table.c.city,
        )
    else:
        stmt = sa.select(
            table.c.subject_id, table.c.started_ts.label("start"),
            table.c.ended_ts.label("end"), table.c.build_lineage,
        )
    out: dict[str, _Episode] = {}
    for r in await conn.execute(stmt.where(*where).order_by(start, table.c.id)):
        if kind == "outing":
            unit, persons = r.unit, tuple(r.persons)
            subject = f"{unit}|{','.join(persons)}"
        else:
            unit, persons, subject = None, (r.subject_id,), r.subject_id
        key = episode_key(subject, r.start, r.end)
        if asked is None or key in asked:
            out.setdefault(key, _Episode(
                kind, key, unit, persons, r.start, r.end, r.build_lineage,
                *((r.district, r.city) if kind == "outing" else ()),
            ))
    return list(out.values())


def _split_key(key: str) -> tuple[str, int, int] | None:
    subject, _, interval = key.rpartition("|")
    start_text, _, end_text = interval.partition("/")
    start, end = _instant(start_text), _instant(end_text)
    if not subject or start is None or end is None:
        return None
    return subject, start, end


async def _write_episodes(conn: AsyncConnection, build: int, found: list[_Episode]) -> None:
    """Rewrite episode-owned person and interval links alongside the node."""
    if not found:
        return
    ends: list[tuple[str, str]] = []
    for kind in dict.fromkeys(e.kind for e in found):
        keys = [e.key for e in found if e.kind == kind]
        ends += await _delete_edges(conn, sa.or_(
            sa.and_(MEMORY_EDGE.c.src_kind == kind, _among(MEMORY_EDGE.c.src_id, keys)),
            sa.and_(
                MEMORY_EDGE.c.dst_kind == kind, _among(MEMORY_EDGE.c.dst_id, keys),
                MEMORY_EDGE.c.rel == "during",
            ),
        ))
    await _upsert_nodes(conn, [
        _node_values(
            kind=e.kind, source_id=e.key, unit=e.unit, persons=e.persons,
            lineage=e.lineage, at_ms=e.start_ms,
            # Even a saved place name can disclose whereabouts. Keep locations
            # out of searchable text and represent people through scoped edges.
            text=f"{e.kind} {iso(e.start_ms)} to {iso(e.end_ms)}",
        )
        for e in found
    ])
    edges: list[Edge] = []
    for person in sorted({p for e in found for p in e.persons}):
        await _hub(conn, "person", person)
    for e in found:
        prov = (
            "rollup_outing.persons" if e.kind == "outing"
            else f"{_PRESENCE[e.kind].name}.subject_id"
        )
        edges += [(e.kind, e.key, "about", "person", p, prov) for p in e.persons]
        if e.kind == "outing":
            edges += await _during(conn, build, e)
            edges += await _place_in(
                conn, e.kind, e.key, e.district, e.city, "rollup_outing.district",
            )
    await _insert_edges(conn, edges)
    await _district_cities(conn, {e.district for e in found if e.district} | _districts(ends))
    await _drop_orphans(conn, ends)


async def _during(conn: AsyncConnection, build: int, e: _Episode) -> list[Edge]:
    """Link participants' messages within the outing interval and unit rooms only."""
    # ponytail: matched by the roster's person id, so messages under an earlier id get no edge
    # (a miss, never a leak); days are padded each side for a tz_name not Hong Kong's.
    days = [local_date(e.start_ms - 86_400_000), *days_touched(e.start_ms, e.end_ms),
            local_date(e.end_ms + 86_400_000)]
    rooms: set[str] = set()
    for books in (await conn.execute(
        sa.select(ROLLUP_DAYBOOK.c.rooms).where(
            ROLLUP_DAYBOOK.c.build_id == build, ROLLUP_DAYBOOK.c.unit == e.unit,
            ROLLUP_DAYBOOK.c.person_id.in_(list(e.persons)),
            ROLLUP_DAYBOOK.c.local_date.in_(sorted(set(days))),
        )
    )).scalars():
        rooms.update(books or {})
    if not rooms:
        return []
    in_rooms = sa.or_(*(
        sa.and_(MESSAGES.c.platform == platform, MESSAGES.c.conversation_id == cid)
        for platform, _, cid in (r.partition(":") for r in sorted(rooms))
    ))
    ids = (await conn.execute(
        sa.select(MESSAGES.c.id).where(
            in_rooms, MESSAGES.c.person_id.in_(list(e.persons)), MESSAGES.c.is_nora == 0,
            MESSAGES.c.hidden_at.is_(None),
            MESSAGES.c.ts >= e.start_ms, MESSAGES.c.ts <= e.end_ms,
        ).order_by(MESSAGES.c.id)
    )).scalars()
    return [("message", str(i), "during", e.kind, e.key, "messages.ts") for i in ids]


async def _drop_episodes(conn: AsyncConnection, kind: str, keys: list[str]) -> None:
    """Keep incoming citations because their authors own them and the episode may return."""
    if not keys:
        return
    ends = await _delete_edges(conn, sa.or_(
        sa.and_(MEMORY_EDGE.c.src_kind == kind, _among(MEMORY_EDGE.c.src_id, keys)),
        sa.and_(
            MEMORY_EDGE.c.dst_kind == kind, _among(MEMORY_EDGE.c.dst_id, keys),
            MEMORY_EDGE.c.rel != "cites",
        ),
    ))
    await conn.execute(sa.delete(MEMORY_NODE).where(
        MEMORY_NODE.c.kind == kind, _among(MEMORY_NODE.c.source_id, keys),
    ))
    await _district_cities(conn, _districts(ends))
    await _drop_orphans(conn, ends)


_PRESENCE: dict[str, sa.Table] = {"stay": PRESENCE_STAYS, "trip": PRESENCE_TRIPS}

#: A kind whose media go with it, and their kind: a message's attachments, a social item's media.
_CARRIES: dict[str, str] = {"message": "media", "social": "social_media"}
#: A kind whose node of another kind shares its key and goes with it: a social item's tagged place.
_KEYED_WITH: dict[str, str] = {"social": "social_location"}


# --- the queue ---------------------------------------------------------------


async def drain_queue(conn: AsyncConnection, *, limit: int = 500, metrics: Any = None) -> int:
    """Retry least-attempted sources first, oldest within each group. Clear
    successful rows so repeated failures cannot monopolize the queue."""
    # Lock the build row first: switch_build takes it before writing nodes, so the reverse
    # order could deadlock.
    with contextlib.suppress(_NoCurrentBuildError):
        await _current_build(conn)
    # Concurrent explicit drains take disjoint unlocked rows.
    rows = (await conn.execute(
        sa.select(MEMORY_PROJECTION_QUEUE.c.kind, MEMORY_PROJECTION_QUEUE.c.source_id)
        .order_by(
            MEMORY_PROJECTION_QUEUE.c.attempts, MEMORY_PROJECTION_QUEUE.c.first_failed_at,
            MEMORY_PROJECTION_QUEUE.c.kind, MEMORY_PROJECTION_QUEUE.c.source_id,
        )
        .limit(limit)
        .with_for_update(skip_locked=True)
    )).all()
    for r in rows:
        if r.kind == "media":
            # A media row is keyed by its sha256 (`_queue`).
            await reproject_media(conn, r.source_id, metrics=metrics)
        else:
            await project(conn, r.kind, r.source_id, metrics=metrics)
    return len(rows)


async def _register_index(conn: AsyncConnection, sid: str) -> None:
    """No index node: _guarded produces graph work from the Register head."""


_PROJECTORS: dict[str, Callable[[AsyncConnection, str], Awaitable[None]]] = {
    **dict.fromkeys(('reminder', 'decision', 'commitment', 'thread'), _register_index),
    "message": _project_message,
    "note": _project_note,
    "memo": _project_memo,
    "lesson": _project_lesson,
    "event": _project_event,
    "character": _project_character,
    "social": _project_social,
    "profile_line": _project_profile_line,
    **{kind: _episode_projector(kind) for kind in _EPISODES},
}


# --- the writes --------------------------------------------------------------


def _node_values(
    *, kind: str, source_id: str, text: str, at_ms: int | None,
    origin_room: str | None = None, unit: str | None = None,
    persons: Iterable[str] = (), exclude_persons: Iterable[str] | None = (),
    sha256: str | None = None, state: str = "live", lineage: Any = None,
) -> dict[str, Any]:
    return {
        "kind": kind, "source_id": source_id, "unit": unit, "origin_room": origin_room,
        "persons": list(persons), "exclude_persons": list(exclude_persons or ()),
        "lineage": lineage if lineage is not None else [], "text": text,
        "at_ms": at_ms, "sha256": sha256, "state": state,
    }


async def _upsert_node(conn: AsyncConnection, **values: Any) -> None:
    await _upsert_nodes(conn, [_node_values(**values)])


#: The worker's bookkeeping, cleared with the vector it describes.
_EMBED_COLUMNS = (
    "embedding", "embedding_model", "embedded_at", "embed_attempts", "embed_error", "embed_input",
)


def _input_changed(text: Any, sha256: Any) -> Any:
    """Compare digests for byte embeddings and text for readings, including failed attempts."""
    node = MEMORY_NODE.c
    return sa.case(
        (node.embed_input == "bytes", node.sha256.is_distinct_from(sha256)),
        else_=node.text.is_distinct_from(text),
    )


def _cleared_when(changed: sa.ColumnElement[bool]) -> dict[str, Any]:
    """Clear vectors and retry state together only when their actual input changes."""
    node = MEMORY_NODE.c
    return {
        **{
            name: sa.case(
                (changed, 0 if name == "embed_attempts" else sa.null()), else_=node[name],
            )
            for name in _EMBED_COLUMNS
        },
        # The vector is owed from the moment its input changed; a
        # re-projection of the same input keeps the wait it has.
        "owed_since": sa.case(
            (changed, sa.func.clock_timestamp()), else_=node.owed_since,
        ),
    }


#: Rows per statement: a switch projects every stay of every person, and one
#: statement's parameters must stay under asyncpg's 32,767.
_CHUNK = 1000


async def _upsert_nodes(conn: AsyncConnection, rows: list[dict[str, Any]]) -> None:
    """Insert or update `rows`, clearing a vector whose input changed."""
    stmt = pg_insert(MEMORY_NODE)
    changed = _input_changed(stmt.excluded.text, stmt.excluded.sha256)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_memory_node_kind_source",
        set_={
            # Read before the new values land: a CASE in DO UPDATE sees the
            # existing row through the table's columns.
            **_cleared_when(changed),
            "unit": stmt.excluded.unit,
            "origin_room": stmt.excluded.origin_room,
            "persons": stmt.excluded.persons,
            "exclude_persons": stmt.excluded.exclude_persons,
            "lineage": stmt.excluded.lineage,
            "text": stmt.excluded.text,
            "at_ms": stmt.excluded.at_ms,
            "sha256": stmt.excluded.sha256,
            "state": stmt.excluded.state,
            "projected_at": sa.func.clock_timestamp(),
        },
    )
    for i in range(0, len(rows), _CHUNK):
        await conn.execute(stmt, rows[i:i + _CHUNK])


async def _insert_edges(conn: AsyncConnection, edges: list[Edge]) -> None:
    unique = list(dict.fromkeys(edges))
    for i in range(0, len(unique), _CHUNK):
        await conn.execute(pg_insert(MEMORY_EDGE).values([
            {"src_kind": sk, "src_id": si, "rel": rel, "dst_kind": dk, "dst_id": di,
             "provenance": prov}
            for sk, si, rel, dk, di, prov in unique[i:i + _CHUNK]
        ]).on_conflict_do_nothing())


async def _hub(
    conn: AsyncConnection, kind: str, source_id: str, *, origin_room: str | None = None,
) -> None:
    """Use bare identity hubs to keep names out of searchable text."""
    await _held_hub(conn, kind, source_id, origin_room=origin_room)


async def _held_hub(
    conn: AsyncConnection, kind: str, source_id: str, *,
    text: str | None = None, origin_room: str | None = None, rename: bool = False,
) -> None:
    """Hold the hub for key share until its edge commits so orphan cleanup skips it."""
    stmt = pg_insert(MEMORY_NODE).values(
        kind=kind, source_id=source_id, text=text or "", origin_room=origin_room, state="live",
    )
    if rename and text:
        write = stmt.on_conflict_do_update(
            constraint="uq_memory_node_kind_source",
            set_={"text": stmt.excluded.text, "projected_at": sa.func.clock_timestamp()},
        )
    else:
        write = stmt.on_conflict_do_nothing(constraint="uq_memory_node_kind_source")
    for _ in range(3):
        await conn.execute(write)
        held = (await conn.execute(
            sa.select(MEMORY_NODE.c.id).where(
                MEMORY_NODE.c.kind == kind, MEMORY_NODE.c.source_id == source_id,
            ).with_for_update(read=True, key_share=True)
        )).first()
        if held is not None:
            return
    raise RuntimeError(f"memory index: {kind} hub kept vanishing")


async def _named_hub(
    conn: AsyncConnection, kind: str, source_id: str, *, text: str | None,
) -> None:
    """Name venues only from resolved place data to avoid indexing private room wording."""
    await _held_hub(conn, kind, source_id, text=text, rename=True)


async def _drop(conn: AsyncConnection, kind: str, ids: list[str]) -> None:
    if kind in _EPISODES:
        await _drop_episodes(conn, kind, ids)
        return
    if kind in _CARRIES:
        attachments = list((await conn.execute(
            sa.select(MEMORY_EDGE.c.src_id).where(
                MEMORY_EDGE.c.rel == "attached_to",
                MEMORY_EDGE.c.dst_kind == kind, _among(MEMORY_EDGE.c.dst_id, ids),
            )
        )).scalars())
        await _delete(conn, _CARRIES[kind], attachments)
    if kind in _KEYED_WITH:
        await _delete(conn, _KEYED_WITH[kind], ids)
    await _delete(conn, kind, ids)


def _among(column: sa.ColumnElement[Any], ids: list[str]) -> sa.ColumnElement[bool]:
    """Bind one array because a retention sweep can exceed PostgreSQL's parameter limit."""
    return column == sa.any_(sa.bindparam(None, ids, type_=pg.ARRAY(sa.Text)))


async def _delete(conn: AsyncConnection, kind: str, ids: list[str]) -> None:
    """Remove owned edges, including incoming rather than outgoing supersession links."""
    if not ids:
        return
    ends = await _delete_edges(conn, sa.or_(
        sa.and_(
            MEMORY_EDGE.c.src_kind == kind, _among(MEMORY_EDGE.c.src_id, ids),
            MEMORY_EDGE.c.rel != "supersedes",
        ),
        sa.and_(
            MEMORY_EDGE.c.dst_kind == kind, _among(MEMORY_EDGE.c.dst_id, ids),
            MEMORY_EDGE.c.rel == "supersedes",
        ),
    ))
    await conn.execute(sa.delete(MEMORY_NODE).where(
        MEMORY_NODE.c.kind == kind, _among(MEMORY_NODE.c.source_id, ids),
    ))
    await _drop_orphans(conn, ends)


async def _delete_edges(conn: AsyncConnection, where: Any) -> list[tuple[str, str]]:
    """Retain former endpoints for orphan checks after replacement edges are installed."""
    rows = (await conn.execute(
        sa.delete(MEMORY_EDGE).where(where)
        .returning(MEMORY_EDGE.c.dst_kind, MEMORY_EDGE.c.dst_id)
    )).all()
    return [(k, i) for k, i in rows if k in HUB_KINDS]


async def _drop_orphans(conn: AsyncConnection, ends: Iterable[tuple[str, str]]) -> None:
    """Remove disconnected hubs so incremental projection agrees with a rebuild."""
    by_kind: dict[str, set[str]] = {}
    for kind, sid in ends:
        by_kind.setdefault(kind, set()).add(sid)
    for kind in sorted(by_kind):
        await _drop_orphan_hubs(conn, kind, sorted(by_kind[kind]))


def _touched() -> Any:
    """A place's own geographic link cannot keep an otherwise orphaned place alive."""
    node = MEMORY_NODE
    return sa.exists().where(sa.or_(
        sa.and_(
            MEMORY_EDGE.c.src_kind == node.c.kind, MEMORY_EDGE.c.src_id == node.c.source_id,
            MEMORY_EDGE.c.rel != "located_in",
        ),
        sa.and_(MEMORY_EDGE.c.dst_kind == node.c.kind, MEMORY_EDGE.c.dst_id == node.c.source_id),
    ))


async def _drop_orphan_hubs(
    conn: AsyncConnection, kind: str, ids: list[str] | None = None,
) -> int:
    """Skip locked hubs, then recheck a fresh snapshot for edges committed before locking."""
    where: list[Any] = [MEMORY_NODE.c.kind == kind, ~_touched()]
    if ids is not None:
        where.append(_among(MEMORY_NODE.c.source_id, ids))
    locked = list((await conn.execute(
        sa.select(MEMORY_NODE.c.source_id).where(*where)
        .with_for_update(skip_locked=True)
    )).scalars())
    if not locked:
        return 0
    gone = list((await conn.execute(
        sa.delete(MEMORY_NODE).where(
            MEMORY_NODE.c.kind == kind, _among(MEMORY_NODE.c.source_id, locked), ~_touched(),
        ).returning(MEMORY_NODE.c.source_id)
    )).scalars())
    if kind == "place" and gone:
        # Its `located_in` edges go with it, and the place they reached may now be reached by
        # nothing: a district whose last venue went, then its city.
        ends = await _delete_edges(conn, sa.and_(
            MEMORY_EDGE.c.src_kind == "place", _among(MEMORY_EDGE.c.src_id, gone),
        ))
        await _drop_orphans(conn, ends)
    return len(gone)


# --- rebuild (S4) ------------------------------------------------------------

# Use a session advisory lock because a rebuild spans many batch transactions. The key
# spells NORAMIDX in pg_locks.
REBUILD_LOCK_KEY = 0x4E4F52414D494458

#: Sources per transaction. A message is a few statements, so a batch is a
#: few thousand statements and a few seconds: short enough that a live write
#: waiting on a node the batch holds is not held up for long.
REBUILD_BATCH = 500


class RebuildRefusedError(RuntimeError):
    """Another rebuild holds `REBUILD_LOCK_KEY`."""


class IndexStatus(NamedTuple):
    """What a reader needs to tell `ok` from `partial`."""

    #: `never` (no rebuild has run on this database, or a restore emptied
    #: it), `building` (one is running, or died part-way), `complete`.
    status: str
    #: What the last completed rebuild left on the queue.
    unprojected: int
    #: What is on the queue now.
    queue: int


async def index_status(conn: AsyncConnection) -> IndexStatus:
    """Return index state and backlog. A restored database without a state row
    starts at never."""
    row = (await conn.execute(
        sa.select(MEMORY_INDEX_STATE.c.status, MEMORY_INDEX_STATE.c.unprojected)
    )).first()
    queue = int((await conn.execute(
        sa.select(sa.func.count()).select_from(MEMORY_PROJECTION_QUEUE)
    )).scalar_one())
    if row is None:
        return IndexStatus("never", 0, queue)
    return IndexStatus(str(row.status), int(row.unprojected), queue)


@dataclass(frozen=True, slots=True)
class RebuildReport:
    """Counts only: kinds and numbers, never an id or a text."""

    #: Sources handed to the projector, per kind (a source the projector
    #: declines, such as a room-keyed person account, is counted here and has
    #: no node). An episode kind counts the current build's episodes.
    projected: dict[str, int]
    #: Nodes the final pass removed because their source is hidden or gone, or, for an episode, not
    #: in the current build; for a hub kind, hubs no edge reaches.
    dropped: dict[str, int]
    #: The queue's length at the end: what could not be projected.
    unprojected: int
    dry_run: bool


#: What a rebuild walks, in key order so a batch boundary is a plain `>`:
#: each kind's root table and the column its node is keyed by. A hidden
#: message is not walked; the final pass removes any node it still has.
def _sources() -> list[tuple[str, Any, list[Any]]]:
    return [
        ("message", MESSAGES.c.id, [MESSAGES.c.hidden_at.is_(None)]),
        ("note", NOTE.c.id, []),
        ("memo", MEMO.c.id, []),
        ("lesson", LESSON.c.id, []),
        ("event", EVENTS.c.id, []),
        ("character", CULTURE.c.key, []),
        ("social", _social_key(), []),
        ("profile_line", PROFILE_LINE.c.id, []),
    ]


def _social_key() -> Any:
    """A social item's node id in SQL (`social_source_id`)."""
    return SOCIAL_ITEM.c.network + ":" + SOCIAL_ITEM.c.item_id


def _source_of(kind: str) -> Any:
    """Check whether the node's typed key still identifies a source."""
    node = MEMORY_NODE.c.source_id
    if kind == "message":
        return sa.exists().where(
            MESSAGES.c.id == sa.cast(node, sa.BigInteger), MESSAGES.c.hidden_at.is_(None),
        )
    if kind == "character":
        return sa.exists().where(CULTURE.c.key == node)
    if kind == "social":
        return sa.exists().where(_social_key() == node, ~_hidden(SOCIAL_ITEM))
    if kind == "profile_line":
        return sa.exists().where(
            PROFILE_LINE.c.id == sa.cast(node, pg.UUID(as_uuid=False)),
            PROFILE_LINE.c.state != "hidden",
        )
    table = {"note": NOTE, "memo": MEMO, "lesson": LESSON, "event": EVENTS}[kind]
    return sa.exists().where(table.c.id == sa.cast(node, pg.UUID(as_uuid=False)))


async def _stale(conn: AsyncConnection, kind: str) -> list[str]:
    return list((await conn.execute(
        sa.select(MEMORY_NODE.c.source_id)
        .where(MEMORY_NODE.c.kind == kind, ~_source_of(kind))
        .order_by(MEMORY_NODE.c.source_id)
    )).scalars())


async def _episode_keys(
    conn: AsyncConnection, kind: str, *, lock: bool = True,
) -> tuple[set[str], set[str]]:
    """Compare current and indexed episode keys, optionally locking against a build switch."""
    build: int | None
    if lock:
        try:
            build = await _current_build(conn)
        except _NoCurrentBuildError:
            build = None
    else:
        build = (await conn.execute(
            sa.select(ROLLUP_BUILD.c.id).where(ROLLUP_BUILD.c.status == "current")
        )).scalar_one_or_none()
    current = set() if build is None else {e.key for e in await _episodes(conn, kind, build, None)}
    held = set((await conn.execute(
        sa.select(MEMORY_NODE.c.source_id).where(MEMORY_NODE.c.kind == kind)
    )).scalars())
    return current, held


async def _queue_length(conn: AsyncConnection) -> int:
    return int((await conn.execute(
        sa.select(sa.func.count()).select_from(MEMORY_PROJECTION_QUEUE)
    )).scalar_one())


async def _set_state(conn: AsyncConnection, **values: Any) -> None:
    """Upsert the state row because restores can omit it."""
    stmt = pg_insert(MEMORY_INDEX_STATE).values(id=True, **values)
    await conn.execute(stmt.on_conflict_do_update(
        index_elements=[MEMORY_INDEX_STATE.c.id], set_=values,
    ))


async def rebuild(
    engine: AsyncEngine, *, dry_run: bool = False, batch: int = REBUILD_BATCH,
    metrics: Any = None,
) -> RebuildReport:
    """Rebuild in locked batches and recheck hidden or deleted sources to catch
    concurrent withdrawals. Interrupted builds remain partial and can restart.
    Dry runs count without writing."""
    if dry_run:
        return await _count(engine)
    lock = await engine.connect()
    try:
        held = (await lock.execute(
            sa.select(sa.func.pg_try_advisory_lock(REBUILD_LOCK_KEY))
        )).scalar_one()
        await lock.commit()
        if not held:
            raise RebuildRefusedError(
                "another `nora memory rebuild` holds the advisory lock "
                f"{REBUILD_LOCK_KEY:#x} (pg_locks: locktype = 'advisory'); "
                "wait for it to finish"
            )
        try:
            return await _rebuild(engine, batch=batch, metrics=metrics)
        finally:
            await lock.execute(sa.select(sa.func.pg_advisory_unlock(REBUILD_LOCK_KEY)))
            await lock.commit()
    except BaseException:
        # A pooled connection keeps a session lock: never hand one back that might still hold it.
        await lock.invalidate()
        raise
    finally:
        await lock.close()


async def _rebuild(engine: AsyncEngine, *, batch: int, metrics: Any) -> RebuildReport:
    now = sa.func.clock_timestamp()
    async with engine.begin() as conn:
        await _set_state(conn, status="building", started_at=now, finished_at=None)
    projected: dict[str, int] = {}
    dropped: dict[str, int] = {}
    for kind, key, where in _sources():
        projected[kind] = 0
        last: Any = None
        while True:
            async with engine.begin() as conn:
                ids = list((await conn.execute(
                    sa.select(key)
                    .where(*where, *([] if last is None else [key > last]))
                    .order_by(key).limit(batch)
                )).scalars())
                for sid in ids:
                    await project(conn, kind, sid, metrics=metrics)
            if not ids:
                break
            projected[kind] += len(ids)
            last = ids[-1]
    async with engine.begin() as conn:
        if await _has_current_build(conn):
            await reproject_episodes(conn, metrics=metrics)
    for kind in _EPISODES:
        async with engine.begin() as conn:
            current, held = await _episode_keys(conn, kind)
            stale = sorted(held - current)
            if stale:
                # Not the current build's (or no build is current): no node.
                await drop(conn, kind, stale, metrics=metrics)
        projected[kind] = len(current)
        dropped[kind] = len(stale)
    for kind, _, _ in _sources():
        async with engine.begin() as conn:
            stale = await _stale(conn, kind)
        dropped[kind] = len(stale)
        for i in range(0, len(stale), batch):
            async with engine.begin() as conn:
                for sid in stale[i:i + batch]:
                    await project(conn, kind, sid, metrics=metrics)
    async with engine.begin() as conn:
        queued = await _queue_length(conn)
    tried = 0
    while tried < queued:
        async with engine.begin() as conn:
            n = await drain_queue(conn, limit=min(batch, queued - tried), metrics=metrics)
        if n == 0:
            break
        tried += n
    # Last: a hub no edge reaches is not written by a rebuild from empty, so
    # one left behind (a re-attribution, a pre-S4 delete) goes.
    for kind in HUB_KINDS:
        async with engine.begin() as conn:
            dropped[kind] = await _drop_orphan_hubs(conn, kind)
    async with engine.begin() as conn:
        unprojected = await _queue_length(conn)
        await _set_state(conn, status="complete", finished_at=now, unprojected=unprojected)
    return RebuildReport(projected, dropped, unprojected, dry_run=False)


async def _has_current_build(conn: AsyncConnection) -> bool:
    return bool((await conn.execute(
        sa.select(sa.exists().where(ROLLUP_BUILD.c.status == "current"))
    )).scalar())


async def _count(engine: AsyncEngine) -> RebuildReport:
    """What `rebuild` would project and drop, read in one transaction."""
    projected: dict[str, int] = {}
    dropped: dict[str, int] = {}
    async with engine.connect() as conn:
        for kind, key, where in _sources():
            projected[kind] = int((await conn.execute(
                sa.select(sa.func.count(key)).where(*where)
            )).scalar_one())
            dropped[kind] = len(await _stale(conn, kind))
        for kind in _EPISODES:
            current, held = await _episode_keys(conn, kind, lock=False)
            projected[kind] = len(current)
            dropped[kind] = len(held - current)
        for kind in HUB_KINDS:
            dropped[kind] = int((await conn.execute(
                sa.select(sa.func.count()).select_from(MEMORY_NODE).where(
                    MEMORY_NODE.c.kind == kind, ~_touched(),
                )
            )).scalar_one())
        unprojected = await _queue_length(conn)
    return RebuildReport(projected, dropped, unprojected, dry_run=True)


# --- the vectors ----------------------------------------------------------

def _embeddable() -> list[Any]:
    """Include attachments with bytes even if they have no searchable text."""
    node = MEMORY_NODE.c
    return [
        MEMORY_NODE_EMBEDDABLE,
        sa.or_(node.text != "", node.kind.in_(ATTACHMENT_KINDS)),
    ]


@dataclass(frozen=True, slots=True)
class Embeddable:
    """A node the worker is to embed: what it is embedded from, never more."""

    id: int
    kind: str
    source_id: str
    text: str
    sha256: str | None


async def embed_pick(
    conn: AsyncConnection, *, limit: int, now_ms: int, media: bool = True,
) -> list[Embeddable]:
    """Prefer the fewest failures and then newest eligible nodes so repeated
    failures cannot starve new work."""
    rows = await conn.execute(_pick_statement(limit=limit, now_ms=now_ms, media=media))
    return [Embeddable(r.id, r.kind, r.source_id, r.text, r.sha256) for r in rows]


def _pick_statement(*, limit: int, now_ms: int, media: bool) -> sa.Select[Any]:
    """`embed_pick`'s query, apart so a test can ask the planner about it."""
    node = MEMORY_NODE.c
    where = [
        node.embedding.is_(None), *_embeddable(),
        embed_due(node, now_ms),
    ]
    if not media:
        where.append(node.kind.not_in(ATTACHMENT_KINDS))
    return (
        sa.select(node.id, node.kind, node.source_id, node.text, node.sha256)
        .where(*where)
        .order_by(node.embed_attempts, node.id.desc())
        .limit(limit)
    )


def _same_input(item: Embeddable, by_bytes: bool) -> Any:
    """Reject worker results after edits to avoid attaching stale vectors to new content."""
    node = MEMORY_NODE.c
    same = node.sha256 == item.sha256 if by_bytes else node.text == item.text
    return sa.and_(node.id == item.id, same)


async def embed_store(
    conn: AsyncConnection, item: Embeddable, *, vector: list[float], model: str,
    now_ms: int, by_bytes: bool,
) -> bool:
    """Store `item`'s vector, the fingerprint it was made with and what it
    was made from. False if the node changed (or went) while it was being
    embedded: the worker finds it again, unembedded."""
    result = await conn.execute(
        sa.update(MEMORY_NODE).where(_same_input(item, by_bytes)).values(
            embedding=vector, embedding_model=model, embedded_at=now_ms,
            embed_attempts=0, embed_error=None, embed_input="bytes" if by_bytes else "text",
        )
    )
    return bool(result.rowcount)


async def embed_failed(
    conn: AsyncConnection, item: Embeddable, *, error: str, now_ms: int, by_bytes: bool,
    counts: bool = True,
) -> int:
    """Back off unchanged input and return its attempt count, or zero after an edit.
    Record only the error class. An outage backs a node off but never to the attempt cap;
    only a failure of the input itself can reach it."""
    attempts = failed_attempts(MEMORY_NODE.c.embed_attempts, counts=counts)
    result = (await conn.execute(
        sa.update(MEMORY_NODE).where(_same_input(item, by_bytes)).values(
            embedding=None, embedding_model=None, embedded_at=now_ms,
            embed_attempts=attempts, embed_error=error[:80],
            embed_input="bytes" if by_bytes else "text",
        ).returning(MEMORY_NODE.c.embed_attempts)
    )).scalar_one_or_none()
    return int(result or 0)


def _clearable(keep_model: str | None) -> Any:
    node = MEMORY_NODE.c
    if keep_model is None:
        return sa.or_(
            node.embedding.isnot(None), node.embed_attempts > 0, node.embedding_model.isnot(None),
        )
    return sa.and_(node.embedding.isnot(None), node.embedding_model.is_distinct_from(keep_model))


async def clear_embeddings(
    conn: AsyncConnection, *, keep_model: str | None = None, dry_run: bool = False,
) -> int:
    """Reset vectors and retry state, including exhausted attempts. Optionally
    preserve the selected model's vectors."""
    if dry_run:
        return int((await conn.execute(
            sa.select(sa.func.count()).select_from(MEMORY_NODE).where(_clearable(keep_model))
        )).scalar_one())
    result = await conn.execute(
        sa.update(MEMORY_NODE).where(_clearable(keep_model)).values(
            embedding=None, embedding_model=None, embedded_at=None,
            embed_attempts=0, embed_error=None, embed_input=None,
        )
    )
    return int(result.rowcount or 0)


class EmbedCounts(NamedTuple):
    """Count current vectors, pending work and failed attempts across eligible live
    nodes."""

    embedded: int
    pending: int
    failing: int
    given_up: int
    empty: int = 0
    fresh: int = 0


async def embed_counts(
    conn: AsyncConnection, model: str, *where: sa.ColumnElement[bool],
    fresh_seconds: float = 0.0,
) -> EmbedCounts:
    """Count coverage within the requested scope. Use the database clock for
    freshness because it also sets owed_since."""
    node = MEMORY_NODE.c
    # IS NOT DISTINCT FROM, so a NULL model is «not current», never NULL.
    current = sa.and_(
        node.embedding.isnot(None), node.embedding_model.is_not_distinct_from(model),
    )
    given_up = node.embed_attempts >= EMBED_MAX_ATTEMPTS
    # A NULL `embed_error` is not `empty`: IS DISTINCT FROM, never `!=`.
    owed = sa.and_(~current, ~given_up, node.embed_error.is_distinct_from("empty"))
    since = sa.func.clock_timestamp() - sa.bindparam(
        None, timedelta(seconds=max(0.0, fresh_seconds)), type_=sa.Interval,
    )
    row = (await conn.execute(
        sa.select(
            sa.func.count().filter(current),
            sa.func.count().filter(~current),
            sa.func.count().filter(sa.and_(~current, node.embed_attempts > 0)),
            sa.func.count().filter(sa.and_(~current, given_up)),
            sa.func.count().filter(sa.and_(~current, ~given_up, node.embed_error == "empty")),
            sa.func.count().filter(sa.and_(owed, node.text != "", node.owed_since > since)),
        ).where(*_embeddable(), *where)
    )).one()
    return EmbedCounts(*(int(v) for v in row))


# --- an eval sandbox's vectors ----------------------------------------------


class _Source(NamedTuple):
    id: int
    kind: str
    text: str
    sha256: str | None
    embed_input: str


def _input_key(kind: str, text: str, sha256: str | None) -> str:
    """Match attachments by file identity and other nodes by text."""
    return (sha256 or "") if kind in ATTACHMENT_KINDS else text


def _adoptable(node: Any, source: _Source) -> bool:
    """Permit reuse of a text-derived attachment vector only when its reading also matches."""
    if node.kind in ATTACHMENT_KINDS:
        return source.kind in ATTACHMENT_KINDS and (
            source.embed_input == "bytes" or node.text == source.text
        )
    return source.kind not in ATTACHMENT_KINDS and source.embed_input == "text"


async def adopt_worker_state(
    source: AsyncConnection, target: AsyncConnection, *, model: str, batch: int = 500,
) -> None:
    """Reuse worker results only for identical inputs on unembedded target nodes.
    Preserve failure state as well as successful vectors."""
    node = MEMORY_NODE.c
    held = sa.and_(node.embedding.isnot(None), node.embedding_model == model)
    terminal = sa.and_(
        node.embedding.is_(None),
        sa.or_(node.embed_attempts >= EMBED_MAX_ATTEMPTS, node.embed_error == "empty"),
    )
    by_input: dict[str, list[_Source]] = {}
    for r in await source.execute(
        sa.select(node.id, node.kind, node.text, node.sha256, node.embed_input)
        .where(sa.or_(held, terminal), node.embed_input.isnot(None))
        # A vector before a failure, then the oldest: one choice per input.
        .order_by(sa.case((held, 0), else_=1), node.id)
    ):
        row = _Source(*r)
        by_input.setdefault(_input_key(row.kind, row.text, row.sha256), []).append(row)
    adopted: dict[int, list[int]] = {}
    for t in await target.execute(
        sa.select(node.id, node.kind, node.text, node.sha256).where(
            node.embedding.is_(None), node.embed_attempts == 0, *_embeddable(),
        )
    ):
        candidates = by_input.get(_input_key(t.kind, t.text, t.sha256), ())
        match = next((r for r in candidates if _adoptable(t, r)), None)
        if match is not None:
            adopted.setdefault(match.id, []).append(t.id)
    ids = list(adopted)
    for i in range(0, len(ids), batch):
        for r in await source.execute(
            sa.select(
                node.id, node.embed_input, sa.cast(node.embedding, sa.Text).label("vector"),
                node.embedding_model, node.embedded_at, node.embed_attempts, node.embed_error,
            ).where(node.id.in_(ids[i:i + batch]))
        ):
            await target.execute(
                sa.update(MEMORY_NODE).where(node.id.in_(adopted[r.id])).values(
                    embedding=(
                        None if r.vector is None
                        else sa.cast(sa.literal(r.vector, sa.Text), HALFVEC(EMBEDDING_DIMENSIONS))
                    ),
                    embedding_model=r.embedding_model, embedded_at=r.embedded_at,
                    embed_attempts=r.embed_attempts, embed_error=r.embed_error,
                    embed_input=r.embed_input,
                )
            )
    await _adopt_owed_since(source, target, model=model)


async def _adopt_owed_since(
    source: AsyncConnection, target: AsyncConnection, *, model: str,
) -> None:
    """Preserve outstanding wait times so a sandbox cannot make overdue work look recent."""
    node = MEMORY_NODE.c
    bound = sa.func.least(node.projected_at, sa.func.to_timestamp(node.at_ms / 1000.0))
    has = bool((await source.execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'memory_node' "
        "AND column_name = 'owed_since')"
    ))).scalar_one())
    since = node.owed_since if has else bound
    owing = sa.and_(
        sa.or_(node.embedding.is_(None), node.embedding_model.is_distinct_from(model)),
        node.embed_attempts < EMBED_MAX_ATTEMPTS, node.embed_error.is_distinct_from("empty"),
        *_embeddable(),
    )
    owed: dict[tuple[bool, str], Any] = {}
    for r in await source.execute(
        sa.select(node.kind, node.text, node.sha256, since.label("since")).where(owing)
    ):
        key = (r.kind in ATTACHMENT_KINDS, _input_key(r.kind, r.text, r.sha256))
        if key not in owed or r.since < owed[key]:
            owed[key] = r.since
    unadopted = sa.and_(node.embedding.is_(None), node.embed_attempts == 0, *_embeddable())
    await target.execute(
        sa.update(MEMORY_NODE).where(unadopted)
        .values(owed_since=sa.func.least(node.owed_since, bound))
    )
    by_since: dict[Any, list[int]] = {}
    for t in await target.execute(
        sa.select(node.id, node.kind, node.text, node.sha256).where(unadopted)
    ):
        found = owed.get((t.kind in ATTACHMENT_KINDS, _input_key(t.kind, t.text, t.sha256)))
        if found is not None:
            by_since.setdefault(found, []).append(t.id)
    for value, ids in by_since.items():
        await target.execute(
            sa.update(MEMORY_NODE).where(node.id.in_(ids)).values(owed_since=value)
        )


# --- an eval sandbox's index, built once and applied again ------------------

# Exclude wall-clock values when comparing builds because applying the image supplies
# those separately.
_IMAGE_NODE_COLUMNS = (
    "kind", "source_id", "unit", "origin_room", "persons", "exclude_persons", "lineage",
    "sha256", "text", "at_ms", "state", "embedding_model", "embedded_at", "embed_attempts",
    "embed_error", "embed_input",
)
_IMAGE_EDGE_COLUMNS = ("src_kind", "src_id", "rel", "dst_kind", "dst_id", "provenance")
_IMAGE_QUEUE_COLUMNS = ("kind", "source_id", "attempts", "last_error")


@dataclass(frozen=True, slots=True)
class IndexImage:
    """Deterministic snapshot of the four index tables without wall-clock columns."""

    #: `_IMAGE_NODE_COLUMNS`, the vector as text (None when absent), then the
    #: row id; in id order, the order a build wrote them.
    nodes: tuple[tuple[Any, ...], ...]
    edges: tuple[tuple[Any, ...], ...]
    queue: tuple[tuple[Any, ...], ...]
    #: `memory_index_state`'s status and unprojected count, or ("never", 0).
    status: str
    unprojected: int
    #: `memory_node`'s id sequence: (last_value, is_called), so the next node
    #: a turn's write projects takes the id it would after a build.
    sequence: tuple[int, bool] = (1, False)


def image_digest(image: IndexImage) -> str:
    """A sha256 over the whole image, so only a hash and counts ever leave it."""
    import hashlib
    import json

    blob = json.dumps(
        [image.nodes, image.edges, image.queue, image.status, image.unprojected,
         image.sequence],
        sort_keys=True, default=str, separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode()).hexdigest()


async def index_image(conn: AsyncConnection) -> IndexImage:
    """`conn`'s index as an `IndexImage`."""
    node, edge, queue = MEMORY_NODE.c, MEMORY_EDGE.c, MEMORY_PROJECTION_QUEUE.c
    nodes = tuple(sorted(
        (tuple(r) for r in await conn.execute(sa.select(
            *(node[c] for c in _IMAGE_NODE_COLUMNS),
            sa.cast(node.embedding, sa.Text).label("vector"), node.id,
        ))),
        key=lambda r: r[-1],
    ))
    edges = tuple(sorted(tuple(r) for r in await conn.execute(
        sa.select(*(edge[c] for c in _IMAGE_EDGE_COLUMNS))
    )))
    queued = tuple(sorted(
        (tuple(r) for r in await conn.execute(
            sa.select(*(queue[c] for c in _IMAGE_QUEUE_COLUMNS))
        )),
        key=lambda r: (r[0], r[1]),
    ))
    state = (await conn.execute(
        sa.select(MEMORY_INDEX_STATE.c.status, MEMORY_INDEX_STATE.c.unprojected)
    )).first()
    status, unprojected = ("never", 0) if state is None else (str(state[0]), int(state[1]))
    # NULL until the sequence has handed out a value: (1, False), its start.
    last = (await conn.execute(sa.text(
        "SELECT pg_sequence_last_value(pg_get_serial_sequence('memory_node', 'id')::regclass)"
    ))).scalar_one()
    seq = (1, False) if last is None else (int(last), True)
    return IndexImage(
        nodes, edges, queued, status, unprojected, seq,
    )


async def apply_index_image(
    source: AsyncConnection, target: AsyncConnection, image: IndexImage, *, model: str,
) -> None:
    """Populate a sandbox with the rebuilt index image and adopt matching worker
    state from the source."""
    node, edge = MEMORY_NODE.c, MEMORY_EDGE.c
    wanted = {(r[0], r[1]) for r in image.nodes}
    extra = [
        r.id for r in await target.execute(sa.select(node.id, node.kind, node.source_id))
        if (r.kind, r.source_id) not in wanted
    ]
    for i in range(0, len(extra), _CHUNK):
        await target.execute(sa.delete(MEMORY_NODE).where(node.id.in_(extra[i:i + _CHUNK])))
    params = {c: sa.bindparam(f"p_{c}", type_=MEMORY_NODE.c[c].type) for c in _IMAGE_NODE_COLUMNS}
    stmt = pg_insert(MEMORY_NODE).values(
        **params,
        id=sa.bindparam("p_id", type_=sa.BigInteger),
        embedding=sa.cast(sa.bindparam("p_vector", type_=sa.Text), HALFVEC(EMBEDDING_DIMENSIONS)),
    )
    changed = _input_changed(stmt.excluded.text, stmt.excluded.sha256)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_memory_node_kind_source",
        set_={
            **{c: stmt.excluded[c] for c in _IMAGE_NODE_COLUMNS if c not in ("kind", "source_id")},
            "embedding": stmt.excluded.embedding,
            "projected_at": sa.func.clock_timestamp(),
            "owed_since": _cleared_when(changed)["owed_since"],
        },
    )
    rows = [
        {**{f"p_{c}": v for c, v in zip(_IMAGE_NODE_COLUMNS, r[:-2], strict=True)},
         "p_vector": r[-2], "p_id": r[-1]}
        for r in image.nodes
    ]
    for i in range(0, len(rows), _CHUNK):
        await target.execute(stmt, rows[i:i + _CHUNK])
    edges = set(image.edges)
    key = sa.tuple_(*(edge[c] for c in _IMAGE_EDGE_COLUMNS[:5]))
    stale = [
        tuple(r)[:5]
        for r in await target.execute(sa.select(*(edge[c] for c in _IMAGE_EDGE_COLUMNS)))
        if tuple(r) not in edges
    ]
    for i in range(0, len(stale), _CHUNK):
        await target.execute(sa.delete(MEMORY_EDGE).where(key.in_(stale[i:i + _CHUNK])))
    await _insert_edges(target, list(image.edges))
    await target.execute(sa.delete(MEMORY_PROJECTION_QUEUE))
    if image.queue:
        await target.execute(pg_insert(MEMORY_PROJECTION_QUEUE).values([
            dict(zip(_IMAGE_QUEUE_COLUMNS, r, strict=True)) for r in image.queue
        ]))
    now = sa.func.clock_timestamp()
    await _set_state(
        target, status=image.status, started_at=now, finished_at=now,
        unprojected=image.unprojected,
    )
    await target.execute(
        sa.text("SELECT setval(pg_get_serial_sequence('memory_node', 'id'), :v, :called)"),
        {"v": image.sequence[0], "called": image.sequence[1]},
    )
    await _adopt_owed_since(source, target, model=model)
