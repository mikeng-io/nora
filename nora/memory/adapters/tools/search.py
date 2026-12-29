from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence, Set
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from time import monotonic

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.ports import ToolSpec
from nora.agent.room import Room, RoomView, who_is_meant
from nora.agent.security import scan_identifiers
from nora.agent.toolkit.clock import _HKT
from nora.agent.toolkit.results import (
    _memory_day,
    _memory_result,
    _record_room,
    _with_note,
)
from nora.agent.toolkit.spec import _spec
from nora.domain.lineage import RoomFacts, room_key
from nora.domain.models import PersonRef
from nora.domain.names import name_key
from nora.language.context_render import render_graph_result
from nora.memory.adapters.graph_row_render import partial_note, render_graph_rows, row_handles
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_entities import entities_like
from nora.memory.adapters.query_engine_load import load_selected
from nora.memory.adapters.query_engine_matches import exact_matches
from nora.memory.adapters.retrieval_scope import read_cause
from nora.memory.app.act_scope import (
    active_act_authority,
    pass_shown,
    resolve_graph_handle,
    seed_pass_shown,
)
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.admission_proposals import PassContext
from nora.memory.domain.claim_parts import named_entities
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import PassScope
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime, SeedWindow
from nora.memory.domain.retrieval import (
    RETRIEVAL_TIMEOUT_SECONDS,
    SEARCH_KINDS,
    ReaderAuthority,
    ReadingRoom,
    RetrievalAnchors,
    RetrievalBounds,
    RetrievalResult,
    RetrievalUnavailableError,
    RetrievedRow,
    SearchKind,
    edge_cause,
)

MAX_MEMORY_RESULT_CHARS = 4000
log = logging.getLogger("nora.memory.query")
LIKE_SECONDS = 3  # a note waits for the vectors of its names, and again for what they may mean
_LIKE_BUDGET = GraphReadBudget(40, 128, 8, 256, 128, RETRIEVAL_TIMEOUT_SECONDS)
_EVER = datetime.fromtimestamp(0, UTC)


