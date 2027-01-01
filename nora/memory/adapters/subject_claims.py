"""Read the claims a person can inspect and correct on the portal."""

from collections import defaultdict
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import split_room
from nora.infra.sql.cognitive_graph_schema import CLAIM, DISPUTE, EDGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.graph_time_schema import SHOWN_EXPOSURES, shown_on_a_page
from nora.infra.sql.record_store import transcript_select
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGES
from nora.memory.adapters.graph_row_render import render_graph_content
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_find import find
from nora.memory.adapters.query_engine_holdings import media_shown
from nora.memory.adapters.query_engine_member import _MemberSession
from nora.memory.adapters.query_engine_readable import of_table, perhaps_readable
from nora.memory.app.subject_claims import _SHOWN_PARTS, DEFAULT_READ_TIMEOUT_SECONDS
from nora.memory.domain.matters import MATTERS
from nora.memory.domain.operations import MemoryOperationKind
from nora.memory.domain.operator_changes import DATED_PART, HANGS_BY
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime, GraphRow
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.sightings import SIGHTING_PART

_OWN_DISPUTE = DISPUTE.alias("own_dispute")
_CLAIM_REGISTRY = REGISTRY.alias("claim_registry")
#: A person's whole list is one answer, so its time is the page's own.
_BUDGET = GraphReadBudget(1_000, 1_000, 1_000, 1_000, DEFAULT_READ_TIMEOUT_SECONDS)


@dataclass(frozen=True, slots=True)
class ClaimRows:
    """Which claim rows a person may act on: the rows to select from and the predicate. The answer
    before a dispute or forget and the locked check of it evaluate the same one."""

    source: sa.FromClause
    allowed: sa.ColumnElement[bool]


def _about(person: str) -> sa.ColumnElement[bool]:
    return sa.and_(
        sa.any_(CLAIM.c.identities) == person, shown_on_a_page(CLAIM),
        CLAIM.c.state != "superseded",
    )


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


class SqlSubjectClaims:
    def __init__(self, engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy) -> None:
        self._engine = SqlGraphQueryEngine(engine, access, lineage)

    async def can_act(
        self, *, kind: MemoryOperationKind, actor: str, unit: str, claim_id: str,
        viewer_rooms: Collection[tuple[str, str]], outside: bool = False,
    ) -> bool:
        """Whether `actor` may dispute or forget this claim now: `actionable_claims`, and what
        the read may show them. Answers no content."""
        async with self._open(unit, actor, outside) as read:
            return await _may_act(read, actionable_claims(kind, actor), claim_id)

    async def read(
        self, *, unit: str, viewer: str, viewer_rooms: Collection[tuple[str, str]],
        newest: int | None = None, outside: bool = False,
    ) -> tuple[dict[str, Any], ...]:
        """What `viewer` may read of the claims about them, oldest first, or the `newest` alone. A
        room is named, and what was said there quoted, only where it is one of `viewer_rooms`;
        `outside` leaves out what may not leave Nora."""
        # design/cognition/claims.md «Disputes, deletion and decay» gives the subject this read.
        async with self._open(unit, viewer, outside) as read:
            return await _read(read, viewer, viewer_rooms, newest)

    @asynccontextmanager
    async def _open(self, unit: str, person: str, outside: bool) -> AsyncIterator[_MemberSession]:
        async with self._engine.open_oneself(
            unit, person, GraphReadTime(datetime.now(UTC)), _BUDGET, outside=outside,
        ) as read:
            if read.scope.clearance.before.lines_unread:  # Any message cited may be a closed one.
                raise RetrievalUnavailableError("access_view_unavailable")
            yield read
            if read.left_out:  # One is closed for nobody could look.
                raise RetrievalUnavailableError("access_view_unavailable")


