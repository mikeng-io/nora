"""A wake at a past clock reads, renders and searches every row as it stood then."""

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import RoomFacts
from nora.infra.sql.cognitive_graph_schema import GRAPH_EXCHANGE, GRAPH_SEARCH, REGISTRY
from nora.infra.sql.history import CAPTURE_SETTING
from nora.infra.sql.schema import (
    MEDIA_OBJECTS,
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGES,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROLLUP_BUILD,
    ROLLUP_COLOCATION,
    ROLLUP_DAYBOOK,
    ROLLUP_OUTING,
    ROW_HISTORY,
)
from nora.memory import wire
from nora.memory.adapters.graph_row_render import render_graph_rows
from nora.memory.adapters.query_engine_clock import clock_search
from nora.memory.adapters.query_engine_matches import ranked_matches
from nora.memory.domain.clock_projection import recording_clock_projection
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import RetrievalAnchors
from tests.infra.test_retrieval_scope import AT, PERSON, READ, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

HKT = timezone(timedelta(hours=8))
MODEL = "fixture-model"
BUDGET = GraphReadBudget(20, 128, 4, 20, 20, 12)


def _at(hour: int, minute: int, day: int = 2) -> datetime:
    """A moment on the fixture's day, the day after `AT`, in the render zone."""
    return datetime(2026, 11, day, hour, minute, tzinfo=HKT)


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _axis(index: int) -> list[float]:
    vector = [0.0] * 2048
    vector[index] = 1.0
    return vector


async def _build(scenario) -> int:
    async with scenario.engine.begin() as conn:
        return await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="generated", status="current",
            through_ms=_ms(_at(23, 59)), detail={},
        ).returning(ROLLUP_BUILD.c.id))


async def _stay(
    scenario, build: int, key: str, start: datetime, end: datetime | None, label: str,
    *, folded: datetime | None = None,
) -> tuple[int, int]:
    """A stay at a labelled place; `end` None writes it still open. Native ids back."""
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": f"{key}-place", "unit": UNIT, "kind": "aggregate",
             "table_name": "presence_derived_places"},
            {"id": key, "unit": UNIT, "kind": "aggregate", "table_name": "presence_stays"},
        ])
        place = await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
            subject_id=PERSON, circle_id="generated-circle", lat=1.0, lng=2.0, radius_m=5.0,
            source_kind="unlabeled", label=label, place_confidence=0.8,
            first_seen_ts=_ms(start), last_seen_ts=_ms(start), build_id=build,
            build_lineage={}, graph_id=f"{key}-place", unit=UNIT, identities=[PERSON],
            occurred_at=start, asserted_at=start, valid_from=start, valid_to=start,
        ).returning(PRESENCE_DERIVED_PLACES.c.id))
        stay = await conn.scalar(sa.insert(PRESENCE_STAYS).values(
            subject_id=PERSON, person_id=PERSON, circle_id="generated-circle",
            started_ts=_ms(start), ended_ts=_ms(end or start), lat=1.0, lng=2.0,
            radius_m=5.0, fix_count=2, place_id=place, build_id=build, build_lineage={},
            graph_id=key, unit=UNIT, identities=[PERSON], occurred_at=start,
            asserted_at=folded or end or start, valid_from=start, valid_to=end,
        ).returning(PRESENCE_STAYS.c.id))
    return stay, place


async def _held_since(scenario, at: datetime, *rows: tuple[str, int]) -> None:
    """Date each row's captured versions at `at`, as if the writer wrote them then."""
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        for table, native in rows:
            await conn.execute(sa.update(ROW_HISTORY).where(
                ROW_HISTORY.c.table_name == table, ROW_HISTORY.c.row_key == {"id": native},
            ).values(recorded_at=at))


async def _embed(scenario, vectors: dict[str, list[float]], *, from_bytes=()) -> None:
    async with scenario.engine.begin() as conn:
        for key, vector in vectors.items():
            await conn.execute(sa.update(GRAPH_SEARCH).where(
                GRAPH_SEARCH.c.unit == UNIT, GRAPH_SEARCH.c.graph_id == key,
            ).values(embedding=vector, embedding_model=MODEL, embedded_at=1,
                     embed_input="bytes" if key in from_bytes else "text"))


