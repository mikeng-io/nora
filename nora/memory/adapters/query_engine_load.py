"""Serialize the graph selected by a bounded audience read."""

import asyncio
from collections import defaultdict
from collections.abc import Mapping
from itertools import batched
from time import monotonic
from typing import Any, cast

import sqlalchemy as sa

from nora.domain.graph_registration import identities_column
from nora.infra.sql.cognitive_graph_store import content_digest
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_edges import read_edges
from nora.memory.adapters.query_engine_exclusions import held_exclusions
from nora.memory.adapters.query_engine_places import PlaceMark, place_marks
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
from nora.memory.adapters.retrieval_scope import excludes_audience, exclusions
from nora.memory.domain.clock_projection import clock_projection
from nora.memory.domain.graph import ClaimPart, PointerKind
from nora.memory.domain.query_engine import GraphEdge, GraphRow
from nora.memory.domain.registration import ITEM_SOURCES
from nora.memory.domain.retrieval import (
    EvidenceHandle,
    RetrievalUnavailableError,
    RetrievedEdge,
    RetrievedIdentity,
    RetrievedLessonTally,
    RetrievedReference,
    RetrievedRow,
    RetrievedSupport,
)


async def load_selected(
    read: SqlGraphRead,
    distances: Mapping[str, int],
    shown: frozenset[str],
    *,
    fan_out: int,
) -> tuple[RetrievedRow, ...]:
    if not distances:
        return ()
    started = monotonic()
    deadline = asyncio.timeout_at(read._deadline)
    try:
        async with deadline:
            return await _load_rows(read, distances, shown, fan_out)
    except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
        cause = statement_failure("load_rows", exc, started, expired=deadline.expired())
        raise RetrievalUnavailableError(cause) from exc


async def _load_rows(
    read: SqlGraphRead, distances: Mapping[str, int], shown: frozenset[str], fan_out: int,
) -> tuple[RetrievedRow, ...]:
    if (audience := read._audience) is None:
        raise RetrievalUnavailableError("reading_room_unavailable")
    target = None if audience.scope.whole_unit else audience.target
    result = await read.open_rows(tuple(distances))
    if result.status == "unavailable" and result.cause != "tombstoned_since":
        raise RetrievalUnavailableError(result.cause or "row_version_unavailable")
    base = {row.graph_id: row for row in result.values}
    if base.keys() != distances.keys():
        raise RetrievalUnavailableError("revision_unavailable")
    linked, endpoints = await read_edges(read, tuple(base), (), load_fan_out=fan_out)
    if linked.status == "unavailable":
        raise RetrievalUnavailableError(linked.cause or "evidence_unavailable")
    all_edges = tuple(row.edge for row in linked.values if row.edge is not None)
    citation_state = {key: row.deleted_source for key, row in endpoints.items()}
    held = await held_exclusions(read, base)
    support = await _claim_enrichment(read, base)
    current_grades = await _current_grades(read, all_edges)
    references, reference_rows = await _reference_rows(read, base, all_edges)
    marks = await place_marks(read, base)
    # Every exclusion the row carries, including edges this audience may not read.
    every_edge = tuple(dict.fromkeys((*all_edges, *held.edges)))
    cited = {**{edge.target: False for edge in held.edges}, **citation_state}
    excluded: dict[str, tuple[str, ...]] = {}
    for row in base.values():
        excluded[row.graph_id] = tuple(dict.fromkeys((
            *_row_relations(row, base, every_edge, cited)[2],
            *held.references.get(row.graph_id, ()),
            *_linked_exclusions(row, support, current_grades, references, reference_rows),
            *marks.get(row.graph_id, PlaceMark({})).excluded,
        )))
    # A row is never shown to an audience its exclusions cover. It reads as absent.
    hidden = {key for key, people in excluded.items() if excludes_audience(audience.scope, people)}
    kept = {key: row for key, row in base.items() if key not in hidden}
    edges = tuple(edge for edge in all_edges if not {edge.source, edge.target} & hidden)
    scheduled, published, publication_partial = await _publications(read, kept)
    rows = []
    withheld = clock_projection() if read._time.event_ceiling is not None else None
    for row in kept.values():
        graph_id, image = row.graph_id, row.image or {}
        if withheld is not None and image.get("open_unproven"):
            # Shown open because no version held at the clock records its end.
            withheld.note("open_unproven", (graph_id,))
        unavailable = "tombstoned_since" if row.deleted_source else None
        relations, evidence, _ = _row_relations(row, kept, edges, citation_state)
        support_row = support.get(("claim_support", graph_id))
        tally_row = support.get(("lesson_tally", graph_id))
        claim_support, lesson_tally = _claim_support(support_row), _lesson_tally(tally_row)
        grade = current_grades.get(graph_id, (cast(str | None, image.get("grade")), ()))[0]
        refs = tuple(
            RetrievedReference(ref.label, withheld=True) if ref.graph_id in hidden else ref
            for label, key in references.get(graph_id, ())
            if (ref := _reference(label, key, reference_rows)) is not None
        )
        if any(ref.label == "confirmed by" and ref.graph_id for ref in refs):
            grade = "confirmed"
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
                _marked(_content(row.source, image, target), marks.get(graph_id))
                if unavailable is None else None,
                relations,
                evidence,
                close_when,
                distances[graph_id],
                graph_id in shown,
                unavailable=unavailable,
                part=cast(ClaimPart | None, image.get("part")),
                pointer_kind=cast(PointerKind | None, image.get("pointer_kind")),
                support=claim_support,
                lesson_tally=lesson_tally,
                items_since=count,
                items_since_cause=count_cause,
                input_digest=(
                    content_digest(row.source, image)
                    if read._time.event_ceiling is not None
                    and row.kind == "item"
                    and unavailable is None
                    else None
                ),
                grade=grade,
                prediction=cast(str | None, image.get("prediction")),
                excluded_identities=excluded[graph_id],
                references=refs,
                edge_cause=linked.stop.cause if linked.stop else None,
            )
        )
    return tuple(rows)


