"""Read the claims a person can inspect and correct on the portal."""

from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import held_before
from nora.domain.acquaintances import Before
from nora.domain.lineage import ACQUAINTANCE, Lineage, split_room
from nora.infra.sql.cognitive_graph_schema import CLAIM, DISPUTE, EDGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.graph_revocations import visible_message_parent
from nora.infra.sql.record_store import transcript_select
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGES
from nora.memory.adapters.graph_row_render import render_graph_content
from nora.memory.adapters.query_engine_holdings import media_shown
from nora.memory.app.subject_claims import _SHOWN_PARTS
from nora.memory.domain.matters import MATTERS
from nora.memory.domain.operations import MemoryOperationKind
from nora.memory.domain.operator_changes import DATED_PART, HANGS_BY
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.sightings import SIGHTING_PART

_OWN_DISPUTE = DISPUTE.alias("own_dispute")
_CLAIM_REGISTRY = REGISTRY.alias("claim_registry")
#: Each room's key and kind, by its key and by its bare conversation id.
_Kinds = dict[str, tuple[str, str]]


@dataclass(frozen=True, slots=True)
class ClaimRows:
    """Which claim rows a person may see or act on: the rows to select from and the predicate.
    The claims read and the locked check of a dispute or forget evaluate the same one."""

    source: sa.FromClause
    allowed: sa.ColumnElement[bool]


def _about(person: str) -> sa.ColumnElement[bool]:
    return sa.and_(
        sa.any_(CLAIM.c.identities) == person, CLAIM.c.exposure == "external",
        CLAIM.c.state != "superseded",
    )


def readable_claims(viewer: str) -> ClaimRows:
    """The claims the claims read shows `viewer`, before its room and lineage rules."""
    # A sighting is never shown there, and one person can have any number of them.
    return ClaimRows(CLAIM, sa.and_(
        _about(viewer), visible_to_reads(CLAIM), CLAIM.c.part != SIGHTING_PART))


def actionable_claims(kind: MemoryOperationKind, actor: str) -> ClaimRows:
    """The state part of `can_act`: a claim the read shows `actor`, or for a forget one that
    `actor`'s own visible dispute of this very id hid; in both, one the list shows (the read
    itself returns `grade` rows) and no revision of which is forgotten."""
    source: sa.FromClause = CLAIM
    shown = visible_to_reads(CLAIM)
    if kind == "forget":
        registry, dispute = _CLAIM_REGISTRY.c, _OWN_DISPUTE.c
        source = CLAIM.outerjoin(_CLAIM_REGISTRY, sa.and_(
            registry.unit == CLAIM.c.unit, registry.id == CLAIM.c.id, registry.state == "live",
        )).outerjoin(_OWN_DISPUTE, sa.and_(
            dispute.unit == CLAIM.c.unit, dispute.claim_id == CLAIM.c.id,
            dispute.author == actor,
        ))
        shown = sa.or_(shown, sa.and_(
            CLAIM.c.state == "hidden", registry.id.is_not(None), dispute.id.is_not(None),
            visible_to_reads(_OWN_DISPUTE),
        ))
    return ClaimRows(source, sa.and_(
        _about(actor), shown, CLAIM.c.part.in_(tuple(_SHOWN_PARTS)),
        ~sa.func.nora_graph_claim_forgotten(CLAIM.c.unit, CLAIM.c.id),
    ))


@dataclass(frozen=True, slots=True)
class _Acting:
    kind: MemoryOperationKind
    claim_id: str


