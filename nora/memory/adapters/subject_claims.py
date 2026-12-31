"""Read the claims a person can inspect and correct on the portal."""

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.clearance import Clearance
from nora.domain.lineage import split_room
from nora.infra.sql.cognitive_graph_schema import CLAIM, DISPUTE, EDGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.graph_time_schema import SHOWN_EXPOSURES
from nora.infra.sql.record_store import transcript_select
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGES
from nora.memory.adapters.graph_row_render import render_graph_content
from nora.memory.adapters.query_engine_holdings import media_shown
from nora.memory.adapters.retrieval_scope import RetrievalAccess, opted_out_rows, read_cause
from nora.memory.app.subject_claims import _SHOWN_PARTS
from nora.memory.domain.matters import MATTERS
from nora.memory.domain.operations import MemoryOperationKind
from nora.memory.domain.operator_changes import DATED_PART, HANGS_BY
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.sightings import SIGHTING_PART

_OWN_DISPUTE = DISPUTE.alias("own_dispute")
_CLAIM_REGISTRY = REGISTRY.alias("claim_registry")
_Row = TypeVar("_Row", bound=Mapping[Any, Any])


@dataclass(frozen=True, slots=True)
class ClaimRows:
    """Which claim rows a person may see or act on: the rows to select from and the predicate.
    The claims read and the locked check of a dispute or forget evaluate the same one."""

    source: sa.FromClause
    allowed: sa.ColumnElement[bool]


def _about(person: str) -> sa.ColumnElement[bool]:
    return sa.and_(
        sa.any_(CLAIM.c.identities) == person, CLAIM.c.exposure.in_(SHOWN_EXPOSURES),
        CLAIM.c.state != "superseded",
    )


