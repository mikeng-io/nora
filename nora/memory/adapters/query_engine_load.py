"""Serialize the graph selected by a bounded audience read."""

from collections.abc import Mapping
from typing import Any, cast

from nora.domain.graph_registration import identities_column
from nora.domain.lineage import Lineage
from nora.infra.sql.cognitive_graph_store import content_digest
from nora.memory.adapters.query_engine_ranges import enrichment_keys, occurrence_counts
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.retrieval_load import (
    _CONDITION_FIELDS,
    _ROLE,
    _VALIDITY_FIELDS,
    _content,
    _has_time_trigger,
    _instant,
    _staleness_cause,
)
from nora.memory.domain.clock_projection import clock_projection
from nora.memory.domain.graph import ClaimPart, PointerKind
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.registration import ITEM_SOURCES
from nora.memory.domain.retrieval import (
    EvidenceHandle,
    RetrievalUnavailableError,
    RetrievedEdge,
    RetrievedIdentity,
    RetrievedLessonTally,
    RetrievedRow,
    RetrievedSupport,
)


async def load_selected(
    read: SqlGraphRead,
    distances: Mapping[str, int],
    shown: frozenset[str],
) -> tuple[RetrievedRow, ...]:
    if not distances:
        return ()
    if read._audience is None:
        raise RetrievalUnavailableError("reading_room_unavailable")
    result = await read.open_rows(tuple(distances))
    if result.status == "unavailable" and result.cause != "tombstoned_since":
        raise RetrievalUnavailableError(result.cause or "row_version_unavailable")
    base = {row.graph_id: row for row in result.values}
    if base.keys() != distances.keys():
        raise RetrievalUnavailableError("revision_unavailable")
    selected = tuple(base.values())
    linked, endpoints = await read.edge_batch(tuple(base))
    if linked.status == "unavailable":
        raise RetrievalUnavailableError(linked.cause or "evidence_unavailable")
    all_edges = tuple(row.edge for row in linked.values if row.edge is not None)
    citation_state = {key: row.deleted_source for key, row in endpoints.items()}
    keys = await enrichment_keys(
        read._conn,
        read.unit,
        tuple(row.graph_id for row in selected if row.kind == "claim" and not row.deleted_source),
    )
    sr = await read.open_rows(keys)
    if sr.status == "unavailable":
        raise RetrievalUnavailableError(sr.cause or "support_unavailable")
    support = {(row.source, str(row.image["claim_id"])): row for row in sr.values if row.image}
    grade_keys = tuple(dict.fromkeys(edge.source for edge in all_edges if edge.type == "grades"))
    grades = await read.open_rows(grade_keys)
    if grades.status == "unavailable":
        raise RetrievalUnavailableError(grades.cause or "grade_unavailable")
    grade_by_id = {row.graph_id: row for row in grades.values}
    current_grades = {}
    for edge in all_edges:
        grade = grade_by_id.get(edge.source)
        if (
            edge.type == "grades"
            and grade is not None
            and grade.state == "live"
            and grade.image is not None
            and grade.image.get("grade") is not None
        ):
            current_grades[edge.target] = str(grade.image["grade"])
    scheduled = tuple(
        row.graph_id
        for row in selected
        if row.kind == "intention" and row.image is not None and _has_time_trigger(row.image)
    )
    ceiling = read._time.event_ceiling or read._time.system_at
    published: dict[str, int] = {}
    publication_partial = False
    if scheduled:
        published, publication_partial = await occurrence_counts(
            read._conn,
            read.unit,
            scheduled,
            ceiling,
        )
    rows = []
    withheld = clock_projection() if read._time.event_ceiling is not None else None
    for row in selected:
        graph_id = row.graph_id
        image = row.image or {}
        if withheld is not None and image.get("open_unproven"):
            # Shown open because no version held at the clock records its end.
            withheld.note("open_unproven", (graph_id,))
        unavailable = "tombstoned_since" if row.deleted_source else None
        relations, evidence = _row_relations(row, base, all_edges, citation_state)
        keys = {"claim": _VALIDITY_FIELDS, "intention": _CONDITION_FIELDS}.get(row.kind, ())
        close_when = {} if unavailable else {key: image.get(key) for key in keys}
        if graph_id in scheduled:
            close_when["published_occurrences"] = (
                None if publication_partial else published.get(graph_id, 0)
            )
        count, count_cause = await _room_count(read, row)
        rows.append(
            RetrievedRow(
                graph_id,
                row.kind,
                row.source if row.kind in ("item", "aggregate") else None,
                str(image.get("basis", "observed")),
                cast(str | None, image.get("reasoning")),
                cast(str | None, image.get("confidence")),
                _instant(cast(str | None, image.get("occurred_at"))),
                row.asserted_at or row.event_time or read._time.clock,
                _instant(cast(str | None, image.get("valid_from"))),
                _instant(cast(str | None, image.get("valid_to"))),
                row.state,
                cast(str | None, image.get("origin_room")),
                str(image.get("exposure", "internal")),
                await _people(read, row) if unavailable is None else (),
                _content(row.source, image) if unavailable is None else None,
                relations,
                evidence,
                close_when,
                distances[graph_id],
                graph_id in shown,
                unavailable=unavailable,
                part=cast(ClaimPart | None, image.get("part")),
                pointer_kind=cast(PointerKind | None, image.get("pointer_kind")),
                support=_claim_support(support.get(("claim_support", graph_id))),
                lesson_tally=_lesson_tally(support.get(("lesson_tally", graph_id))),
                items_since=count,
                items_since_cause=count_cause,
                input_digest=(
                    content_digest(row.source, image)
                    if read._time.event_ceiling is not None
                    and row.kind == "item"
                    and unavailable is None
                    else None
                ),
                grade=current_grades.get(graph_id, cast(str | None, image.get("grade"))),
                prediction=cast(str | None, image.get("prediction")),
                excluded_identities=_exclusions(image),
            )
        )
    return tuple(rows)