async def _refresh(scenario, key: str, source: str) -> None:
    """Refresh a row's search text from its source, as the index's triggers and rebuild do."""
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text(
            "SELECT nora_graph_search_refresh(:unit, :id, :source)"
        ), {"unit": UNIT, "id": key, "source": source})


def _graph(scenario):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    return wire.graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
    )


async def _found(scenario, clock: datetime | None, *, query=None, vector=None):
    """A lexical or vector search's (status, ids, stop) at `clock`, or live with None."""
    time = GraphReadTime(AT if clock is None else clock, event_ceiling=clock)
    async with _graph(scenario).open_audience(READ, frozenset(), time, BUDGET) as read:
        result = await (read.lexical(query) if vector is None else read.vector(vector, MODEL))
    return result.status, tuple(row.graph_id for row in result.values), result.stop


async def _exact(scenario, clock: datetime, *terms: str) -> tuple[str, ...]:
    result = await scenario.service().search(
        READ, RetrievalAnchors(exact_terms=terms),
        declaration("wake_history").bounds(clock, clock=clock),
        concerns=frozenset(), as_of=None, already_shown=frozenset(), now=clock,
    )
    assert result.status in ("ok", "nothing_found"), result
    return tuple(row.graph_id for row in result.rows)


async def _read(scenario, clock: datetime | None, *keys: str):
    bounds = (
        declaration("wake").bounds(_at(23, 0)) if clock is None
        else declaration("wake_history").bounds(clock, clock=clock)
    )
    return await scenario.service().retrieve(READ, RetrievalAnchors(graph_ids=keys), bounds)


async def _text_at(scenario, clock: datetime | None, key: str) -> str | None:
    """The text search matches for `key` at `clock`, or its stored text live."""
    if clock is None:
        text, joined = GRAPH_SEARCH.c.text, GRAPH_SEARCH
    else:
        state = clock_search(UNIT, clock)
        text, joined = state.text, state.joined()
    async with scenario.engine.connect() as conn:
        return await conn.scalar(sa.select(text).select_from(joined).where(
            GRAPH_SEARCH.c.unit == UNIT, GRAPH_SEARCH.c.graph_id == key,
        ))


async def test_history_reads_an_open_stay_as_open(scenario):
    from nora.app.graph_replay import GraphReplay
    from nora.infra.sql.graph_replay_prepare import bootstrap_ready
    from nora.testing.scripted_agent import ScriptedTurn
    from tests.infra.test_replay_receipt import ScriptedReplay, receipts

    start, end, folded = _at(7, 55), _at(11, 30), _at(11, 35)
    stay, place = await _stay(
        scenario, await _build(scenario), "generated-open-stay", start, end, "Harbourview",
        folded=folded,
    )
    await _held_since(scenario, start, ("presence_stays", stay), ("presence_derived_places", place))
    await scenario.item("early-look", "Generated early observation", at=_at(8, 2))
    await scenario.item("late-look", "Generated late observation", at=_at(11, 31))
    look = ScriptedTurn(tool_calls=[("graph_read", {"id": "generated-open-stay"})])
    model = ScriptedReplay(scenario, [([look], 5), ([look], 5)])
    await bootstrap_ready(scenario.engine)

    report = await GraphReplay(receipts(scenario), 1).run(UNIT, _at(11, 31), model)

    assert report.closed == 2 and report.failed is None
    early, late = (json.dumps(wake.seen, default=str) for wake in model.models)
    assert "open since 2026-11-02 Mon 07:55" in early and "Harbourview" in early
    # Neither the end, its instant in any form, nor the fold that wrote it after.
    for later in ("11:30", "11:35", "2026-11-02T03:30", str(_ms(end)), str(_ms(folded))):
        assert later not in early, later
    assert "2026-11-02 Mon 07:55" in late and "to 2026-11-02 Mon 11:30" in late
    assert "open since" not in late and "11:35" not in late