def readable_claims(viewer: str) -> ClaimRows:
    """The claims about `viewer` that the claims read may list, before who may know them."""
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
    def __init__(self, engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy) -> None:
        self._engine = engine
        self._access = RetrievalAccess(access, lineage)

    async def can_act(
        self, *, kind: MemoryOperationKind, actor: str, unit: str, claim_id: str,
        viewer_rooms: Collection[tuple[str, str]], outside: bool = False,
    ) -> bool:
        """Whether `actor` may dispute or forget this claim now: `actionable_claims`, and what
        the read may show them. Answers no content."""
        return bool(await self.read(
            unit=unit, viewer=actor, viewer_rooms=viewer_rooms,
            acting=_Acting(kind, claim_id), outside=outside,
        ))

    async def read(
        self, *, unit: str, viewer: str, viewer_rooms: Collection[tuple[str, str]],
        acting: _Acting | None = None, newest: int | None = None, outside: bool = False,
    ) -> tuple[dict[str, Any], ...]:
        """What `viewer` may read of the claims about them, oldest first, or the `newest` alone. A
        room is named, and what was said there quoted, only where it is one of `viewer_rooms`;
        `outside` leaves out what may not leave Nora."""
        # design/cognition/claims.md «Disputes, deletion and decay» gives the subject this read.
        # `acting` is `can_act`'s alone: this select is the one pinned claims read.
        rows = (
            readable_claims(viewer) if acting is None
            else actionable_claims(acting.kind, viewer)
        )
        clearance = await self._access.of_oneself(unit, viewer)
        exposures = SHOWN_EXPOSURES
        if outside:
            clearance, exposures = clearance.for_outside(), ("external",)
        if clearance.before.lines_unread:  # Any message that is cited here may be a closed one.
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
            ).select_from(rows.source).where(
                CLAIM.c.unit == unit, rows.allowed, _within(clearance),
                CLAIM.c.exposure.in_(exposures),
                *(() if acting is None else (CLAIM.c.id == acting.claim_id,)),
            ).order_by(told, CLAIM.c.id))).mappings().all()
        # Asked with the connection given back: the answer takes one of its own from this pool.
        visible = await self._of_nobody_off(_shown(claims, clearance, "claim"))
        if not visible or acting is not None:
            return tuple({"id": claim["id"]} for claim in visible)
        chosen = visible
        async with self._engine.connect() as raw:
            conn = await raw.execution_options(isolation_level="REPEATABLE READ")
            links = await _links(conn, unit, [claim["id"] for claim in visible], clearance,
                                 EDGE.c.type == HANGS_BY, EDGE.c.exposure.in_(exposures))
            under = await _under(conn, unit, visible, links)
            # A matter is as new as what was last said in it, so it is never cut off its parts.
            said = {claim["id"]: claim["asserted_at"] for claim in visible}
            for part, matter in under.items():
                said[matter] = max(said[matter], said[part])
            if newest is not None:
                chosen = sorted(visible, key=lambda row: (row["id"] in under, row["id"]))
                chosen = sorted(chosen, key=lambda row: said[row["id"]], reverse=True)[:newest]
            ids = tuple(claim["id"] for claim in chosen)
            cites = await _links(conn, unit, ids, clearance, EDGE.c.type == "cites")
            citations = _quoted((await conn.execute(
                _citations(unit, cites, viewer_rooms))).mappings().all(), clearance)
            shows = await media_shown(conn, unit, {
                row["message"] for row in citations if row["message"] is not None}, clearance)
            dispute_times = dict((await conn.execute(sa.select(
                DISPUTE.c.claim_id, sa.func.max(DISPUTE.c.asserted_at),
            ).where(
                DISPUTE.c.unit == unit, DISPUTE.c.claim_id.in_(ids),
                visible_to_reads(DISPUTE),
            ).group_by(DISPUTE.c.claim_id))).tuples().all())
            graded = await _guess_grades(conn, unit, visible, clearance)
        by_claim: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
        for citation in citations:
            entry = {"ref": citation["target"], "kind": "unknown"}
            if citation["message"] is not None:
                entry.update(kind="message", text=citation["body"], said_at=citation["ts"],
                             person_id=citation["person_id"],
                             shows=shows.get(citation["message"], {}))
            by_claim[citation["claim"]].append(entry)
        shown = {claim["id"]: claim["grade"] for claim in visible}
        grades = {guess: shown[grade] for guess, grade in graded}
        return tuple({
            **{k: v for k, v in claim.items() if k != "lineage"},
            "dm_origin": claim["origin_room"] in clearance.here,
            "under": under.get(claim["id"]), "last_said": said[claim["id"]],
            "evidence": by_claim.get(claim["id"], []),
            "content": _content_text(claim["content"]),
            "grade": grades.get(claim["id"], claim["grade"]),
            "disputed_at": (
                dispute_times.get(claim["id"])
                if claim["state"] == "awaiting_weighing" else None
            ),
            "origin_room": _origin(
                claim["origin_room"], claim["origin_room"] in clearance.here, viewer_rooms),
        } for claim in chosen)

    async def _of_nobody_off(self, claims: list[sa.RowMapping]) -> list[sa.RowMapping]:
        """`claims` without those that rest on a post of somebody who let no posts be read."""
        try:
            off = await opted_out_rows(
                self._access.access, {claim["id"]: (dict(claim), False) for claim in claims}, {})
        except Exception as exc:
            raise RetrievalUnavailableError(read_cause(exc)) from exc
        return [claim for claim in claims if claim["id"] not in off]


def _within(clearance: Clearance) -> sa.ColumnElement[bool]:
    """Claims from a room that is open, or from none, where only their sources can tell."""
    room = CLAIM.c.origin_room
    return sa.or_(room.is_(None), room.in_(sorted(clearance.rooms)))


def _shown(
    rows: Sequence[_Row], clearance: Clearance, source: str,
) -> list[_Row]:
    """Those of `rows` that `clearance` permits. Raises for one closed as nobody could look."""
    shown = []
    for row in rows:
        about = {"origin": row["origin_room"], "source": source, "record": row["id"]}
        if clearance.permits(row["lineage"], **about):
            shown.append(row)
        elif clearance.unsure(row["lineage"], **about):
            raise RetrievalUnavailableError("access_view_unavailable")
    return shown