async def _may_act(read: _MemberSession, rows: ClaimRows, claim_id: str) -> bool:
    """Whether it is one of `rows` that may be known to them, even if their dispute hid it."""
    c = CLAIM.c
    claim = (await read._conn.execute(sa.select(
        c.id, c.origin_room, c.lineage, c.part, c.writer, c.exposure,
    ).select_from(rows.source).where(
        c.unit == read.unit, c.id == claim_id, rows.allowed,
        shown_on_a_page(CLAIM, outside=read.scope.outside)))).mappings().one_or_none()
    return claim is not None and read._cleared("claim", claim, claim_id) and (
        claim_id not in await read._load_social_preferences({claim_id: (claim, False)}))


async def _read(
    read: _MemberSession, viewer: str, viewer_rooms: Collection[tuple[str, str]],
    newest: int | None,
) -> tuple[dict[str, Any], ...]:
    def of_the_viewer(source: str, image: Mapping[str, Any]) -> bool:
        return source == "claim" and viewer in image["identities"] and image["exposure"] in (
            SHOWN_EXPOSURES[:1] if read.scope.outside else SHOWN_EXPOSURES)

    # What is held of several people is shown to each of them here, and on no other page.
    with read.telling(of_the_viewer):
        claims = (await find(read, _claims(read, viewer), None, keep=_listed)).complete()
    if not claims:
        return ()
    visible = (await read._conn.execute(_said_of(read.unit, tuple(
        claim.graph_id for _, claim in claims)))).mappings().all()
    links = await _links(read, [claim["id"] for claim in visible], EDGE.c.type == HANGS_BY,
                         shown_on_a_page(EDGE, outside=read.scope.outside))
    under = await _under(read._conn, read.unit, visible, [link.id for link in links])
    # A matter is as new as what was last said in it, so it is never cut off its parts.
    said = {claim["id"]: claim["asserted_at"] for claim in visible}
    for part, matter in under.items():
        said[matter] = max(said[matter], said[part])
    chosen = visible
    if newest is not None:
        chosen = sorted(visible, key=lambda row: (row["id"] in under, row["id"]))
        chosen = sorted(chosen, key=lambda row: said[row["id"]], reverse=True)[:newest]
    evidence = await _evidence(read, [claim["id"] for claim in chosen], viewer_rooms)
    disputed = dict((await read._conn.execute(_disputed(read.unit, said))).tuples().all())
    # design/cognition/claims.md «Parts of a profile» puts the assessment on a separate claim. A
    # grade the viewer may not see leaves the guess it grades as it stands.
    shown = {claim["id"]: claim["grade"] for claim in visible}
    grades = {link.dst_id: shown[link.src_id] for link in await _links(
        read, [claim["id"] for claim in visible
               if claim["part"] == "grade" and claim["state"] == "live"],
        EDGE.c.type == "grades", EDGE.c.dst_id.in_(shown))}
    here = read.scope.clearance.here
    return tuple({
        **claim,
        "dm_origin": claim["origin_room"] in here,
        "under": under.get(claim["id"]), "last_said": said[claim["id"]],
        "evidence": evidence.get(claim["id"], []),
        "content": _content_text(claim["content"]),
        "grade": grades.get(claim["id"], claim["grade"]),
        "disputed_at": (
            disputed.get(claim["id"]) if claim["state"] == "awaiting_weighing" else None),
        "origin_room": _origin(claim["origin_room"], claim["origin_room"] in here, viewer_rooms),
    } for claim in chosen)


def _listed(row: GraphRow) -> bool:
    return row.state not in ("hidden", "superseded") and not row.deleted_source


#: What the operator only dated was still told when it was told.
_TOLD = sa.func.coalesce(CLAIM.c.occurred_at, CLAIM.c.asserted_at)


def _claims(read: _MemberSession, viewer: str) -> sa.Select[Any]:
    """The claims about `viewer`, the newest first."""
    # A sighting is never shown there, and one person can have any number of them.
    return sa.select(CLAIM.c.id, of_table(CLAIM)).where(
        *perhaps_readable(CLAIM, read.unit, read.scope.clearance), _about(viewer),
        CLAIM.c.part != SIGHTING_PART).order_by(_TOLD.desc(), CLAIM.c.id)


