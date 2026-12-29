"""Serialize the graph selected by a bounded audience read."""

import asyncio
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime
from itertools import batched, chain
from time import monotonic
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa

from nora.domain.documents import handle_of
from nora.domain.graph_registration import identities_column
from nora.domain.identity import room_handle, sender_handle
from nora.domain.lineage import Lineage
from nora.domain.models import RowReactions
from nora.domain.prompt import clip, evidence_time
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, NORA_PASS_OUTPUT
from nora.infra.sql.cognitive_graph_store import content_digest
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_edges import read_edges
from nora.memory.adapters.query_engine_places import PlaceMark, place_marks
from nora.memory.adapters.query_engine_ranges import (
    delivery_keys,
    enrichment_keys,
    occurrence_counts,
    own_words,
    words_after,
)
from nora.memory.adapters.query_engine_rows import _as_of, handoff_note_revoked
from nora.memory.adapters.query_engine_search import document_scope
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.query_engine_sightings import sighted_people
from nora.memory.adapters.retrieval_load import (
    _CONDITION_FIELDS,
    _ROLE,
    _VALIDITY_FIELDS,
    _content,
    _has_time_trigger,
    _instant,
    _staleness_cause,
)
from nora.memory.adapters.retrieval_scope import read_cause
from nora.memory.domain.clock_projection import clock_projection
from nora.memory.domain.events import PartOfDay, places_from_json
from nora.memory.domain.exchanges import exchanges
from nora.memory.domain.graph import ClaimPart, PointerKind
from nora.memory.domain.matters import stored_day
from nora.memory.domain.query_engine import ROW_UNAVAILABLE, GraphEdge, GraphRow
from nora.memory.domain.registration import ITEM_SOURCES
from nora.memory.domain.retrieval import (
    EvidenceHandle,
    OccurrenceDelivery,
    RetrievalUnavailableError,
    RetrievedEdge,
    RetrievedIdentity,
    RetrievedLessonTally,
    RetrievedReference,
    RetrievedRow,
    RetrievedSupport,
)
from nora.memory.domain.time_trigger import decode_time_trigger

#: Causes that withhold single rows, which the load marks or leaves out; any other fails it.
_ROW_CAUSES = ("tombstoned_since", *ROW_UNAVAILABLE)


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


def _withheld_cause(rows: Iterable[GraphRow]) -> str | None:
    return next((row.unavailable for row in rows if row.unavailable), None)


async def _selected_rows(
    read: SqlGraphRead, ids: tuple[str, ...],
) -> tuple[dict[str, GraphRow], str | None]:
    """The selected rows but those whose content is withheld, and what withholds one."""
    result = await read.open_rows(ids)
    if result.status == "unavailable" and result.cause not in _ROW_CAUSES:
        raise RetrievalUnavailableError(result.cause or "row_version_unavailable")
    if {row.graph_id for row in result.values} != set(ids):
        raise RetrievalUnavailableError("revision_unavailable")
    base = {row.graph_id: row for row in result.values if row.unavailable is None}
    withheld_cause = _withheld_cause(result.values)
    if not base:
        raise RetrievalUnavailableError(withheld_cause or "row_version_unavailable")
    return base, withheld_cause