class SqlSubjectClaims:
    def __init__(self, engine: AsyncEngine, access: IdentityAccess | None = None) -> None:
        self._engine = engine
        self._access = access

    async def _dm_holder(
        self, origin: str, cache: dict[str, str | None],
    ) -> str | None:
        if self._access is None:
            return None
        if origin not in cache:
            platform, conversation = split_room(origin)
            try:
                cache[origin] = (
                    await self._access.direct_holder(platform, conversation)
                    if platform is not None else None
                )
            except Exception as exc:
                raise RetrievalUnavailableError("access_view_unavailable") from exc
        return cache[origin]

    async def can_act(
        self, *, kind: MemoryOperationKind, actor: str, unit: str, claim_id: str,
        viewer_rooms: Collection[tuple[str, str]],
    ) -> bool:
        """Whether `actor` may dispute or forget this claim now: `actionable_claims` and the
        read's room and lineage rules. Answers no content."""
        return bool(await self.read(
            unit=unit, viewer=actor, viewer_rooms=viewer_rooms,
            acting=_Acting(kind, claim_id),
        ))

    async def read(
        self, *, unit: str, viewer: str, viewer_rooms: Collection[tuple[str, str]],
        acting: _Acting | None = None, newest: int | None = None,
    ) -> tuple[dict[str, Any], ...]:
        """What `viewer` may read of the claims about them, oldest first; with `newest`, the
        newest of them alone, so nothing is asked about the evidence of the others."""
        # design/cognition/claims.md:60 gives the subject this inspection read.
        # `acting` is `can_act`'s alone: this select is the one pinned claims read.
        rows = (
            readable_claims(viewer) if acting is None
            else actionable_claims(acting.kind, viewer)
        )
        try:
            before = await held_before(self._access, unit, viewer)
        except Exception as exc:
            raise RetrievalUnavailableError("access_view_unavailable") from exc
        if before.lines_unread:  # Any message that is cited here may be a closed one.
            raise RetrievalUnavailableError("access_view_unavailable")
        # What the operator only dated was still told when it was told.
        told = sa.func.coalesce(CLAIM.c.occurred_at, CLAIM.c.asserted_at)
        async with self._engine.connect() as raw:
            conn = await raw.execution_options(isolation_level="REPEATABLE READ")
            claims = (await conn.execute(sa.select(
                CLAIM.c.id, CLAIM.c.part, CLAIM.c.content, CLAIM.c.reasoning,
                CLAIM.c.origin_room, CLAIM.c.lineage, CLAIM.c.state, told.label("asserted_at"),
                CLAIM.c.prediction, CLAIM.c.window_end, CLAIM.c.grade, CLAIM.c.confidence,
                CLAIM.c.valid_from, CLAIM.c.valid_to, CLAIM.c.sort,
                CLAIM.c.title, CLAIM.c.summary, CLAIM.c.attribute, CLAIM.c.value,
                _is_dm_origin(unit).label("room_kinds"),
            ).select_from(rows.source).where(
                CLAIM.c.unit == unit, rows.allowed,
                *(() if acting is None else (CLAIM.c.id == acting.claim_id,)),
            ).order_by(told, CLAIM.c.id))).mappings().all()
        # Asked with the connection given back: the answer takes one of its own from this pool.
        kinds = _room_kinds(claims[0]["room_kinds"]) if claims else {}
        visible = await self._visible(claims, viewer, viewer_rooms, kinds, before)
        if not visible or acting is not None:
            return tuple({"id": claim["id"]} for claim, _ in visible)
        chosen = visible
        links = await self._links(
            unit, [claim["id"] for claim, _ in visible], viewer, viewer_rooms, kinds, before)
        async with self._engine.connect() as raw:
            conn = await raw.execution_options(isolation_level="REPEATABLE READ")
            under = await _under(conn, unit, [claim for claim, _ in visible], links)
            # A matter is as new as what was last said in it, so it is never cut off its parts.
            said = {claim["id"]: claim["asserted_at"] for claim, _ in visible}
            for part, matter in under.items():
                said[matter] = max(said[matter], said[part])
            if newest is not None:
                chosen = sorted(visible, key=lambda row: (row[0]["id"] in under, row[0]["id"]))
                chosen = sorted(chosen, key=lambda row: said[row[0]["id"]], reverse=True)[:newest]
            ids = tuple(claim["id"] for claim, _ in chosen)
            citations = [row for row in (await conn.execute(
                _citations(unit, ids, viewer_rooms))).mappings()
                if row["target"] not in before.records]
            shows = await media_shown(conn, unit, {
                row["message"] for row in citations if row["message"] is not None})
            dispute_times = dict((await conn.execute(sa.select(
                DISPUTE.c.claim_id, sa.func.max(DISPUTE.c.asserted_at),
            ).where(
                DISPUTE.c.unit == unit, DISPUTE.c.claim_id.in_(ids),
                visible_to_reads(DISPUTE),
            ).group_by(DISPUTE.c.claim_id))).tuples().all())
            graded = await _guess_grades(conn, unit, claims)
        by_claim: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
        for citation in citations:
            entry = {"ref": citation["target"], "kind": "unknown"}
            if citation["message"] is not None:
                entry.update(kind="message", text=citation["body"], said_at=citation["ts"],
                             person_id=citation["person_id"],
                             shows=shows.get(citation["message"], {}))
            by_claim[citation["claim"]].append(entry)
        shown = {claim["id"]: claim["grade"] for claim, _ in visible}
        # A grade the viewer may not see leaves the guess it grades as it stands.
        grades = {guess: shown[grade] for guess, grade in graded if grade in shown}
        return tuple({
            **{k: v for k, v in claim.items() if k not in ("room_kinds", "lineage")},
            "dm_origin": origin_is_dm,
            "under": under.get(claim["id"]), "last_said": said[claim["id"]],
            "evidence": by_claim.get(claim["id"], []),
            "content": _content_text(claim["content"]),
            "grade": grades.get(claim["id"], claim["grade"]),
            "disputed_at": (
                dispute_times.get(claim["id"])
                if claim["state"] == "awaiting_weighing" else None
            ),
            "origin_room": _origin(claim["origin_room"], origin_is_dm, viewer_rooms),
        } for claim, origin_is_dm in chosen)

    async def _links(
        self, unit: str, claims: Sequence[str], viewer: str,
        viewer_rooms: Collection[tuple[str, str]], kinds: _Kinds, before: Before,
    ) -> frozenset[str]:
        """The links from `claims` to what they hang under, those that `viewer` may see."""
        e = EDGE.c
        async with self._engine.connect() as conn:
            links = (await conn.execute(sa.select(e.id, e.origin_room, e.lineage).where(
                e.unit == unit, e.src_id.in_(claims), e.type == HANGS_BY, e.state == "live",
                e.exposure == "external", visible_to_reads(EDGE)))).mappings().all()
        return frozenset(
            link["id"] for link, _ in await self._visible(
                links, viewer, viewer_rooms, kinds, before))

    async def _visible(
        self, claims: Sequence[sa.RowMapping], viewer: str,
        viewer_rooms: Collection[tuple[str, str]], kinds: _Kinds, before: Before,
    ) -> list[tuple[sa.RowMapping, bool]]:
        """The rows that `viewer` may see, each with whether its origin is direct."""
        holders: dict[str, str | None] = {}
        visible: list[tuple[sa.RowMapping, bool]] = []
        for claim in claims:
            origin, origin_is_dm = claim["origin_room"], False
            told_of = [entry.subject for entry in Lineage.from_json(claim["lineage"]).entries()
                       if entry.kind == ACQUAINTANCE]
            if told_of and before.unread:
                raise RetrievalUnavailableError("access_view_unavailable")
            if not before.permits(told_of, claim["id"]):
                continue
            for ref in _claim_rooms(origin, claim["lineage"]):
                room, kind = kinds.get(ref, (ref, None))
                holder = await self._dm_holder(room, holders)
                if kind is None and holder is None and split_room(room) in viewer_rooms:
                    kind = "group"
                # A room nothing shows to be shared may be another person's direct room.
                is_dm = kind != "group" or holder is not None
                if is_dm and holder != viewer:
                    break
                if ref == origin:
                    origin_is_dm = is_dm
            else:
                visible.append((claim, origin_is_dm))
        return visible