async def _publications(
    read: SqlGraphRead, rows: Mapping[str, GraphRow],
) -> tuple[tuple[str, ...], Mapping[str, int], bool]:
    scheduled = tuple(
        row.graph_id
        for row in rows.values()
        if row.kind == "intention" and row.image is not None and _has_time_trigger(row.image)
    )
    if not scheduled:
        return scheduled, {}, False
    ceiling = read._time.event_ceiling or read._time.system_at
    published, partial = await occurrence_counts(read._conn, read.unit, scheduled, ceiling)
    return scheduled, published, partial


def _linked_exclusions(
    row: GraphRow,
    support: Mapping[tuple[str, str], GraphRow],
    grades: Mapping[str, tuple[str | None, tuple[str, ...]]],
    references: Mapping[str, list[tuple[str, str | None]]],
    rows: Mapping[str, GraphRow],
) -> tuple[str, ...]:
    """The row's own exclusions and those of the grade, references and support shown with it."""
    found = [*exclusions(row.image or {}), *grades.get(row.graph_id, (None, ()))[1]]
    for label, key in references.get(row.graph_id, ()):
        if (ref := _reference(label, key, rows)) is not None and ref.graph_id:
            found.extend(exclusions(rows[ref.graph_id].image or {}))
    support_row = support.get(("claim_support", row.graph_id))
    if _claim_support(support_row) and support_row is not None:
        found.extend(exclusions(support_row.image or {}))
    tally_row = support.get(("lesson_tally", row.graph_id))
    if _lesson_tally(tally_row) and tally_row is not None:
        found.extend(exclusions(tally_row.image or {}))
    return tuple(found)


def _marked(content: object, mark: PlaceMark | None) -> object:
    if mark is None or not isinstance(content, dict):
        return content
    return {**content, **mark.content}


async def _claim_enrichment(
    read: SqlGraphRead, selected: Mapping[str, GraphRow],
) -> dict[tuple[str, str], GraphRow]:
    claim_ids = tuple(row.graph_id for row in selected.values()
                      if row.kind == "claim" and not row.deleted_source)
    result = await read.open_rows(await enrichment_keys(read._conn, read.unit, claim_ids))
    if result.status == "unavailable":
        raise RetrievalUnavailableError(result.cause or "support_unavailable")
    return {(row.source, str(row.image["claim_id"])): row for row in result.values if row.image}