async def _load_rows(
    read: SqlGraphRead, distances: Mapping[str, int], shown: frozenset[str], fan_out: int,
) -> tuple[RetrievedRow, ...]:
    if (audience := read._audience) is None:
        raise RetrievalUnavailableError("reading_room_unavailable")
    target = None if audience.scope.whole_unit else audience.target
    base, withheld_cause = await _selected_rows(read, tuple(distances))
    linked, endpoints = await read_edges(read, tuple(base), (), load_fan_out=fan_out)
    if linked.status == "unavailable":
        raise RetrievalUnavailableError(linked.cause or "evidence_unavailable")
    links = tuple(row.edge for row in linked.values if row.edge is not None)
    # A row whose content is withheld leaves with its edges, so no handle still points to it.
    all_edges = tuple(edge for edge in links if not any(
        endpoints[key].unavailable for key in (edge.source, edge.target)))
    citation_state = {key: row.deleted_source for key, row in endpoints.items()}
    support = await _claim_enrichment(read, base)
    current_grades = await _current_grades(read, all_edges)
    references, reference_rows = await _reference_rows(read, base, links)
    withheld_cause = withheld_cause or _withheld_cause(
        (*endpoints.values(), *reference_rows.values()))
    marks = await place_marks(read, base)
    scheduled = tuple(
        row.graph_id
        for row in base.values()
        if row.kind == "intention" and row.image is not None and _has_time_trigger(row.image)
    )
    ceiling = read._time.event_ceiling or read._time.system_at
    published, publication_partial = {}, False
    if scheduled:
        published, publication_partial = await occurrence_counts(
            read._conn, read.unit, scheduled, ceiling,
        )
    deliveries = await _occurrence_deliveries(read, base, scheduled)
    documents = await _document_entries(read, base)
    speakers = await _speakers(read, base)
    added = {**await _deed_details(read, base), **await sighted_people(read, base)}
    came_of = await _came_of(read, base)
    rows = []
    withheld = clock_projection() if read._time.event_ceiling is not None else None
    for row in base.values():
        graph_id, image = row.graph_id, row.image or {}
        if graph_id in documents:
            document_id, _, description = documents[graph_id].partition(" ")
            handle = handle_of(UUID(document_id))
            image = {**image, "result": f"Your document {handle} {description}"}
        image = {**image, **added.get(graph_id, {})}
        if withheld is not None and image.get("open_unproven"):
            # Shown open because no version held at the clock records its end.
            withheld.note("open_unproven", (graph_id,))
        unavailable = "tombstoned_since" if row.deleted_source else None
        relations, evidence = _row_relations(row, base, all_edges, citation_state)
        grade = current_grades.get(graph_id, cast(str | None, image.get("grade")))
        refs = tuple(ref for label, key in references.get(graph_id, ())
                     if (ref := _reference(label, key, reference_rows)) is not None)
        if any(ref.label == "confirmed by" and ref.graph_id for ref in refs):
            grade = "confirmed"
        keys = {"claim": _VALIDITY_FIELDS, "intention": _CONDITION_FIELDS}.get(row.kind, ())
        close_when = {} if unavailable else {key: image.get(key) for key in keys}
        if close_when and image.get("event") is not None:
            close_when["event"] = image["event"]
        if graph_id in scheduled:
            close_when["published_occurrences"] = (
                None if publication_partial else published.get(graph_id, 0)
            )
        count, count_cause = await _room_count(read, row)
        ref = image.get("pointer_ref")
        if ref and image.get("pointer_kind") == "room":
            ref = audience.scope.room_keys.get(ref, ref)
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
                part_of_day=cast(PartOfDay | None, image.get("part_of_day")),
                places=places_from_json(image.get("places")),
                due=stored_day(image.get("due")), owed=_owed(image), repeats=image.get("repeats"),
                pointer_kind=cast(PointerKind | None, image.get("pointer_kind")),
                pointer_ref=ref if not unavailable else None,
                room_id=audience.scope.room_keys.get(str(image.get("origin_room") or "")),
                support=_claim_support(support.get(("claim_support", graph_id))),
                lesson_tally=_lesson_tally(support.get(("lesson_tally", graph_id))),
                speakers=speakers.get(graph_id, ()),
                items_since=count, items_since_cause=count_cause,
                input_digest=(
                    content_digest(row.source, image)
                    if read._time.event_ceiling is not None
                    and row.kind == "item"
                    and unavailable is None
                    else None
                ),
                grade=grade,
                prediction=cast(str | None, image.get("prediction")),
                references=refs,
                occurrence_delivery=deliveries.get(graph_id),
                edge_cause=withheld_cause or (linked.stop.cause if linked.stop else None),
                source_rooms=_source_rooms(image),
                came_of=came_of.get(graph_id, ()),
            )
        )
    return tuple(rows)


#: How many people's lines are told of what followed Nora's words, and how much of each line.
_LINES, _LINE_CHARS = 3, 160


