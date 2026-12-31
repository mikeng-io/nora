"""Serialize the graph selected by a bounded audience read."""

import asyncio
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import datetime
from itertools import batched, chain, groupby
from time import monotonic
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa

from nora.agent.social_read import location_shown
from nora.domain.documents import handle_of
from nora.domain.graph_registration import identities_column, source_lineage
from nora.domain.identity import room_handle, sender_handle
from nora.domain.lineage import PORTAL, ROW, Lineage, message, said
from nora.domain.prompt import clip, evidence_time
from nora.domain.spoken import call_mark
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, NORA_PASS_OUTPUT
from nora.infra.sql.cognitive_graph_store import content_digest
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_edges import read_edges
from nora.memory.adapters.query_engine_places import PlaceMark, place_marks
from nora.memory.adapters.query_engine_ranges import (
    PAUSE,
    delivery_keys,
    enrichment_keys,
    next_in_talk,
    occurrence_counts,
    own_words,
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
from nora.memory.domain.exchanges import MAX_EXCHANGE_TEXT_BYTES
from nora.memory.domain.graph import ClaimPart, PointerKind
from nora.memory.domain.matters import stored_day
from nora.memory.domain.presentations import SETTLED_LIMIT
from nora.memory.domain.query_engine import ROW_UNAVAILABLE, GraphEdge, GraphRow
from nora.memory.domain.registration import ITEM_SOURCES
from nora.memory.domain.retrieval import (
    EvidenceHandle,
    OccurrenceDelivery,
    RetrievalScope,
    RetrievalUnavailableError,
    RetrievedEdge,
    RetrievedIdentity,
    RetrievedLessonTally,
    RetrievedReference,
    RetrievedRow,
    RetrievedSupport,
)
from nora.memory.domain.row_sources import rooms_of
from nora.memory.domain.time_trigger import decode_time_trigger

#: Causes that withhold single rows, which the load marks or leaves out; any other fails it.
_ROW_CAUSES = ("tombstoned_since", *ROW_UNAVAILABLE)


async def load_selected(
    read: SqlGraphRead,
    distances: Mapping[str, int],
    shown: frozenset[str],
    *,
    fan_out: int, call_bytes: int = MAX_EXCHANGE_TEXT_BYTES,
) -> tuple[RetrievedRow, ...]:
    if not distances:
        return ()
    started = monotonic()
    deadline = asyncio.timeout_at(read._deadline)
    try:
        async with deadline:
            return await _load_rows(read, distances, shown, fan_out, call_bytes)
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


def _located(scope: RetrievalScope) -> Callable[[str], bool] | None:
    """Of whom a place may be told here; None in a unit read, whose citing rows keep that limit."""
    clearance = scope.clearance
    if scope.whole_unit:
        return None
    return lambda person: clearance is not None and bool(location_shown(person, clearance))


async def _load_rows(
    read: SqlGraphRead, distances: Mapping[str, int], shown: frozenset[str], fan_out: int,
    call_bytes: int,
) -> tuple[RetrievedRow, ...]:
    if (audience := read._audience) is None:
        raise RetrievalUnavailableError("reading_room_unavailable")
    located = _located(audience.scope)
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
            read._conn, read.unit, scheduled, ceiling)
    deliveries = await _occurrence_deliveries(read, base, scheduled)
    documents = await _document_entries(read, base)
    speakers, call_marks = await _speakers(read, base)
    added = {**await _deed_details(read, base), **await sighted_people(read, base)}
    rows, came_of, newer = [], await _came_of(read, base), await _newer_items(read, base.values())
    withheld = clock_projection() if read._time.event_ceiling is not None else None
    for row in base.values():
        graph_id, image = row.graph_id, row.image or {}
        if (document := documents.get(graph_id, {})) is None:
            continue  # One that is closed here reads as none.
        image = {**image, **document, **added.get(graph_id, {})}
        if withheld is not None and image.get("open_unproven"):
            # Shown open because no version held at the clock records its end.
            withheld.note("open_unproven", (graph_id,))
        unavailable = "tombstoned_since" if row.deleted_source else None
        relations, evidence = _row_relations(row, base, all_edges, citation_state)
        support_row = support.get(("claim_support", graph_id))
        tally_row = support.get(("lesson_tally", graph_id))
        claim_support, lesson_tally = _claim_support(support_row), _lesson_tally(tally_row)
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
        count, count_cause = newer.get(graph_id, (None, None))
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
                _marked(_content(row.source, image, located, call_bytes), marks.get(graph_id))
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
                support=claim_support, lesson_tally=lesson_tally,
                speakers=speakers.get(graph_id, ()),
                call_marks=call_marks.get(graph_id, ()),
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
                source_rooms=rooms_of(image), came_of=came_of.get(graph_id, ()),
                made_from=_made_from(row, image),
            )
        )
    return tuple(rows)


#: How much is told of one line.
_LINE_CHARS = 160