async def _linked_rows(
    read: SqlGraphRead, keys: tuple[str, ...], *, references: bool = False,
) -> tuple[GraphRow, ...]:
    # More than one linked row can belong to each selected row.
    budget = read._budget
    rows: list[GraphRow] = []
    for batch in batched(keys, min(budget.anchors, budget.candidates, budget.rows)):
        result = await read.open_rows(batch)
        if result.status != "ok" and not (references and result.cause == "tombstoned_since"):
            fallback = "reference_read_unavailable" if references else "grade_unavailable"
            raise RetrievalUnavailableError(result.cause or fallback)
        rows.extend(result.values)
    return tuple(rows)


async def _reference_rows(
    read: SqlGraphRead, selected: Mapping[str, GraphRow], links: tuple[GraphEdge, ...],
) -> tuple[dict[str, list[tuple[str, str | None]]], dict[str, GraphRow]]:
    refs: dict[str, list[tuple[str, str | None]]] = defaultdict(list)
    for row in selected.values():
        if row.source == "intention_verdict" and row.image is not None:
            refs[row.graph_id].extend((
                ("intention", row.image["intention_id"]), ("witness", row.image.get("witness_id")),
            ))
    for link in links:
        source = selected.get(link.source)
        if source is None:
            continue
        if source.kind == "intention" and source.state == "ended" and link.type == "rests_on":
            refs[link.source].append(("rests on", link.target))
        if (source.kind == "claim" and source.state == "retired" and source.image
                and source.image.get("part") == "guess" and link.type == "draws_on"):
            refs[link.source].append(("confirmed by", link.target))
    wanted = tuple(dict.fromkeys(key for specs in refs.values() for _, key in specs if key))
    rows = await _linked_rows(read, tuple(key for key in wanted if key not in selected),
                              references=True)
    return refs, {**selected, **{row.graph_id: row for row in rows}}


def _reference(
    label: str, key: str | None, rows: Mapping[str, GraphRow],
) -> RetrievedReference | None:
    if key is None:
        return RetrievedReference(label)
    row = rows.get(key)
    if row is None or row.deleted_source or row.image is None or row.state == "hidden":
        return RetrievedReference(label, withheld=True)
    image = row.image
    if label == "confirmed by" and image.get("part") != "trait":
        return None
    content = image.get("content") if label not in ("witness", "confirmed by") else None
    return RetrievedReference(label, key, content, exposure=str(image.get("exposure", "internal")))


async def _current_grades(
    read: SqlGraphRead, links: tuple[GraphEdge, ...],
) -> dict[str, tuple[str | None, tuple[str, ...]]]:
    edges = tuple(edge for edge in links if edge.type == "grades")
    grades = await _linked_rows(read, tuple(dict.fromkeys(edge.source for edge in edges)))
    grade_by_id = {row.graph_id: row.image for row in grades if row.state == "live"}
    current = {}
    for edge in edges:
        if (image := grade_by_id.get(edge.source)) and image.get("grade") is not None:
            current[edge.target] = (
                str(image["grade"]), (*exclusions(image), *edge.excluded_identities),
            )
    return current


def _row_relations(
    row: GraphRow, selected: Mapping[str, GraphRow], links: tuple[GraphEdge, ...],
    tombstones: Mapping[str, bool],
) -> tuple[tuple[RetrievedEdge, ...], tuple[EvidenceHandle, ...], tuple[str, ...]]:
    relations = []
    handles = []
    exclusions = []
    for edge in links:
        if edge.source == row.graph_id:
            target_selected = edge.target in selected
            outgoing = edge.type in ("serves", "closed_by") or (
                edge.type == "about" and row.kind in ("claim", "intention")
            )
            if target_selected or outgoing:
                relations.append(RetrievedEdge(edge.type, edge.source, edge.target))
                exclusions.extend(edge.excluded_identities)
            elif row.kind == "intention" and row.state == "ended" and edge.type == "rests_on":
                exclusions.extend(edge.excluded_identities)
            if edge.type == "cites" and edge.target in tombstones:
                handles.append(EvidenceHandle(edge.target, tombstones[edge.target]))
                exclusions.extend(edge.excluded_identities)
        elif edge.target == row.graph_id and edge.source in selected:
            relations.append(RetrievedEdge(edge.type, edge.source, edge.target))
            exclusions.extend(edge.excluded_identities)
    relations.sort(key=lambda relation: (relation.source, relation.target, relation.type))
    handles.sort(key=lambda handle: handle.graph_id)
    return tuple(relations), tuple(handles), tuple(exclusions)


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