async def _links(
    conn: AsyncConnection, unit: str, claims: Sequence[str], clearance: Clearance,
    *kind: sa.ColumnElement[bool],
) -> frozenset[str]:
    """The links of one `kind` from `claims` that may be shown."""
    e = EDGE.c
    links = (await conn.execute(sa.select(e.id, e.origin_room, e.lineage).where(
        e.unit == unit, e.src_id.in_(claims), *kind, e.state == "live",
        visible_to_reads(EDGE)))).mappings().all()
    return frozenset(link["id"] for link in _shown(links, clearance, "edge"))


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


def _content_text(value: object) -> str:
    text = value.get("text") if isinstance(value, dict) else value
    return text if isinstance(text, str) else render_graph_content(value)


def _origin(ref: str | None, is_dm: bool, rooms: Collection[tuple[str, str]]) -> str | None:
    if ref is None:
        return None
    platform, conversation = split_room(ref)
    if platform is not None and (platform, conversation) in rooms:
        return ref
    return "direct message" if is_dm else "private room"


async def _guess_grades(
    conn: AsyncConnection, unit: str, claims: Sequence[sa.RowMapping], clearance: Clearance,
) -> Sequence[tuple[str, str]]:
    # design/cognition/claims.md «Parts of a profile» puts the assessment on a separate claim. A
    # grade the viewer may not see leaves the guess it grades as it stands.
    grades = {row["id"] for row in claims if row["part"] == "grade" and row["state"] == "live"}
    guesses = tuple(row["id"] for row in claims if row["part"] == "guess")
    if not grades or not guesses:
        return ()
    edge = EDGE.c
    links = (await conn.execute(sa.select(
        edge.id, edge.dst_id, edge.src_id, edge.origin_room, edge.lineage,
    ).where(
        edge.unit == unit, edge.type == "grades", edge.state == "live",
        edge.dst_id.in_(guesses), edge.src_id.in_(tuple(grades)), visible_to_reads(EDGE),
    ).order_by(edge.asserted_at, edge.id))).mappings().all()
    return [(link["dst_id"], link["src_id"]) for link in _shown(links, clearance, "edge")]


def _quoted(rows: Sequence[sa.RowMapping], clearance: Clearance) -> list[dict[str, Any]]:
    """What claims cite, a message with its words only where `clearance` permits it."""
    # What was held of the viewer before they joined is not even said to be there.
    said = {row["id"] for row in _shown([
        {"id": row["message"], "origin_room": row["origin_room"], "lineage": row["lineage"]}
        for row in rows if row["message"] is not None], clearance, "messages")}
    return [{**row, "message": row["message"] if row["message"] in said else None}
            for row in rows if row["target"] not in clearance.before.records]


def _citations(
    unit: str, links: Collection[str], viewer_rooms: Collection[tuple[str, str]],
) -> sa.Select[Any]:
    """Resolve raw messages only in rooms the portal viewer belongs to now."""
    edge, msg = EDGE.c, MESSAGES.c
    cites = sa.select(
        edge.src_id.label("claim"), edge.dst_id.label("target"),
    ).where(
        edge.unit == unit, edge.id.in_(links), edge.state == "live",
        visible_to_reads(EDGE), ~sa.func.nora_graph_revoked(edge.unit, edge.dst_id),
    ).cte("claim_citations")
    messages = transcript_select().add_columns(
        msg.graph_id, msg.origin_room, msg.lineage,
    ).where(
        msg.unit == unit, msg.graph_id.in_(sa.select(cites.c.target)),
        # design/cognition/boundaries.md reserves raw evidence for its room.
        sa.tuple_(msg.platform, msg.conversation_id).in_(sorted(viewer_rooms)),
        # What was said in private stays so when its address is nobody's now.
        msg.conversation_type != "dm",
        msg.exposure == "external",
        visible_to_reads(MESSAGES),
        ~sa.exists(sa.select(MESSAGE_DELETE.c.id).where(MESSAGE_DELETE.c.message_id == msg.id)),
    ).subquery()
    visible = messages.c
    body = sa.case((visible.edit_ts.is_not(None), visible.edit_body), else_=visible.body)
    return sa.select(
        cites.c.claim, cites.c.target, visible.graph_id.label("message"),
        body.label("body"), visible.ts, visible.person_id, visible.origin_room, visible.lineage,
    ).select_from(cites.outerjoin(
        messages, visible.graph_id == cites.c.target,
    )).order_by(cites.c.target)