async def _exchange_spanning(scenario, key: str, start: datetime, end: datetime) -> None:
    await scenario.exchange(key, "Generated spanning talk", at=start)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id == key,
        ).values(occurred_at=end, asserted_at=end, valid_to=end))


async def _touched_after(scenario, message: str, at: datetime, *, deleted: bool) -> None:
    """Delete or edit `message` at `at`, after the exchange citing it was written."""
    async with scenario.engine.begin() as conn:
        native, sender = (await conn.execute(sa.select(MESSAGES.c.id, MESSAGES.c.sender_id).where(
            MESSAGES.c.unit == UNIT, MESSAGES.c.graph_id == message,
        ))).one()
        if deleted:
            await conn.execute(sa.insert(MESSAGE_DELETE).values(
                message_id=native, sender_id=sender, person_id=PERSON, ts=_ms(at),
            ))
        else:
            await conn.execute(sa.insert(MESSAGE_EDIT).values(
                message_id=native, ts=_ms(at), body="Generated later wording",
            ))


async def _daybook(scenario, build: int, key: str, day: int) -> None:
    start = _at(0, 0, day)
    end = start + timedelta(days=1) - timedelta(milliseconds=1)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=key, unit=UNIT, kind="aggregate", table_name="rollup_daybook",
        ))
        await conn.execute(sa.insert(ROLLUP_DAYBOOK).values(
            build_id=build, unit=UNIT, build_lineage={}, valid_from_ms=_ms(start),
            valid_to_ms=_ms(end), as_of_ms=_ms(end), person_id=PERSON,
            local_date=date(2026, 11, day).isoformat(), graph_id=key, identities=[PERSON],
            occurred_at=start, asserted_at=end, valid_from=start, valid_to=end,
            stays=[], stay_ms=0, home_ms=0, colocation_ms=0, with_persons=[], outings=0,
            rooms={}, messages=3, reactions=0,
        ))


async def test_history_projection_exchange_exception_and_rollups(scenario):
    clock = _at(8, 5)
    await scenario.exchange("generated-settled", "Generated settled talk", at=_at(7, 30))
    await _exchange_spanning(scenario, "generated-spanning", _at(8, 0), _at(8, 10))
    deleted = await scenario.exchange("generated-deleted", "Generated deleted talk", at=_at(7, 0))
    edited = await scenario.exchange("generated-edited", "Generated edited talk", at=_at(7, 10))
    await _touched_after(scenario, deleted, _at(9, 0), deleted=True)
    await _touched_after(scenario, edited, _at(9, 0), deleted=False)
    build = await _build(scenario)
    await _daybook(scenario, build, "generated-day-before", 1)
    await _daybook(scenario, build, "generated-day-of", 2)
    talks = ("generated-settled", "generated-spanning", "generated-deleted", "generated-edited")

    with recording_clock_projection() as withheld:
        replayed = await _read(scenario, clock, *talks)
        before = await _read(scenario, clock, "generated-day-before")
        during = await _read(scenario, clock, "generated-day-of")
    live = await _read(scenario, None, "generated-edited", "generated-day-of")

    def exchanges(result):
        return {row.graph_id for row in result.rows if row.source == "graph_exchange"}

    assert exchanges(replayed) == {"generated-settled"}
    assert before.status == "ok" and "generated-day-before" in {r.graph_id for r in before.rows}
    assert (during.status, during.cause) == ("unavailable", "aggregate_after_clock")
    assert withheld.receipt() == {
        "spanning_exchanges": 1, "changed_exchanges": 2, "unavailable_spans": 1,
        "lexical_only_open": 0, "lexical_only_revised": 0, "open_unproven": 0,
        "uncounted_vector_scopes": 0,
    }
    # The clock is what withholds them: live, the same reads show both.
    assert live.status == "ok" and exchanges(live) == {"generated-edited"}
    assert "generated-day-of" in {row.graph_id for row in live.rows}