class GraphReadTools:
    def __init__(
        self, retrieval: RetrievalService, engine: SqlGraphQueryEngine, access: IdentityAccess,
        embedding_model: str | None = None,
    ) -> None:
        self._model = embedding_model
        self._retrieval = retrieval
        self._engine = engine
        self._access = access

    async def read(
        self, room: Room | None, conversation_id: str, scope: PassScope | None, now: datetime, *,
        anchors: RetrievalAnchors, depth: int, identity: str | None = None,
        since: datetime | None = None, until: datetime | None = None, content_checks: bool = True,
        search: bool = False, sender: str | None = None, ever: bool = False,
    ) -> dict:
        authority = active_act_authority()
        context = authority.pass_context if authority is not None else None
        occasion = context.occasion if context else "called"
        if occasion == "operator":
            return {"status": "unavailable", "note": "No graph read tool on the operator occasion."}
        clock = context.ceiling if context is not None else None
        historical = scope.as_of if scope is not None and clock is None else None
        now = clock or now
        bounds = declaration(occasion).bounds(historical or now, clock=clock)
        start = since if search and since is not None else (
            max(bounds.since, since) if since is not None else bounds.since
        )
        start = _EVER if ever else start
        end = min(bounds.until, until) if until is not None else bounds.until
        if search and not (anchors.query or anchors.exact_terms or sender):
            # Words were all said by now, but a plan has a day ahead: as far ahead as back.
            ahead = max(bounds.until, start) + (bounds.until - bounds.since)
            end = min(until, ahead) if until is not None else (
                bounds.until if start <= bounds.until else ahead)
        if start > end:
            return {"status": "nothing_found", "note": (
                "That window is outside what this search reaches: "
                f"{_day(bounds.since)} to {_day(bounds.until)}."
            )}
        bounds = replace(bounds, since=start, until=end, depth=min(max(depth, 0), bounds.depth))
        view = await room.scope() if room is not None else None
        if scope is None and (room is None or view is None):
            return {"status": "unavailable", "note": "The graph reader is unavailable."}
        reading = scope.room if scope is not None else ReadingRoom(
            room.platform, conversation_id, view.live())
        concerns = scope.concerns if scope is not None else frozenset()
        subject_note = ""
        identity_id = None
        started = monotonic()
        try:
            shown = pass_shown()
            async with self._engine.request_snapshot():
                async with asyncio.timeout(RETRIEVAL_TIMEOUT_SECONDS):
                    held, here = await self._reader(reading, scope, context, historical)
                    matches = None
                    if (name := sender or identity) is not None:
                        matches = await self._named(name, held, room, view, conversation_id)
                if matches is not None:
                    if not matches:
                        return {
                            "status": "nothing_found", "note": "No one by that name is known here.",
                        }
                    if len(matches) != 1:
                        return {
                            "status": "nothing_found",
                            "note": "More than one person goes by that name here. Ask which one.",
                        }
                    identity_id = matches[0].person_id
                    concerns |= {identity_id}
                    if sender is not None:
                        anchors = replace(anchors, sender_ids=(identity_id,),
                                          kind=anchors.kind or "message")
                    elif search and anchors.asks:
                        anchors = replace(anchors, person_ids=(identity_id,))
                if identity_id is not None and not (anchors.person_ids or anchors.sender_ids):
                    pointer = await self._pointer(
                        reading, concerns, GraphReadTime(now, clock, historical), identity_id, held,
                    )
                    if pointer is None:
                        subject_note = " Nothing is remembered about them as a subject."
                    else:
                        anchors = replace(anchors, graph_ids=(pointer,))
                method = self._retrieval.search if search else self._retrieval.retrieve
                result = await method(
                    reading, anchors, bounds, concerns=concerns, as_of=historical,
                    already_shown=frozenset(shown or ()), now=now, held=held,
                )
                if result.status == "unavailable":
                    raise RetrievalUnavailableError(result.cause or "read_unavailable")
            selected, payload = _read_page(
                result, now=now, room=here, dm_rooms=held.dm_rooms, shown=shown,
                start=start, end=end, search=search, subject_note=subject_note, kind=anchors.kind,
                cap=occasion in ("wake", "review"),
            )
            if scan_identifiers(payload["rows"], content_checks=content_checks) is not None:
                return {"status": "unavailable", "note": "The graph read contains protected data."}
            row_handles(selected)
            seed_pass_shown(key for row in selected for key in row.shown_ids())
        except (RetrievalUnavailableError, sa.exc.SQLAlchemyError, OSError) as exc:
            cause = (str(exc) if isinstance(exc, RetrievalUnavailableError)
                     else statement_failure("graph_tool", exc, started))
            return {
                "status": "unavailable", "cause": cause,
                "note": f"Graph read unavailable: {cause}.",
            }
        return payload

    async def _reader(
        self, reading: ReadingRoom, scope: PassScope | None, context: PassContext | None,
        historical: datetime | None,
    ) -> tuple[ReaderAuthority, RoomFacts]:
        """The one determination of a search's reader, and the room it reads in."""
        held = await self._engine.determine(reading, historical)
        room, resolved = held.target.room, held.scope
        if room is None or (scope is not None and resolved.unit != scope.unit) or (
            context is not None and (
                resolved.unit != context.unit
                or (context.room is not None and not room.is_room(context.room))
            )
        ):
            raise RetrievalUnavailableError("reading_room_unavailable")
        if (
            not resolved.whole_unit and room.persons is None and not room.unnamed
            and not self._access.is_file_backend
        ):
            raise RetrievalUnavailableError("access_view_unavailable")
        return held, room

    async def _named(
        self, name: str, held: ReaderAuthority, room: Room | None, view: RoomView | None,
        conversation_id: str,
    ) -> tuple[PersonRef, ...]:
        target, here = held.target, held.target.room
        if held.scope.whole_unit or held.scope.is_dm:
            # Whoever is in a room this search reads may be asked for by name.
            seen = view is not None and view.available
            matches = await self._unit_matches(
                target.rooms, held.scope.search_rooms, name, view.people if view and seen else ())
            if not (matches or seen or held.scope.whole_unit):
                raise RetrievalUnavailableError("person_lookup_unavailable")
            return matches
        if (room is None or view is None or here is None
                or room.platform != held.reading.platform
                or not here.is_room(conversation_id) or not view.available):
            raise RetrievalUnavailableError("person_lookup_unavailable")
        matches = tuple(p for p in view.people if p.person_id == name) or who_is_meant(
            view.people, name)
        if here.persons is not None or here.unnamed:
            members = {target.canonical(member) for member in here.persons or here.in_room}
            matches = tuple(p for p in matches if target.canonical(p.person_id) in members)
        return matches

    async def _unit_matches(
        self, rooms: Sequence[RoomFacts], allowed: frozenset[str] | None, name: str,
        here: Sequence[PersonRef] = (),
    ) -> tuple[PersonRef, ...]:
        groups = [here]
        try:
            for facts in rooms:
                if room_key(facts.platform, facts.primary_id) in (allowed or ()):
                    groups.append(await self._access.room_refs(facts.platform, facts.primary_id))
        except Exception as exc:
            raise RetrievalUnavailableError(read_cause(exc)) from exc
        everyone = [person for people in groups for person in people]
        for person in everyone:
            if person.person_id == name:
                return (person,)
        return tuple({p.person_id: p for p in who_is_meant(everyone, name)}.values())

    async def transcript_history(
        self, room: Room, conversation_id: str, scope: PassScope | None, now: datetime,
        words: str, *, self_name: str,
    ) -> dict:
        """Search this room's recorded messages through the scoped query engine."""
        authority = active_act_authority()
        context = authority.pass_context if authority is not None else None
        clock = context.ceiling if context is not None else None
        historical = scope.as_of if scope is not None and clock is None else None
        now = clock or now
        view = await room.scope()
        reading = scope.room if scope is not None else ReadingRoom(
            room.platform, conversation_id, view.live())
        concerns = scope.concerns if scope is not None else frozenset()
        if not words.strip():
            return {
                "status": "nothing_found", "coverage": "complete", "match_count": 0,
                "note": "I did not find those words in the recorded history I can read.",
            }
        try:
            start = datetime.fromtimestamp(0, tz=UTC)
            bounds = RetrievalBounds(0, 1, 20, start, now)
            anchors = RetrievalAnchors(exact_terms=(words,), kind="message", this_room=True)
            time = GraphReadTime(now, clock, historical, SeedWindow(start, now))
            budget = GraphReadBudget(
                anchors=32, candidates=128, revision_hops=8, edges=256, rows=128,
                seconds=RETRIEVAL_TIMEOUT_SECONDS,
            )
            async with self._engine.request_snapshot():
                async with asyncio.timeout(RETRIEVAL_TIMEOUT_SECONDS):
                    held, _ = await self._reader(reading, scope, context, historical)
                async with self._engine.open_audience(
                    reading, concerns, time, budget, consume_request_snapshot=True, held=held,
                ) as read:
                    exact, count, scan_complete, missing = await exact_matches(read, anchors, 21)
                    scan_complete = scan_complete and not read.left_out
                    selected = exact[: bounds.rows]
                    rows = await load_selected(
                        read, {row.graph_id: 0 for row in selected}, frozenset(),
                        fan_out=bounds.fan_out,
                    )
            output_complete = scan_complete and count is not None and count <= bounds.rows
            coverage = "complete" if output_complete else "partial"
            result = RetrievalResult(
                "unavailable" if missing and not rows else
                "partial" if not output_complete else
                "ok" if rows else "nothing_found",
                bounds, rows,
                cause="aggregate_input_revoked" if missing else read.left_out,
                match_count=count if output_complete else None,
                match_count_at_least=None if output_complete else count,
                coverage=coverage,
            )
        except (RetrievalUnavailableError, sa.exc.SQLAlchemyError, OSError) as exc:
            cause = str(exc) if isinstance(exc, RetrievalUnavailableError) else "statement_failed"
            if cause == "snapshot_unavailable":
                cause = "statement_failed"
            return {
                "status": "unavailable", "cause": cause,
                "note": "I couldn't check the recorded conversation.",
            }
        hits = []
        for row in sorted(result.rows, key=lambda item: item.occurred_at or item.asserted_at):
            if not isinstance(row.content, dict):
                continue
            author = next(
                (identity.id for identity in row.identities if identity.role == "author"), None,
            )
            who = "nora" if row.content.get("is_nora") else author or "unknown"
            body = row.content.get("body")
            if isinstance(body, str):
                hits.append({"who": who, "line": body})
        payload: dict[str, object] = {
            "status": result.status,
            "coverage": result.coverage,
            "match_count": result.match_count,
            "match_count_at_least": result.match_count_at_least,
        }
        if hits:
            payload["said_by"] = hits
        return payload

    async def _pointer(
        self, reading: ReadingRoom, concerns: frozenset[str], time: GraphReadTime, identity: str,
        held: ReaderAuthority,
    ) -> str | None:
        async with self._engine.open_audience(
            reading, concerns, time, GraphReadBudget(1, 16, 8, 8, 1, 12), held=held,
        ) as read:
            result = await read.entity_keys((("identity", identity),))
        if result.status != "ok":
            raise RetrievalUnavailableError(result.cause or "identity_pointer_bound")
        return result.values[0].graph_id if result.values else None

    async def entities_like(
        self, scope: PassScope, names: Mapping[str, Sequence[str]], now: datetime,
    ) -> tuple[dict[str, tuple[str, ...]], str]:
        """The held things each name may mean, however old, and what could not be told in time."""
        authority, untold = active_act_authority(), ""
        vectors: dict[str, list[float]] = {}
        try:  # before a connection is taken
            async with asyncio.timeout(LIKE_SECONDS), AsyncExitStack() as opened:
                asked = {key: await opened.enter_async_context(self._retrieval.asking(name))
                         for key, (name, *_) in names.items()}
                vectors = {key: await query.vector for key, query in asked.items()
                           if query.vector is not None}
        except Exception as exc:  # noqa: BLE001 - the words are still looked for
            untold = f" The names were compared by their words alone: {_cause(exc)}."
        clock = authority.pass_context.ceiling if authority and authority.pass_context else None
        time = GraphReadTime(clock or now, clock, scope.as_of if clock is None else None,
                             SeedWindow(_EVER, clock or now))
        try:
            async with asyncio.timeout(LIKE_SECONDS), self._engine.open_audience(
                scope.room, frozenset(), time, _LIKE_BUDGET,
            ) as read:
                return await entities_like(read, names, vectors, self._model), untold
        except Exception as exc:  # noqa: BLE001 - the note is stored all the same
            return {}, f"{untold} The names were not compared with what is held: {_cause(exc)}."