async def _came_of(
    read: SqlGraphRead, base: Mapping[str, GraphRow],
) -> dict[str, tuple[RetrievedReference, ...]]:
    """What Nora sent of her own accord for each settled plan and deed, and what came of it."""
    from nora.infra.sql.record_store import reaction_states

    held = {key: row for key, row in base.items() if row.image is not None}
    # A plan may have ended as a new version of the one that was carried out.
    plans = {id_: key for key, row in held.items() if row.kind == "intention"
             and row.state == "ended" for id_ in (row.replaces, key) if id_}
    deeds = tuple(key for key, row in held.items() if row.source == "graph_deed")
    audience, time = read._audience, read._time
    if audience is None or not (plans or deeds):
        return {}
    until = min(time.clock, time.event_ceiling or time.system_at or time.clock)
    # A chat is told of its own room alone, also where its readers may read of another.
    rooms = None if audience.scope.whole_unit else tuple(sorted(audience.aliases))
    try:
        async with read._conn.begin_nested():
            sent = await own_words(read._conn, read.unit, deeds, tuple(plans), rooms)
            after = await words_after(read._conn, read.unit, sent, until, 2 * _LINES)
            emoji = await reaction_states(read._conn, [one.id for one in sent],
                                          before_ms=int(until.timestamp() * 1000))
    except sa.exc.SQLAlchemyError:
        return {}  # The rows stay readable without what came of them.
    opened = await read.open_rows(tuple(dict.fromkeys(
        (*(one.graph_id for one in sent), *(key for _, _, key in after)))))
    if opened.status == "unavailable" and opened.cause not in _ROW_CAUSES:
        return {}
    rows = {row.graph_id: row for row in opened.values
            if row.state == "live" and row.image and not row.deleted_source}
    said: dict[str, list[Any]] = defaultdict(list)
    for one in sent:
        if one.graph_id in rows:
            said[plans.get(one.intention_id, one.deed)].append(one)
    told: dict[str, tuple[RetrievedReference, ...]] = {}
    for key, words in said.items():
        own = {one.graph_id: emoji.get(one.id) for one in words if one.deed == words[-1].deed}
        room, here = (audience.scope.room_keys.get(origin or "", origin or "")
                      for origin in (rows[words[-1].graph_id].origin_room, held[key].origin_room))
        place = "" if room == here else f" in {room_handle(room)}"
        told[key] = _told(f"Sent{place}", own, after, rows, time.clock)
        # The plan tells it, so its deed only names the plan.
        told.update({one.deed: (RetrievedReference("carried out", key),)
                     for one in words if one.deed != key and one.deed in base})
    return told


def _told(
    sent: str, own: Mapping[str, RowReactions | None], after: Iterable[tuple[str, bool, str]],
    rows: Mapping[str, GraphRow], now: datetime,
) -> tuple[RetrievedReference, ...]:
    """Nora's words, what quotes them, the emoji on them and the next lines, each as what it is."""
    def line(label: str, key: str, *, at: bool = True) -> RetrievedReference:
        row, image = rows[key], cast(Mapping[str, Any], rows[key].image)
        who = "" if image["is_nora"] else (
            f", {image['person_id'] or sender_handle(image['sender_id'])}")
        when = f" at {evidence_time(row.event_time or now, now)}" if at else ""
        return RetrievedReference(
            f"{label}{when}{who}", key,
            clip(image.get("current_body", image["body"]) or "", _LINE_CHARS),
            exposure=str(image["exposure"]), source_rooms=_source_rooms(image))

    found = dict.fromkeys((key, quotes) for message, quotes, key in after if message in own)
    quoted = [key for key, quotes in found if quotes and key in rows]
    followed, again = list(own), ""
    for key in (key for key, quotes in found if not quotes and key not in own):
        if key not in rows or cast(Mapping[str, Any], rows[key].image)["is_nora"]:
            again = " before you spoke again"
            break  # What follows another word of Nora's is told of that one.
        followed.append(key)
    talk = next(exchanges(sorted(
        (int((rows[key].event_time or now).timestamp() * 1000), key) for key in followed)))
    then = [key for key in talk if key not in own and key not in quoted][:_LINES]
    put = [label for state in own.values() if state and (label := state.bounded_label(_LINE_CHARS))]
    told = [line(sent, key) for key in own]
    told += [line("Quoting it", key) for key in quoted[:_LINES]]
    told += [RetrievedReference(f"Emoji on it {label}") for label in put]
    told += [line("Then" if n else "Next in that talk", key, at=False)
             for n, key in enumerate(then)]
    # Silence is told only where nothing was left out for its readers.
    if len(told) == len(own) and all(key in rows for key, _ in found):
        told.append(RetrievedReference(
            f"Nobody quoted it, put an emoji on it or went on in that talk{again}"))
        told += [line("Next in that room", key) for key in followed[len(own):][:1]]
    return tuple(told)