async def test_tau_projection_shared_and_vector_only_when_equal(scenario):
    clock = _at(9, 0)
    build = await _build(scenario)
    held, held_place = await _stay(
        scenario, build, "generated-held-stay", _at(7, 0), _at(7, 30), "Old Pier",
    )
    await _held_since(
        scenario, _at(7, 0), ("presence_stays", held), ("presence_derived_places", held_place),
    )
    # Its versions were captured only after the clock: its label has no version then.
    await _stay(scenario, build, "generated-unheld-stay", _at(7, 40), _at(8, 0), "Quiet Garden")
    await scenario.claim("generated-claim", content={"text": "Generated harbour note"},
                         asserted_at=_at(8, 30))
    await _embed(scenario, {"generated-held-stay": _axis(0), "generated-unheld-stay": _axis(0),
                            "generated-claim": _axis(1)})

    read = await _read(scenario, clock, "generated-held-stay", "generated-unheld-stay")
    content = {row.graph_id: row.content for row in read.rows}
    held_text = await _text_at(scenario, clock, "generated-held-stay")
    unheld_text = await _text_at(scenario, clock, "generated-unheld-stay")
    _, vector_ids, _ = await _found(scenario, clock, vector=_axis(0))
    _, live_ids, _ = await _found(scenario, None, vector=_axis(0))

    # One projection: what the render shows is what search matches, the label included.
    assert content["generated-held-stay"] == {"kind": "stay", "place_label": "Old Pier"}
    assert held_text == await _text_at(scenario, None, "generated-held-stay")
    assert "Old Pier" in held_text
    assert content["generated-unheld-stay"] == {"kind": "stay"}
    assert unheld_text is not None and PERSON in unheld_text and "Quiet Garden" not in unheld_text
    assert "Quiet Garden" in await _text_at(scenario, None, "generated-unheld-stay")
    assert await _exact(scenario, clock, "Old Pier") == ("generated-held-stay",)
    assert await _exact(scenario, clock, "Quiet Garden") == ()
    assert await _exact(scenario, clock, "OLD PIER", "Quiet Garden") == ("generated-held-stay",)
    # Only a row whose text then equals its stored text keeps its vector.
    assert set(vector_ids) == {"generated-held-stay", "generated-claim"}
    assert set(live_ids) == {"generated-held-stay", "generated-unheld-stay", "generated-claim"}
    found = await _found(scenario, clock, query=unheld_text)
    assert "generated-unheld-stay" in found[1]


async def _media(scenario) -> str:
    from tests.infra.test_media_item_search import _append_scenario_visual

    await _append_scenario_visual(scenario, ROOM, PERSON, "a" * 64)
    async with scenario.engine.connect() as conn:
        return await conn.scalar(sa.text("SELECT graph_id FROM media_item"))


async def _truncated_store(scenario) -> tuple[str, int]:
    """Store A: everything as it stood at the clock, with an open stay written open."""
    build = await _build(scenario)
    await scenario.claim("generated-claim", content={"text": "Generated harbour note"},
                         asserted_at=_at(8, 0))
    media = await _media(scenario)
    opened, opened_place = await _stay(
        scenario, build, "generated-open", _at(8, 40), None, "Lantern Wharf",
    )
    closed, closed_place = await _stay(
        scenario, build, "generated-closed", _at(7, 0), _at(7, 30), "Old Pier",
    )
    await _held_since(scenario, _at(8, 40), ("presence_stays", opened),
                      ("presence_derived_places", opened_place))
    await _held_since(scenario, _at(7, 0), ("presence_stays", closed),
                      ("presence_derived_places", closed_place))
    await _embed(scenario, {media: _axis(2), "generated-open": _axis(3),
                            "generated-closed": _axis(4), "generated-claim": _axis(5)},
                 from_bytes=(media,))
    return media, closed_place