@dataclass(slots=True)
class Compared:
    """What the names of one call may mean, by their keys, and which it asked about."""

    alike: dict[str, tuple[str, ...]] = field(default_factory=dict)
    untold: str = ""
    asked: set[str] = field(default_factory=set)

    async def told(
        self, read: Callable[..., Awaitable[dict]], listed: str, refused: object = None,
    ) -> dict:
        """Read what an answer lists. What the `refused` note names and is like it was asked."""
        self.asked.update(key for one in named_entities(refused) if {*listed.split()} & {
            *self.alike.get(key := name_key(one.name), ())})
        return await read(listed, refused)


class MatchedNames:
    """Compares the names in one pass that came without an ID with what is held."""

    def __init__(self, graph: GraphReadTools, scope: PassScope) -> None:
        self._graph, self._scope = graph, scope
        self._one_call, self._asked = asyncio.Lock(), set[str]()

    @asynccontextmanager
    async def compared(self, operations: list, now: datetime) -> AsyncIterator[Compared]:
        """The names of a call, for as long as it writes: calls of one turn run side by side, and
        each waits here for the one before. One that is cancelled lets go and has asked nothing."""
        # Whoever wrote a call that waits here has not read the answer of the one before.
        answered = frozenset(self._asked)
        async with self._one_call:
            new: dict[str, list[str]] = {}
            for one in (one for raw in operations for one in named_entities(raw)):
                if one.same_as is None:
                    new.setdefault(name_key(one.name), []).extend((one.name, *one.aliases))
            # An answer is good for one more call: what that makes is asked about like all else.
            sent_again = answered & self._asked & new.keys()
            new = {key: names for key, names in new.items() if key not in sent_again}
            call = Compared(*(await self._graph.entities_like(self._scope, new, now)
                              if new else ({}, "")))
            yield call
            self._asked = (self._asked - sent_again) | call.asked