async def _came_of(
    read: SqlGraphRead, base: Mapping[str, GraphRow],
) -> dict[str, tuple[tuple[str | None, str], ...]]:
    """For a reflection alone: what each settled plan it is shown sent, and what followed."""
    from nora.infra.sql.record_store import reaction_states

    audience, time = read._audience, read._time
    if audience is None or not (read.context and audience.scope.whole_unit):
        return {}
    ended = sorted((row.ended_at, key) for key, row in base.items() if (
        row.kind == "intention" and row.state == "ended" and row.ended_at))[-SETTLED_LIMIT:]
    if not ended:
        return {}
    # A plan may have ended as a new version of the one that was carried out.
    plans = {id_: key for _, key in ended for id_ in (base[key].replaces, key) if id_}
    until = min(time.clock, time.event_ceiling or time.system_at or time.clock)
    try:
        async with read._conn.begin_nested():
            found = await own_words(read._conn, read.unit, tuple(plans), tuple(sorted(
                audience.scope.search_rooms or ())), until)
            emoji = await reaction_states(read._conn, sorted({row.id for row in found}),
                                          before_ms=int(until.timestamp() * 1000))
        opened = await _linked_rows(read, tuple(dict.fromkeys(
            key for row in found for key in (row.word, None if row.gone else row.line)
            if key)), references=True)
        rows = {row.graph_id: row for row in opened if row.state == "live" and row.image
                and row.exposure == "external" and not row.image.get("edit_withheld")}
    except (sa.exc.SQLAlchemyError, RetrievalUnavailableError):
        return {key: ((None, "What came of it could not be read"),) for _, key in ended}
    told: dict[str, tuple[tuple[str | None, str], ...]] = defaultdict(tuple)
    keys = audience.scope.room_keys
    for native, same in groupby(found, key=lambda row: row.id):
        lines = tuple(same)
        plan, room = plans[lines[0].plan], keys.get(lines[0].origin_room, "")
        sent = "Sent" if room == keys.get(base[plan].origin_room or "") else (
            f"Sent in {room_handle(room)}")
        put = emoji[native].bounded_label(_LINE_CHARS) if native in emoji else None
        told[plan] += tuple(_followed(
            sent, lines, rows, put, until.astimezone(time.clock.tzinfo)))
    return told


def _followed(
    sent: str, lines: tuple[Any, ...], rows: Mapping[str, GraphRow], emoji: str | None,
    until: datetime,
) -> Iterator[tuple[str | None, str]]:
    """One word of Nora's and what followed, each as what it is, or that it could not be read."""
    def said(label: str, key: str, at: datetime | None) -> tuple[str | None, str]:
        label += f" at {evidence_time(at, until)}" if at else ""
        if key not in rows:
            return None, f"{label}: could not be read"
        image = cast(Mapping[str, Any], rows[key].image)
        who = "" if image["is_nora"] else (
            f", {image['person_id'] or sender_handle(image['sender_id'])}")
        # No message can end its own quotation and go on as somebody else.
        words = str(image.get("current_body", image["body"]) or "").replace("“", '"')
        words = clip(words.replace("”", '"'), _LINE_CHARS)
        return key, f"{label}{who} {key} {f'“{words}”' if words else 'without words'}"

    end, talk = lines[0].at, {line.line for line in next_in_talk(lines)}
    nobody = not emoji and not any(line.quotes for line in lines)
    silence = None, "Nobody quoted it, put an emoji on it or went on in that talk"
    yield said(sent, lines[0].word, end)
    if emoji:
        yield None, f"Emoji on it {emoji}"
    for line in lines:
        near = line.line in talk
        # What is said later in the room is told only where the talk itself ended with the word.
        if line.line is None or not (line.quotes or near or nobody):
            continue
        if nobody and not near:
            yield silence
        nobody = False
        yield said("Quoting it" if line.quotes else "Then you said" if line.is_nora
                   else "Next in that talk" if near else "Next in that room",
                   line.line, None if near else line.line_at)
    if nobody and until - end > PAUSE:
        yield silence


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


async def _document_entries(
    read: SqlGraphRead, base: Mapping[str, GraphRow],
) -> dict[str, dict[str, Any] | None]:
    """What the outcomes admitted here that made a document say of it; None where it is closed."""
    outcomes = [key for key, row in base.items() if row.source == "nora_act_outcome"]
    if not outcomes or read._audience is None:
        return {}
    search, clearance = GRAPH_SEARCH.c, read._audience.scope.clearance
    found = await read._conn.execute(sa.select(
        search.graph_id, search.text, search.lineage, search.origin_room,
    ).where(
        search.unit == read.unit, search.graph_id.in_(outcomes),
        search.table_name == "nora_act_outcome", document_scope(read._time, read._audience.scope),
    ))
    told: dict[str, dict[str, Any] | None] = {}
    for row in found:
        document_id, _, description = row.text.partition(" ")
        told[row.graph_id] = {
            "result": f"Your document {handle_of(UUID(document_id))} {description}",
            "lineage": row.lineage,
        } if clearance is not None and clearance.permits(
            row.lineage, origin=row.origin_room, source="document_revision") else None
    return told