async def _under(
    conn: AsyncConnection, unit: str, claims: Sequence[sa.RowMapping], links: Collection[str],
) -> dict[str, str]:
    # The open matter among `claims` that each open situation of them hangs under, one step deep, as
    # in the list of threads.
    now = await conn.scalar(sa.select(sa.func.now()))
    open_ones = {row["id"] for row in claims if row["part"] == DATED_PART and row["state"] == "live"
                 and row["sort"] in MATTERS and (row["valid_to"] is None or row["valid_to"] > now)}
    if len(open_ones) < 2 or not links:
        return {}
    e, later = EDGE.c, CLAIM.alias("later").c
    # A link stays with the version of the matter that it was made to.
    hung = sa.select(e.src_id.label("part"), e.dst_id.label("id")).where(
        e.unit == unit, e.id.in_(links), e.src_id.in_(open_ones)).cte("hung", recursive=True)
    hung = hung.union(sa.select(hung.c.part, later.id).where(
        later.unit == unit, later.replaces == hung.c.id))
    rows = (await conn.execute(sa.select(hung.c.part, hung.c.id).where(
        hung.c.id.in_(open_ones), hung.c.id != hung.c.part).order_by(hung.c.id))).all()
    parts = {row.part for row in rows}
    return {row.part: row.id for row in reversed(rows) if row.id not in parts}


def _claim_rooms(origin: str | None, raw_lineage: Any) -> tuple[str, ...]:
    rooms: list[str] = []
    if origin is not None:
        rooms.append(origin)
    for entry in Lineage.from_json(raw_lineage, origin=origin).entries():
        if entry.origin is not None:
            rooms.append(entry.origin)
    return tuple(dict.fromkeys(rooms))