def _cause(exc: Exception) -> str:
    cause = str(exc) if isinstance(exc, RetrievalUnavailableError) else type(exc).__name__
    log.warning("names were not compared with all that is held: %s", cause)
    return cause


#: What a read that did not find something licenses her to say (one wording, every note).
_NOT_FOUND_IS_NOT_NEVER = (
    " Something missing here may still have been said: say you did not find it,"
    " not that it was never said."
)


def _read_page(
    result: RetrievalResult, *, now: datetime, room: RoomFacts, dm_rooms: Set[str],
    shown: Set[str] | None, start: datetime, end: datetime,
    search: bool, subject_note: str, kind: SearchKind | None, cap: bool,
) -> tuple[tuple[RetrievedRow, ...], dict]:
    def render(count: int) -> dict:
        selected = result.rows[:count]
        handles = row_handles(selected, reserve=False)
        citable = (shown or set()) | {key for row in selected for key in row.shown_ids()}
        rows = render_graph_rows(
            selected, now=now, reading_room=room, dm_rooms=dm_rooms,
            handles=handles, citable=citable,
        )
        return _read_payload(
            result, selected, handles, rows, start, end, search, subject_note,
            shown is not None, kind=kind,
        )

    count = len(result.rows)
    payload = render(count)
    if cap and not _fits(payload):
        count, payload = _bounded_rows(count, render)
    return result.rows[:count], payload