async def _after_the_clock(scenario, media: str, closed_place: int) -> None:
    """Make store A the full store B: a term, a reading, an end and a relabel, all later."""
    await scenario.claim("generated-later", content={"text": "kumquat lemonade"},
                         asserted_at=_at(10, 0))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(
            sha256="a" * 64, media_type="image/png", size=8, source="inbound",
            title="Lighthouse beacon", description="Lighthouse beacon at dusk", content="",
            provenance={}, created_at_ms=1,
        ))
        await conn.execute(sa.update(PRESENCE_STAYS).where(
            PRESENCE_STAYS.c.graph_id == "generated-open",
        ).values(valid_to=_at(11, 0), ended_ts=_ms(_at(11, 0))))
        await conn.execute(sa.update(PRESENCE_DERIVED_PLACES).where(
            PRESENCE_DERIVED_PLACES.c.id == closed_place,
        ).values(label="New Quay"))
    await _refresh(scenario, "generated-closed", "presence_stays")
    # The embed worker re-embeds every row whose text changed.
    await _embed(scenario, {"generated-open": _axis(3), "generated-closed": _axis(4),
                            "generated-later": _axis(5)})


async def _observe(scenario, clock: datetime, open_text: str) -> dict[str, Any]:
    with recording_clock_projection() as withheld:
        seen: dict[str, Any] = {
            "term": await _found(scenario, clock, query="kumquat lemonade"),
            "reading": await _found(scenario, clock, query="Lighthouse beacon"),
            "bytes": await _found(scenario, clock, vector=_axis(2)),
            "open_lexical": await _found(scenario, clock, query=open_text),
            "open_exact": await _exact(scenario, clock, "Lantern Wharf"),
            "open_vector": await _found(scenario, clock, vector=_axis(3)),
            "closed_exact": await _exact(scenario, clock, "Old Pier"),
            "relabel_exact": await _exact(scenario, clock, "New Quay"),
            "closed_vector": await _found(scenario, clock, vector=_axis(4)),
        }
        read = await _read(scenario, clock, "generated-open")
    seen["open_row"] = [(row.valid_to, row.content) for row in read.rows
                        if row.graph_id == "generated-open"]
    seen["receipt"] = withheld.receipt()
    return seen


def _without_relabelled(found):
    status, ids, stop = found
    return status, tuple(key for key in ids if key != "generated-closed"), stop


async def test_history_search_ignores_post_tau_text_and_vectors(scenario):
    clock = _at(9, 0)
    media, closed_place = await _truncated_store(scenario)
    open_text = await _text_at(scenario, clock, "generated-open")
    assert open_text is not None and "Lantern Wharf" in open_text
    a = await _observe(scenario, clock, open_text)
    await _after_the_clock(scenario, media, closed_place)
    b = await _observe(scenario, clock, open_text)
    stored_b = await _text_at(scenario, None, "generated-open")

    # Nothing that exists only after the clock changes ids, order or coverage at it, apart
    # from the relabelled row's own vector, which has a separate expectation per store.
    for key in ("term", "reading", "open_lexical", "open_exact", "closed_exact",
                "relabel_exact", "open_row"):
        assert a[key] == b[key], key
    for key in ("bytes", "open_vector"):
        assert _without_relabelled(a[key]) == _without_relabelled(b[key]), key
    assert a["term"][1] == a["reading"][1] == ()
    assert a["bytes"][1][0] == media
    # Open at the clock: found by its text then, never by vector, never with its end.
    assert "generated-open" in a["open_lexical"][1] and a["open_exact"] == ("generated-open",)
    assert "generated-open" not in a["open_vector"][1]
    assert a["open_row"] == [(None, {"kind": "stay", "place_label": "Lantern Wharf"})]
    assert stored_b is not None and "2026-11-02T03:00" in stored_b
    assert "2026-11-02T03:00" not in open_text
    # Closed before the clock and relabelled after: found by its label then in both;
    # vector-ranked in A, lexical only in B, and B's receipt says why.
    assert a["closed_exact"] == ("generated-closed",) and a["relabel_exact"] == ()
    assert a["closed_vector"][1][0] == "generated-closed"
    assert "generated-closed" not in b["closed_vector"][1]
    assert a["receipt"]["lexical_only_revised"] == 0
    assert b["receipt"]["lexical_only_revised"] == 1
    assert a["receipt"]["lexical_only_open"] == b["receipt"]["lexical_only_open"] == 1