def _said_of(unit: str, claims: tuple[str, ...]) -> sa.Select[Any]:
    """What is shown of claims that were admitted."""
    c = CLAIM.c
    return sa.select(
        c.id, c.part, c.content, c.reasoning, c.origin_room, c.state, _TOLD.label("asserted_at"),
        c.prediction, c.window_end, c.grade, c.confidence, c.valid_from, c.valid_to, c.sort,
        c.title, c.summary, c.attribute, c.value,
    ).where(c.unit == unit, c.id.in_(claims)).order_by(_TOLD, c.id)


def _disputed(unit: str, claims: Collection[str]) -> sa.Select[Any]:
    """When each of these claims, all admitted, was last disputed."""
    d = DISPUTE.c
    return sa.select(d.claim_id, sa.func.max(d.asserted_at)).where(
        d.unit == unit, d.claim_id.in_(claims), visible_to_reads(DISPUTE)).group_by(d.claim_id)


async def _links(
    read: _MemberSession, claims: Sequence[str], *kind: sa.ColumnElement[bool],
) -> list[sa.Row[Any]]:
    """The links of one `kind` from `claims` that may be known, the oldest first."""
    e = EDGE.c
    links = (await read._conn.execute(sa.select(e.id, e.src_id, e.dst_id).where(
        e.unit == read.unit, e.src_id.in_(claims), *kind, e.state == "live",
    ).order_by(e.asserted_at, e.id))).all() if claims else ()
    known = await read._carried(tuple(link.id for link in links))
    return [link for link in links if link.id in known]


async def _evidence(
    read: _MemberSession, claims: Sequence[str], viewer_rooms: Collection[tuple[str, str]],
) -> dict[str, list[dict[str, Any]]]:
    """By claim the messages it cites, with their words and what their pictures show."""
    cites = await _links(read, claims, EDGE.c.type == "cites")
    said = await find(read, _messages(read, {link.dst_id for link in cites}, viewer_rooms), None)
    words = {one.graph_id: one for one, _ in said.complete()}
    shows: defaultdict[str, dict[str, str]] = defaultdict(dict)
    pictures = await find(read, media_shown(read.unit, words, read.scope.clearance), None)
    for one, _ in pictures.complete():
        shows[one.message][one.handle] = one.description
    evidence: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for claim, key in sorted({(link.src_id, link.dst_id) for link in cites}):
        if (one := words.get(key)) is not None:
            evidence[claim].append({
                "ref": key, "kind": "message", "text": one.body, "said_at": one.ts,
                "person_id": one.person_id, "shows": shows.get(key, {})})
    return evidence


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


def _messages(
    read: _MemberSession, asked: Collection[str], viewer_rooms: Collection[tuple[str, str]],
) -> sa.Select[Any]:
    """Messages as they read now, only of rooms the portal viewer belongs to now."""
    msg = MESSAGES.c
    messages = transcript_select().add_columns(msg.graph_id).where(
        *perhaps_readable(MESSAGES, read.unit, read.scope.clearance), msg.graph_id.in_(asked),
        # design/cognition/boundaries.md reserves raw evidence for its room.
        sa.tuple_(msg.platform, msg.conversation_id).in_(sorted(viewer_rooms)),
        # What was said in private stays so when its address is nobody's now.
        msg.conversation_type != "dm", shown_on_a_page(MESSAGES, outside=True),
        # Removed is removed, also once the record of the removal is forgotten.
        ~sa.exists(sa.select(MESSAGE_DELETE.c.id).where(MESSAGE_DELETE.c.message_id == msg.id)),
    ).subquery().c
    body = sa.case((messages.edit_ts.is_not(None), messages.edit_body), else_=messages.body)
    return sa.select(messages.graph_id, of_table(MESSAGES), body.label("body"), messages.ts,
                     messages.person_id).order_by(messages.graph_id)