def _read_payload(
    result: RetrievalResult, selected: tuple[RetrievedRow, ...], handles: Mapping[str, str],
    rows: str, start: datetime, end: datetime, search: bool, subject_note: str,
    already_in_pass: bool, *, kind: SearchKind | None,
) -> dict:
    window = f"{_day(start)} to {_day(end)}"
    if result.coverage is not None:
        label = "Complete" if result.coverage == "complete" else "Partial"
        count = (
            f"At least {result.match_count_at_least}" if result.match_count_at_least is not None
            else str(result.match_count)
        )
        note = (
            f"{label} exact-term coverage for {window}: {count} rows contain these exact"
            " words. Other wordings and other dates are not covered."
        )
        if kind is None:
            note += (
                " This covers exchanges, claims, entities, intentions, episodes, "
                "social posts, pages, and her own outputs. Places and other rollups "
                "require an explicit kind."
            )
        if result.coverage == "partial":
            note += " The result reached a bound."
    elif search and result.status == "partial":
        note = f"The graph read reached a bound in {window}. Exact coverage was not measured."
        if "rows" in result.limits:
            note += " There may be more than is listed: name a shorter time, a person or a kind."
    elif search:
        note = f"Searched {window}. Exact coverage was not measured."
    elif result.status == "partial":
        reasons = ", ".join((*result.limits, *((result.cause,) if result.cause else ())))
        note = partial_note(reasons)
        if result.limits or not result.cause or result.cause != edge_cause(result.rows):
            note += " These are the closest matches only; more exist past the read limit."
    elif result.status == "nothing_found":
        note = f"No graph rows matched in {window}."
    else:
        note = "These graph rows matched in this scope."
    if search and (edge_stop := edge_cause(result.rows)):
        note += f" {partial_note(edge_stop)}"
    if not result.rows or result.status == "partial":
        note += _NOT_FOUND_IS_NOT_NEVER
    if result.cause == "aggregate_input_revoked":
        note += " Some computed rows depend on evidence that is no longer available."
    if result.raw_fallback:
        note += " Showing items because no derived row matched."
    if near := [handles[row.graph_id] for row in selected if row.graph_id in result.near]:
        note += (
            f" Found by a near meaning and not by the words: {', '.join(near)}. Read what each"
            " says before you take it for an answer; if none answers, you found nothing."
        )
    omitted = len(result.rows) - len(selected)
    if already_in_pass:
        note += f" {sum(not row.already_shown for row in selected)} rows are new to this pass."
    if omitted:
        note += (
            f" {omitted} rows left out to fit. Narrow the date range or query, "
            "or read a specific handle at less depth."
        )
        if not selected:
            note += " The first row alone exceeds the limit."
    payload = {
        "status": "partial" if omitted else result.status,
        "note": note + subject_note, "rows": rows,
        "keys": [[row.kind, handles[row.graph_id]] for row in selected],
        **({"rows_omitted": omitted} if omitted else {}),
        **({"coverage": result.coverage} if result.coverage is not None else {}),
        **({"match_count": result.match_count} if result.match_count is not None else {}),
        **({"match_count_at_least": result.match_count_at_least}
           if result.match_count_at_least is not None else {}),
    }
    return _memory_result(payload) if selected else payload


def _fits(payload: dict) -> bool:
    # Strands serializes tool dicts with ensure_ascii=False.
    return len(json.dumps(payload, ensure_ascii=False)) <= MAX_MEMORY_RESULT_CHARS


def _bounded_rows(count: int, render: Callable[[int], dict]) -> tuple[int, dict]:
    kept, payload = 0, render(0)
    high = count - 1
    while kept < high:
        count = (kept + high + 1) // 2
        candidate = render(count)
        if _fits(candidate):
            kept, payload = count, candidate
        else:
            high = count - 1
    return kept, payload


def _day(at: datetime) -> str:
    return at.astimezone(_HKT).isoformat(timespec="minutes")


_GRAPH_NOTES = {
    "ok": "These graph rows matched in this scope.",
    "partial": "The graph read reached a limit.",
    "nothing_found": "No graph rows matched in this scope.",
    "unavailable": "The graph could not be read.",
}