async def _occurrence_deliveries(
    read: SqlGraphRead, base: Mapping[str, GraphRow], scheduled: tuple[str, ...],
) -> dict[str, OccurrenceDelivery]:
    now = read._time.clock
    elapsed = {}
    for key in scheduled:
        row = base[key]
        trigger = decode_time_trigger((row.image or {}).get("trigger"))
        if row.state == "open" and trigger and trigger.recurrence:
            last, _ = trigger.occurrences_around(now)
            if last is not None:
                elapsed[key] = last
    if not elapsed:
        return {}
    ceiling = min(now, read._time.event_ceiling or read._time.system_at or now)
    cap = read._budget.rows
    try:
        async with read._conn.begin_nested():
            attempts = await delivery_keys(read._conn, read.unit, elapsed, ceiling, cap)
            if not attempts or len(attempts) > cap:
                return {}
            keys = tuple(k for _, act, outcome in attempts for k in (act, outcome) if k)
            opened = await read.open_rows(keys)
            if opened.status != "ok":
                return {}
    except sa.exc.SQLAlchemyError:
        # Keep the schedule readable when its delivery evidence is unavailable.
        return {}
    live = {r.graph_id: r.image for r in opened.values
            if r.state == "live" and r.image and r.event_time and r.event_time <= ceiling}
    verdicts: dict[str, set[object]] = defaultdict(set)
    for key, act, outcome in attempts:
        proof = live.get(outcome) if outcome and act in live else None
        verdicts[key].add(proof.get("verdict") if proof else None)
    result: dict[str, OccurrenceDelivery] = {}
    for key, states in verdicts.items():
        if "done" in states:
            result[key] = (elapsed[key], "sent")
        elif states == {"failed"}:
            result[key] = (elapsed[key], "not sent")
    return result


async def _document_entries(read: SqlGraphRead, base: Mapping[str, GraphRow]) -> dict[str, str]:
    """Read only projections of outcomes already admitted on this graph snapshot."""
    outcomes = [key for key, row in base.items() if row.source == "nora_act_outcome"]
    if not outcomes or read._audience is None:
        return {}
    search = GRAPH_SEARCH.c
    return dict((await read._conn.execute(sa.select(search.graph_id, search.text).where(
        search.unit == read.unit, search.graph_id.in_(outcomes),
        search.table_name == "nora_act_outcome", document_scope(read._time, read._audience.scope),
    ))).all())


def _answered_revision(image: Mapping[str, Any], covered: set[int]) -> int:
    """Highest revision through which every owed revision has an answer covering it."""
    revision = int(image.get("revision") or 1)
    # Revision 1 is owed when the pass asked for an answer; each later one is a job's outcome.
    owed = [rev for rev in range(1, revision + 1) if rev > 1 or image.get("needs_answer")]
    return next((rev - 1 for rev in owed if rev not in covered), revision)


async def _speakers(
    read: SqlGraphRead, base: Mapping[str, GraphRow],
) -> dict[str, tuple[str | None, ...]]:
    """Who said each line of the talks, by the IDs of their messages and never by the text."""
    # At a clock as the messages stood then, and of nobody where no version tells how one stood.
    talks = {key: tuple((row.image or {}).get("members") or ()) for key, row in base.items()
             if read.context and row.source == "graph_exchange" and not row.deleted_source}
    if not any(talks.values()):
        return {}
    wanted = sorted({key for keys in talks.values() for key in keys})
    m, at = MESSAGES.c, read._time.event_ceiling or read._time.system_at
    image = sa.func.jsonb_build_object(*chain.from_iterable(
        (name, m[name]) for name in ("is_nora", "person_id", "sender_id", "hidden_at")))
    messages = sa.select(m.graph_id, image.label("image"), sa.literal("live").label("op")).where(
        m.unit == read.unit, m.graph_id.in_(wanted),
    ) if at is None else _as_of(at, "messages", read.unit, wanted)
    said = {row.graph_id: None if row.op == "delete" or row.image["hidden_at"] is not None
            else "nora" if row.image["is_nora"]
            else row.image["person_id"] or sender_handle(row.image["sender_id"])
            for row in await read._conn.execute(messages)}
    return {talk: tuple(said.get(key) for key in keys) for talk, keys in talks.items()
            if at is None or said.keys() >= set(keys)}