def _answered_revision(image: Mapping[str, Any], covered: set[int]) -> int:
    """Highest revision through which every owed revision has an answer covering it."""
    revision = int(image.get("revision") or 1)
    # Revision 1 is owed when the pass asked for an answer; each later one is a job's outcome.
    owed = [rev for rev in range(1, revision + 1) if rev > 1 or image.get("needs_answer")]
    return next((rev - 1 for rev in owed if rev not in covered), revision)


async def _speakers(
    read: SqlGraphRead, base: Mapping[str, GraphRow],
) -> tuple[dict[str, tuple[str | None, ...]], dict[str, tuple[str | None, ...]]]:
    """Who said each line of the talks, for a context, and how each line of a live call was said."""
    # By the IDs of their messages and never by the text.
    marks: dict[str, tuple[str | None, ...]] = {
        key: (mark,) for key, row in base.items() if row.source == "messages"
        and (mark := call_mark(cast(str | None, (row.image or {}).get("raw_json"))))}
    # At a clock as the messages stood then, and of nobody where no version tells how one stood.
    # A tool's result names no speakers, so only a talk that may hold a call's lines is asked about.
    talks = {key: tuple(cast(list[str], (row.image or {}).get("members") or ()))
             for key, row in base.items()
             if row.source == "graph_exchange" and not row.deleted_source
             and (read.context or (row.image or {}).get("platform") == PORTAL)}
    if not any(talks.values()):
        return {}, marks
    wanted = sorted({key for keys in talks.values() for key in keys})
    m, at = MESSAGES.c, read._time.event_ceiling or read._time.system_at
    image = sa.func.jsonb_build_object(*chain.from_iterable(
        (name, m[name]) for name in ("is_nora", "person_id", "sender_id", "hidden_at")),
        "raw_json", sa.case((m.platform == PORTAL, m.raw_json)))
    messages = sa.select(m.graph_id, image.label("image"), sa.literal("live").label("op")).where(
        m.unit == read.unit, m.graph_id.in_(wanted),
    ) if at is None else _as_of(at, "messages", read.unit, wanted)
    said: dict[str, tuple[str | None, str | None]] = {}
    for row in await read._conn.execute(messages):
        gone = row.op == "delete" or row.image["hidden_at"] is not None
        said[row.graph_id] = (None, None) if gone else (
            "nora" if row.image["is_nora"]
            else row.image["person_id"] or sender_handle(row.image["sender_id"]),
            call_mark(row.image.get("raw_json")))
    told = {talk: tuple(said.get(key, (None, None)) for key in keys)
            for talk, keys in talks.items() if at is None or said.keys() >= set(keys)}
    marks |= {talk: tuple(mark for _, mark in lines) for talk, lines in told.items()}
    return {talk: tuple(who for who, _ in lines) for talk, lines in told.items()
            if read.context}, marks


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
        source_rooms=rooms_of(image), made_from=_made_from(row, image),
    )


def _made_from(row: GraphRow, image: Mapping[str, Any]) -> Lineage | None:
    """What limits a row and all that is made from it; None where it says nothing of that."""
    origin = cast(str | None, image.get("origin_room"))
    lineage = Lineage.from_json(image.get("lineage"), origin=origin)
    names = row.kind == "edge" or image.get("pointer_kind") is not None
    if names and not lineage.sections:
        return Lineage.of({ROW: ()})  # Whom or what it only names is no secret here.
    if origin is not None and said(origin) not in set(lineage.entries()):
        lineage = lineage.union(Lineage.of({ROW: (message(origin),)}))
    people = image.get("identities") or ()
    return source_lineage(
        row.source, origin=origin, lineage=lineage, unit_pass=False,
        subject=people[0] if len(people) == 1 else None,
        is_dm=image.get("conversation_type") == "dm") if row.source else lineage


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


async def _newer_items(
    read: SqlGraphRead, rows: Iterable[GraphRow],
) -> dict[str, tuple[int | None, str | None]]:
    # For each situation how many items its room has since, or why that is not known. A room is
    # read once for all of them.
    audience, time = read._audience, read._time
    counts: dict[str, tuple[int | None, str | None]] = {}
    rooms: dict[str, list[tuple[str, datetime]]] = defaultdict(list)
    for row in rows:
        if row.image is None or row.kind != "claim" or row.image.get("part") != "situation":
            continue
        counts[row.graph_id] = None, "items_since_unavailable"
        if audience is None or row.asserted_at is None:
            continue
        room = cast(str | None, row.image.get("origin_room"))
        cause = _staleness_cause(room, audience.scope, audience.dm_rooms)
        if room is None or cause:
            counts[row.graph_id] = None, cause
        else:
            rooms[audience.scope.room_keys.get(room, room)].append((row.graph_id, row.asserted_at))
    until = time.event_ceiling or min(time.clock, time.system_at or time.clock)
    for room, told in rooms.items():
        counted = await read.newer_items(room, tuple(at for _, at in told), until)
        for (graph_id, _), count in zip(told, counted.values, strict=False):
            if count is not None:
                counts[graph_id] = count, None
    return counts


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