def graph_read_specs(deps) -> dict[str, ToolSpec]:
    """Both loops present validated reads before the SDK records the tool result."""
    graph_read = _make_graph_read(deps)
    graph_search = _make_graph_search(deps)
    read, search = _spec("graph_read", graph_read), _spec("graph_search", graph_search)
    return {spec.name: replace(spec, render_result=render_graph_result) for spec in (read, search)}


def _make_graph_search(deps):
    graph, metrics, room, scope = deps.graph_retrieval, deps.metrics, deps.room, deps.pass_scope

    async def graph_search(
        query: str = "", person: str | None = None, since: str | None = None,
        until: str | None = None, depth: int = 2, exact_terms: list[str] | None = None,
        sender: str | None = None, kind: SearchKind | None = None,
        text: str | None = None,
    ) -> dict:
        """Search the scoped graph. Call this when you need remembered claims,
        conversation, or computed episodes beyond the current context.

        Returns ok, partial, nothing_found or unavailable, with a note.
        Exact terms cover exchanges, claims, entities, intentions, episodes,
        social posts, pages, and her own outputs by default. A kind or a time with
        no query lists what is remembered of it.

        Args:
            query: Topic or phrase to find.
            person: Person ID or name to focus the search.
            since: First day or time to include, as shown in your context.
            until: Last day or time to include, as shown in your context.
            depth: Maximum hops for a read by person alone.
            exact_terms: Literal words or phrases. Count a row matching any term once.
            sender: Person ID of the message author in the rooms you can read.
            kind: Restrict the result to a graph row kind or episode family.
            text: Literal message text to find.
        """
        if (kind is not None and kind not in SEARCH_KINDS) or (sender is not None and person):
            _record_room(metrics, "graph_search", "unavailable", reason="bad_filter")
            return {"status": "unavailable", "note": "Use a graph kind and one person filter."}
        # A place has no indexed text: its query words are exact terms over its kind and label.
        words = query.split() if kind == "place" else ()
        query = "" if words else query
        terms = tuple(dict.fromkeys(
            term.strip() for term in (*(exact_terms or ()), *words, text or "") if term.strip()
        ))
        if text is not None:
            kind = "message"
        since_at = _memory_day(since, end=False) if since is not None else None
        until_at = _memory_day(until, end=True) if until is not None else None
        if (since is not None and since_at is None) or (until is not None and until_at is None):
            _record_room(metrics, "graph_search", "unavailable", reason="bad_date")
            return {"status": "unavailable", "note": "Use ISO dates for since and until."}
        if graph is None or (room is None and (scope is None or not scope.room.whole_unit)):
            _record_room(metrics, "graph_search", "unavailable", reason="unwired")
            return {"status": "unavailable", "note": "The graph reader is unavailable."}
        result = await graph.read(
            room, deps.bound_conversation_id, scope, deps.now_fn(),
            anchors=RetrievalAnchors(query=query.strip(), exact_terms=terms, kind=kind,
                                     by_time=since is not None or until is not None),
            depth=depth, identity=person, since=since_at, until=until_at,
            content_checks=deps.content_checks, search=True, sender=sender,
        )
        _record_room(metrics, "graph_search", result["status"])
        return _with_note(result, _GRAPH_NOTES)

    return graph_search


def _make_graph_read(deps):
    graph, metrics, room, scope = deps.graph_retrieval, deps.metrics, deps.room, deps.pass_scope

    async def graph_read(id: str, depth: int = 1) -> dict:
        """Read a graph row and its neighbours. Call this when you have a graph
        handle and need to inspect it or its connections.

        Returns `status`: ok, partial, nothing_found or unavailable, with a `note`.

        Args:
            id: A graph ID shown on a row or citation. Message numbers are only for replies.
            depth: Maximum hops from the requested row.
        """
        if graph is None or (room is None and (scope is None or not scope.room.whole_unit)):
            _record_room(metrics, "graph_read", "unavailable", reason="unwired")
            return {"status": "unavailable", "note": "The graph reader is unavailable."}
        result = await graph.read(
            room, deps.bound_conversation_id, scope, deps.now_fn(),
            anchors=RetrievalAnchors(graph_ids=(resolve_graph_handle(id),)), depth=depth,
            content_checks=deps.content_checks,
        )
        _record_room(metrics, "graph_read", result["status"])
        return _with_note(result, _GRAPH_NOTES)

    return graph_read