async def _together(
    scenario, build: int, table: sa.Table, key: str, start: datetime, end: datetime,
    *, ongoing: bool,
) -> int:
    """A co-location or outing to `end`; `ongoing`: a stay in progress still reaches it."""
    values = {
        "build_id": build, "unit": UNIT, "build_lineage": {}, "valid_from_ms": _ms(start),
        "valid_to_ms": _ms(end), "as_of_ms": _ms(end), "persons": [PERSON], "lat": 1.0,
        "lng": 2.0, "place_label": "Night Market", "open": int(ongoing), "graph_id": key,
        # Folded two minutes after its newest evidence, still before the clock.
        "occurred_at": start, "asserted_at": end + timedelta(minutes=2), "valid_from": start,
        "valid_to": end,
    }
    if table is ROLLUP_COLOCATION:
        values |= {"radius_m": 5.0, "at_home_of": [], "homes_unknown": [], "stay_count": 2}
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=key, unit=UNIT, kind="aggregate", table_name=table.name,
        ))
        return await conn.scalar(sa.insert(table).values(values).returning(table.c.id))


async def test_history_reads_open_colocation_and_outing_as_open(scenario):
    clock = _at(9, 0)
    build = await _build(scenario)
    # Still together now: its newest overlap (08:40) is before the clock.
    await _together(scenario, build, ROLLUP_COLOCATION, "generated-together", _at(8, 0),
                    _at(8, 40), ongoing=True)
    # Open as recorded at the clock, closed by a later fold.
    later = await _together(scenario, build, ROLLUP_OUTING, "generated-closed-later", _at(8, 0),
                            _at(8, 40), ongoing=True)
    await _held_since(scenario, _at(8, 40), ("rollup_outing", later))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(ROLLUP_OUTING).where(ROLLUP_OUTING.c.id == later).values(
            open=0,
        ))
    # Closed as recorded by the clock: the control.
    ended = await _together(scenario, build, ROLLUP_COLOCATION, "generated-ended", _at(8, 0),
                            _at(8, 30), ongoing=False)
    await _held_since(scenario, _at(8, 35), ("rollup_colocation", ended))
    # Closed now, with no version held at the clock to say when: shown open, and counted.
    await _together(scenario, build, ROLLUP_OUTING, "generated-unproven", _at(8, 0),
                    _at(8, 30), ongoing=False)
    keys = ("generated-together", "generated-closed-later", "generated-ended",
            "generated-unproven")

    with recording_clock_projection() as withheld:
        read = await _read(scenario, clock, *keys)
    rows = {row.graph_id: row for row in read.rows}
    room = RoomFacts("signal", frozenset({ROOM}), UNIT, None)
    lines = dict(zip(keys, render_graph_rows(
        tuple(rows[key] for key in keys), now=clock, reading_room=room, dm_rooms=frozenset(),
    ).splitlines(), strict=True))
    live = await _read(scenario, None, "generated-together")

    for key in ("generated-together", "generated-closed-later", "generated-unproven"):
        assert rows[key].valid_to is None and rows[key].content["open"] is True, key
        assert "open since 2026-11-02 Mon 08:00" in lines[key], key
        assert "08:30" not in lines[key] and "08:40" not in lines[key], key
        text = await _text_at(scenario, clock, key)
        assert text is not None and PERSON in text, key
        assert "2026-11-02T00:30" not in text and "2026-11-02T00:40" not in text, key
    # The label is an in-place field: shown only where a version held at the clock has it.
    assert rows["generated-closed-later"].content["place_label"] == "Night Market"
    assert "place_label" not in rows["generated-together"].content
    assert rows["generated-ended"].valid_to == _at(8, 30)
    assert "to 2026-11-02 Mon 08:30" in lines["generated-ended"]
    assert "2026-11-02T00:30" in (await _text_at(scenario, clock, "generated-ended") or "")
    assert withheld.receipt()["open_unproven"] == 1
    assert [row.valid_to for row in live.rows if row.graph_id == "generated-together"] == [
        _at(8, 40),
    ]