def _content_text(value: object) -> str:
    text = value.get("text") if isinstance(value, dict) else value
    return text if isinstance(text, str) else render_graph_content(value)


def _is_dm_origin(unit: str) -> sa.ColumnElement[Any]:
    """What tells a direct origin from a shared one: the kind of each of the unit's rooms."""
    # One step of an index to each room, then its newest visible line: never a scan of messages.
    msg, seen = MESSAGES.c, MESSAGES.alias("any_message").c
    key = (seen.conversation_id, seen.platform, seen.conversation_type)
    first = sa.select(*key).order_by(*key).limit(1).cte("room", recursive=True)
    after = sa.select(*key).where(sa.tuple_(*key) > sa.tuple_(*first.c)).order_by(
        *key).limit(1).lateral()
    rooms = first.union_all(sa.select(*after.c).select_from(first.join(after, sa.true())))
    room = rooms.c
    known = sa.select(msg.id).where(
        msg.unit == unit, msg.conversation_id == room.conversation_id,
        msg.platform == room.platform, msg.conversation_type == room.conversation_type,
        visible_message_parent()).order_by(msg.ts.desc()).limit(1).lateral()
    return sa.select(sa.func.array_agg(
        room.conversation_type + ":" + room.platform + ":" + room.conversation_id,
    )).select_from(rooms.join(known, sa.true())).scalar_subquery()


def _room_kinds(rooms: Iterable[str | None] | None) -> _Kinds:
    kinds: _Kinds = {}
    for entry in rooms or ():
        if entry is None:
            continue
        kind, _, room = entry.partition(":")
        for ref in (room, split_room(room)[1]):
            held = kinds.get(ref)
            # One id that names two rooms, or a room seen both ways, is never taken as shared.
            kinds[ref] = (room, kind if held in (None, (room, kind)) else "dm")
    return kinds


def _origin(ref: str | None, is_dm: bool, rooms: Collection[tuple[str, str]]) -> str | None:
    if ref is None:
        return None
    platform, conversation = split_room(ref)
    if platform is not None and (platform, conversation) in rooms:
        return ref
    return "direct message" if is_dm else "private room"


async def _guess_grades(
    conn: AsyncConnection, unit: str, claims: Sequence[sa.RowMapping],
) -> Sequence[tuple[str, str]]:
    # design/cognition/claims.md:18-23 puts the assessment on a separate claim.
    grades = {row["id"] for row in claims if row["part"] == "grade" and row["state"] == "live"}
    guesses = tuple(row["id"] for row in claims if row["part"] == "guess")
    if not grades or not guesses:
        return ()
    edge = EDGE.c
    links = await conn.execute(sa.select(edge.dst_id, edge.src_id).where(
        edge.unit == unit, edge.type == "grades", edge.state == "live",
        edge.dst_id.in_(guesses), edge.src_id.in_(tuple(grades)), visible_to_reads(EDGE),
    ).order_by(edge.asserted_at, edge.id))
    return links.tuples().all()


def _citations(
    unit: str, ids: Sequence[str], viewer_rooms: Collection[tuple[str, str]],
) -> sa.Select[Any]:
    """Resolve raw messages only in rooms the portal viewer belongs to now."""
    edge, msg = EDGE.c, MESSAGES.c
    cites = sa.select(
        edge.src_id.label("claim"), edge.dst_id.label("target"),
    ).where(
        edge.unit == unit, edge.src_id.in_(ids), edge.type == "cites", edge.state == "live",
        visible_to_reads(EDGE), ~sa.func.nora_graph_revoked(edge.unit, edge.dst_id),
    ).cte("claim_citations")
    messages = transcript_select().add_columns(msg.graph_id).where(
        msg.unit == unit, msg.graph_id.in_(sa.select(cites.c.target)),
        # design/cognition/boundaries.md:38-43 reserves raw evidence for its room.
        sa.tuple_(msg.platform, msg.conversation_id).in_(sorted(viewer_rooms)),
        msg.exposure == "external",
        visible_to_reads(MESSAGES),
        ~sa.exists(sa.select(MESSAGE_DELETE.c.id).where(MESSAGE_DELETE.c.message_id == msg.id)),
    ).subquery()
    visible = messages.c
    body = sa.case((visible.edit_ts.is_not(None), visible.edit_body), else_=visible.body)
    return sa.select(
        cites.c.claim, cites.c.target, visible.graph_id.label("message"),
        body.label("body"), visible.ts, visible.person_id,
    ).select_from(cites.outerjoin(
        messages, visible.graph_id == cites.c.target,
    )).order_by(cites.c.target)