def _exclusions(image: Mapping[str, Any]) -> tuple[str, ...]:
    lineage = Lineage.from_json(image.get("lineage"), origin=image.get("origin_room"))
    return tuple(dict.fromkeys((
        *(image.get("excluded_identities") or ()),
        *(person for entry in lineage.entries() for person in entry.exclude_persons),
    )))


def _row_relations(row, selected, links, tombstones):
    relations = []
    handles = []
    for edge in links:
        if edge.source == row.graph_id:
            target_selected = edge.target in selected
            outgoing = edge.type in ("serves", "closed_by") or (
                edge.type == "about" and row.kind in ("claim", "intention")
            )
            if target_selected or outgoing:
                relations.append(RetrievedEdge(edge.type, edge.source, edge.target))
            if edge.type == "cites" and edge.target in tombstones:
                handles.append(EvidenceHandle(edge.target, tombstones[edge.target]))
        elif edge.target == row.graph_id and edge.source in selected:
            relations.append(RetrievedEdge(edge.type, edge.source, edge.target))
    relations.sort(key=lambda relation: (relation.source, relation.target, relation.type))
    handles.sort(key=lambda handle: handle.graph_id)
    return tuple(relations), tuple(handles)


def _claim_support(row: GraphRow | None) -> RetrievedSupport | None:
    if row is None or row.source != "claim_support" or row.image is None:
        return None
    last = _instant(cast(str | None, row.image.get("last_evidenced_at")))
    count = cast(int, row.image.get("support_count", 0))
    return RetrievedSupport(count, last) if count and last is not None else None


def _lesson_tally(row: GraphRow | None) -> RetrievedLessonTally | None:
    if row is None or row.source != "lesson_tally" or row.image is None:
        return None
    return RetrievedLessonTally(
        cast(int, row.image["support"]), cast(int, row.image["contradiction"])
    )


async def _room_count(read: SqlGraphRead, row: GraphRow) -> tuple[int | None, str | None]:
    if row.image is None or row.kind != "claim" or row.image.get("part") != "situation":
        return None, None
    audience = read._audience
    if audience is None or row.asserted_at is None:
        return None, "items_since_unavailable"
    room = cast(str | None, row.image.get("origin_room"))
    cause = _staleness_cause(room, audience.scope, audience.dm_rooms)
    if room is None or cause:
        return None, cause
    time = read._time
    until = time.event_ceiling or min(time.clock, time.system_at or time.clock)
    counted = await read.room_item_count(room, row.asserted_at, until)
    if counted.status != "ok":
        return None, "items_since_unavailable"
    return counted.values[0], None


async def _people(read: SqlGraphRead, row: GraphRow) -> tuple[RetrievedIdentity, ...]:
    image: Mapping[str, Any] = row.image or {}
    identities = tuple(image.get(identities_column(row.source)) or ())
    if row.kind == "claim":
        return tuple(RetrievedIdentity(identity, "subject") for identity in identities)
    if row.source in ("intention", "intention_verdict"):
        roles = tuple(
            RetrievedIdentity(image[key], key)
            for key in ("owner", "owed_to")
            if image.get(key) is not None
        )
    else:
        spec = ITEM_SOURCES.get(row.source)
        roles = (
            tuple(
                [
                    RetrievedIdentity(await _item_identity(read, image, key), _ROLE[key])
                    for key in spec.identity_columns
                ]
            )
            if spec is not None
            else ()
        )
    assigned = {entry.id for entry in roles}
    return (
        *roles,
        *(
            RetrievedIdentity(identity, "participant")
            for identity in identities
            if identity not in assigned
        ),
    )


async def _item_identity(
    read: SqlGraphRead,
    image: Mapping[str, Any],
    key: str,
) -> str | None:
    if key == "messages.person_id":
        native = image.get("message_id")
        if not isinstance(native, int):
            return None
        refs = await read.message_keys((native,))
        if refs.status != "ok":
            raise RetrievalUnavailableError(refs.cause or "message_identity_unavailable")
        parents = tuple(row.graph_id for row in refs.values)
        field = "person_id"
    elif key == "nora_act.authority_identity":
        act = image.get("act_id")
        if not isinstance(act, str):
            return None
        parents = (act,)
        field = "authority_identity"
    else:
        value = image.get(key)
        if value and key in ("actor_id", "target_author_id"):
            if read._audience is None:
                raise RetrievalUnavailableError("access_view_unavailable")
            try:
                person = await read._audience.access.resolve_ref(image["platform"], value)
            except Exception as exc:
                raise RetrievalUnavailableError("access_view_unavailable") from exc
            return person.person_id if person else None
        return cast(str | None, value)
    result = await read.open_rows(parents)
    if result.status != "ok":
        raise RetrievalUnavailableError(result.cause or "parent_identity_unavailable")
    return cast(str | None, (result.values[0].image or {}).get(field)) if result.values else None