async def _trip(scenario, build: int, key: str, start: datetime, roads: list[str]) -> None:
    """A trip still open, its road sequence so far."""
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=key, unit=UNIT, kind="aggregate", table_name="presence_trips",
        ))
        await conn.execute(sa.insert(PRESENCE_TRIPS).values(
            subject_id=PERSON, person_id=PERSON, circle_id="generated-circle",
            started_ts=_ms(start), ended_ts=_ms(start), distance_m=0.0, avg_speed_kmh=0.0,
            fix_count=1, sequence=roads, build_id=build, build_lineage={}, graph_id=key,
            unit=UNIT, identities=[PERSON], occurred_at=start, asserted_at=start,
            valid_from=start, valid_to=None,
        ))


async def _ranked(scenario, clock: datetime | None, query: str, *, vector=None, budget=BUDGET):
    time = GraphReadTime(_at(23, 0)) if clock is None else GraphReadTime(clock, clock)
    async with _graph(scenario).open_audience(READ, frozenset(), time, budget) as read:
        rows = await ranked_matches(
            read, RetrievalAnchors(query=query), 5,
            **({} if vector is None else {"model": MODEL, "embedding": vector}),
        )
    return tuple(row.graph_id for row in rows)


async def test_history_search_ignores_a_trips_later_roads(scenario):
    clock = _at(9, 0)
    await _trip(scenario, await _build(scenario), "generated-trip", _at(8, 30),
                ["Lanternway Rise"])
    queries = ("Kumquat Avenue", "Lanternway Rise")
    before = [await _ranked(scenario, clock, query) for query in queries]
    # The trip goes on after the clock, onto a road seen only then, and closes.
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(PRESENCE_TRIPS).where(
            PRESENCE_TRIPS.c.graph_id == "generated-trip",
        ).values(sequence=["Lanternway Rise", "Kumquat Avenue"], valid_to=_at(10, 0),
                 ended_ts=_ms(_at(10, 0))))
    after = [await _ranked(scenario, clock, query) for query in queries]
    stored = await _text_at(scenario, None, "generated-trip")

    assert stored is not None and "Kumquat Avenue" in stored
    assert after == before == [(), ()]
    assert "Lanternway Rise" not in (await _text_at(scenario, clock, "generated-trip") or "")
    assert await _ranked(scenario, None, "Kumquat Avenue") == ("generated-trip",)


async def test_history_search_never_ranks_an_exchange_changed_after_the_clock(scenario):
    clock = _at(9, 0)
    query = "kumquat lantern talk"
    await scenario.exchange("generated-provable", "kumquat lantern talks", at=_at(7, 0))
    edited = await scenario.exchange("generated-edited", "harbour chat", at=_at(8, 0))
    near = [0.0] * 2048
    near[0], near[1] = 0.96, 0.28
    await _embed(scenario, {"generated-provable": near, "generated-edited": _axis(1)})
    tight = GraphReadBudget(20, 1, 4, 20, 1, 12)

    before = (await _ranked(scenario, clock, query, budget=tight),
              await _ranked(scenario, clock, query, vector=_axis(0), budget=tight))
    # After the clock its message is edited into the query's words, and the exchange is
    # refolded and re-embedded nearest the query: both would win the one candidate slot.
    await _touched_after(scenario, edited, _at(10, 0), deleted=False)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id == "generated-edited",
        ).values(text=f"Unknown: {query}", asserted_at=_at(10, 0)))
    await _embed(scenario, {"generated-edited": _axis(0)})
    after = (await _ranked(scenario, clock, query, budget=tight),
             await _ranked(scenario, clock, query, vector=_axis(0), budget=tight))

    assert before == after == (("generated-provable",), ("generated-provable",))
    assert await _ranked(scenario, None, query, budget=tight) == ("generated-edited",)