async def _deed_details(
    read: SqlGraphRead, base: Mapping[str, GraphRow],
) -> dict[str, dict[str, Any]]:
    deeds = {
        key: row for key, row in base.items()
        if row.source == "graph_deed" and row.image is not None and not row.deleted_source
    }
    if not deeds:
        return {}
    out = NORA_PASS_OUTPUT.c
    ceiling = read._time.event_ceiling or read._time.system_at
    deed_ref = out.content["deed_id"].astext
    answer_stmt = sa.select(deed_ref, out.content["covers"]).where(
        out.unit == read.unit, out.output_kind == "deed_answer", out.state == "live",
        deed_ref.in_(sorted(deeds)), ~sa.func.nora_graph_revoked(out.unit, out.graph_id),
    )
    if ceiling is not None:
        answer_stmt = answer_stmt.where(out.asserted_at <= ceiling)
    covered: dict[str, set[int]] = {}
    for key, covers in (await read._conn.execute(answer_stmt)).all():
        covered.setdefault(key, set()).update(int(rev) for rev in covers or ())
    answered = {
        key: _answered_revision(row.image or {}, covered[key])
        for key, row in deeds.items() if key in covered
    }
    note_ids = [
        str(note_id)
        for key, row in deeds.items()
        if answered.get(key, 0) < 1 and (note_id := (row.image or {}).get("handoff_note_id"))
    ]
    notes: dict[str, dict[str, Any]] = {}
    if note_ids:
        note_stmt = sa.select(out.graph_id, out.content, out.exposure).where(
            out.unit == read.unit, out.graph_id.in_(sorted(set(note_ids))),
            out.output_kind == "handoff_note", out.state == "live",
            ~sa.func.nora_graph_revoked(out.unit, out.graph_id),
            ~handoff_note_revoked(out.unit, out.output_kind, out.content, out.authority_intention),
        )
        if ceiling is not None:
            note_stmt = note_stmt.where(out.asserted_at <= ceiling)
        for note_id, content, exposure in (await read._conn.execute(note_stmt)).all():
            if isinstance(content, Mapping) and isinstance(content.get("text"), str):
                notes[note_id] = {
                    "text": content["text"],
                    "do_not_share": bool(content.get("do_not_share")) or exposure != "external",
                }
    details: dict[str, dict[str, Any]] = {}
    for key, row in deeds.items():
        entry: dict[str, Any] = {"answered_revision": answered.get(key, 0)}
        note_id = (row.image or {}).get("handoff_note_id")
        if entry["answered_revision"] < 1 and isinstance(note_id, str) and note_id in notes:
            entry["handoff_note"] = notes[note_id]
        details[key] = entry
    return details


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
        if result.status != "ok" and not (references and result.cause in _ROW_CAUSES):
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
    return RetrievedReference(
        label, key, content, exposure=str(image.get("exposure", "internal")),
        source_rooms=_source_rooms(image),
    )


def _source_rooms(image: Mapping[str, Any]) -> frozenset[str]:
    """Every room a row came from: its origin and each one its lineage reached."""
    origin = cast(str | None, image.get("origin_room"))
    lineage = Lineage.from_json(image.get("lineage"), origin=origin)
    return frozenset(
        room for room in (origin, *(entry.origin for entry in lineage.entries())) if room
    )


async def _current_grades(
    read: SqlGraphRead, links: tuple[GraphEdge, ...],
) -> dict[str, str]:
    edges = tuple(edge for edge in links if edge.type == "grades")
    grades = await _linked_rows(read, tuple(dict.fromkeys(edge.source for edge in edges)))
    grade_by_id = {row.graph_id: row.image for row in grades if row.state == "live"}
    current = {}
    for edge in edges:
        if (image := grade_by_id.get(edge.source)) and image.get("grade") is not None:
            current[edge.target] = str(image["grade"])
    return current


def _row_relations(
    row: GraphRow, selected: Mapping[str, GraphRow], links: tuple[GraphEdge, ...],
    tombstones: Mapping[str, bool],
) -> tuple[tuple[RetrievedEdge, ...], tuple[EvidenceHandle, ...]]:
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


def _owed(image: Mapping[str, object]) -> tuple[str | None, str | None]:
    return cast(str | None, image.get("owed_by")), cast(str | None, image.get("owed_to"))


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
    if row.source == "messages" and not image.get("is_nora") and image.get("sender_id"):
        roles = tuple(
            RetrievedIdentity(sender_handle(image["sender_id"]), "author")
            if entry.role == "author" and not entry.id else entry for entry in roles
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
                raise RetrievalUnavailableError(read_cause(exc)) from exc
            return person.person_id if person else None
        return cast(str | None, value)
    result = await read.open_rows(parents)
    if result.status != "ok":
        raise RetrievalUnavailableError(result.cause or "parent_identity_unavailable")
    return cast(str | None, (result.values[0].image or {}).get(field)) if result.values else None
