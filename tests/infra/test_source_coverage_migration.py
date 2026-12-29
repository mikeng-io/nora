"""One reading for every admitted unit: what the conversion keeps, and what stops it."""

import asyncio
import itertools
import json
import random
from datetime import UTC, datetime

import psycopg
import pytest
from alembic import command
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from nora.domain.presence_events import MemberState, coverage_healthy
from nora.domain.rollup import HealthRow
from nora.domain.rollup_response import adapter_up, polls_healthy
from nora.domain.source_coverage import CoverageReference, concluded, judge
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, INTENTION
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_revocations import (
    capture_restore_revocations,
    install_revocations_in,
)
from nora.infra.sql.migrations_runner import alembic_config
from nora.infra.sql.source_coverage import coverage_rows, latest_outcome
from tests.infra.test_retrieval_scope import claim_values

_BEFORE, _AFTER = "0168_document_search", "0169_source_coverage"
_T0 = 1_700_000_000_000
_GAP = 200
_UNITS = ("u1", "u2", "u3")
_CIRCLES = ("near", "far")
_LOCATABLE = [MemberState("live", _T0 - 10_000)]
#: Tables whose rows the conversion changes by design; every other table must not differ.
_GAINS_COVERAGE = {"presence_event", "intention_verdict", "graph_stimulus"}
_CONVERTED = {"source_health", "registry", "row_history", "alembic_version"}

_INSERT = """
    INSERT INTO source_health (source, scope, event, outcome, detail, at_ms, recorded_at,
                               graph_id, unit, occurred_at)
    VALUES (%s, %s, %s, %s, %s, %s, to_timestamp(%s / 1000.0), %s, %s, to_timestamp(%s / 1000.0))
    RETURNING id
"""

def _at(offset):
    return datetime.fromtimestamp((_T0 + offset) / 1000, UTC)


class _Legacy:
    """The registry-era database, written and read the way that version did."""

    def __init__(self, url, dsn):
        self.url = url
        self.conn = psycopg.connect(dsn, autocommit=True)
        self._key = itertools.count(1)

    def reading(self, source, scope, outcome, at, *, units=_UNITS, recorded=None, detail=""):
        """One observation, copied to each unit in one transaction."""
        event = "poll" if source == "presence" else "transition"
        made = {}
        with self.conn.transaction():
            for unit in units or (None,):
                key = None if unit is None else f"health-{next(self._key)}"
                if key:
                    self.conn.execute(
                        "INSERT INTO registry (id, unit, kind, table_name) "
                        "VALUES (%s, %s, 'item', 'source_health')", (key, unit))
                at_ms = _T0 + at
                recorded_ms = at_ms if recorded is None else _T0 + recorded
                (id_,), = self.conn.execute(_INSERT, (
                    source, scope, event, outcome, detail, at_ms, recorded_ms, key, unit, at_ms,
                )).fetchall()
                made[unit] = (id_, key)
        return made

    def graph(self, write):
        """Run a store write against this database."""
        async def run():
            engine = create_async_engine(self.url)
            try:
                return await write(engine)
            finally:
                await engine.dispose()
        return asyncio.run(run())

    def forget(self, unit, key):
        request = f"forget-{next(self._key)}"
        with self.conn.transaction():
            self.conn.execute(
                "INSERT INTO registry (id, unit, kind) VALUES (%s, %s, 'item')", (request, unit))
            self.conn.execute("""
                INSERT INTO forget_request (graph_id, unit, author, targets, delete_now)
                VALUES (%s, %s, 'person', ARRAY[%s], false)
            """, (request, unit, key))

    def rows(self, unit, sources, start, through, recorded):
        """What a unit's coverage decision read when every unit held its own copies."""
        return [HealthRow(*row) for row in self.conn.execute("""
            WITH mine AS (
                SELECT * FROM source_health s WHERE unit = %(unit)s AND state = 'live'
                   AND graph_id IS NOT NULL AND source = ANY(%(sources)s)
                   AND recorded_at <= to_timestamp(%(recorded)s / 1000.0)
                   AND NOT nora_graph_revoked(unit, graph_id, 'source_health', id::text)
            ), used AS (
                SELECT * FROM mine WHERE at_ms >= %(start)s AND at_ms <= %(through)s
                UNION ALL
                (SELECT DISTINCT ON (source, scope) * FROM mine WHERE at_ms < %(start)s
                  ORDER BY source, scope, at_ms DESC, id DESC))
            SELECT source, scope, event, outcome, at_ms FROM used ORDER BY at_ms, source, scope, id
        """, {"unit": unit, "sources": list(sources), "start": start, "through": through,
              "recorded": recorded}).fetchall()]

    def collector_polls(self, scope, low, high, recorded):
        """What a presence boundary's proof read, before the event was placed in a unit."""
        return [HealthRow("presence", *row) for row in self.conn.execute("""
            SELECT DISTINCT scope, 'poll', outcome, at_ms FROM source_health
             WHERE source = 'presence' AND event = 'poll' AND scope = %s
               AND at_ms BETWEEN %s AND %s AND recorded_at <= to_timestamp(%s / 1000.0)
               AND NOT nora_graph_revoked(unit, graph_id, 'source_health', id::text)
        """, (scope, low, high, recorded)).fetchall()]

    def latest(self, unit, source, scope, through, recorded):
        row = self.conn.execute("""
            SELECT outcome FROM source_health WHERE unit = %s AND state = 'live' AND source = %s
               AND scope = %s AND at_ms <= %s AND recorded_at <= to_timestamp(%s / 1000.0)
               AND NOT nora_graph_revoked(unit, graph_id, 'source_health', id::text)
             ORDER BY at_ms DESC, id DESC LIMIT 1
        """, (unit, source, scope, through, recorded)).fetchone()
        return row and row[0]

    def contents(self):
        """Every row of every table the conversion must leave alone."""
        tables = [name for name, in self.conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
        return {
            table: self.conn.execute(
                f"SELECT (to_jsonb(t) - %s::text[])::text FROM {table} t ORDER BY 1",  # noqa: S608
                (["coverage"] if table in _GAINS_COVERAGE else [],)).fetchall()
            for table in tables if table not in _CONVERTED
        }


@pytest.fixture
def legacy(empty_pg_url, pg_admin):
    command.upgrade(alembic_config(empty_pg_url), _BEFORE)
    database = _Legacy(empty_pg_url, pg_admin.dsn(make_url(empty_pg_url).database))
    yield database
    database.conn.close()


def _convert(url):
    command.upgrade(alembic_config(url), _AFTER)


def _current(legacy, query):
    return legacy.conn.execute(query).fetchall()


def _read(url, work):
    async def run():
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                return await work(conn)
        finally:
            await engine.dispose()
    return asyncio.run(run())


def _healthy(rows, sources, start, end):
    return all(
        polls_healthy(rows, scope=scope, start_ms=start, end_ms=end, max_gap_ms=_GAP,
                      require_preceding=True) if source == "presence"
        else adapter_up(rows, platform=source, start_ms=start, end_ms=end, require_preceding=True)
        for source, scope in sources
    )


def _kept_reporting(rows, source, start, end):
    at = sorted(r.at_ms for r in rows if (r.source, r.scope) == source and r.at_ms <= end)
    before = [moment for moment in at if moment <= start][-1:]
    moments = [*before, *(moment for moment in at if moment > start), end]
    return bool(before) and all(b - a <= _GAP for a, b in itertools.pairwise(moments))


def _silence(rows, sources, start, end):
    """An absence also needs each source to have reported through the whole interval."""
    return _healthy(rows, sources, start, end) and all(
        _kept_reporting(rows, source, start, end) for source in sources)


def _deadline(rows, sources, start, end):
    return all(any((r.source, r.scope) == source and start <= r.at_ms <= end for r in rows)
               for source in sources) and _healthy(rows, sources, start, end)


def _generated_history(legacy):
    # Failures, missed polls, uneven membership, late recording, repeats, two outcomes at once.
    pick = random.Random(7)
    keys = []
    for at in range(0, 6_000, 100):
        for circle, units in (("near", _UNITS[:2]), ("far", _UNITS)):
            if pick.random() < 0.12:
                continue
            outcome = "ok" if pick.random() < 0.93 else pick.choice(("timeout", "empty_circle"))
            admitted = units if at < 4_000 else units[1:]
            late = at + pick.choice((0, 0, 0, 0, 350))
            copies = legacy.reading("presence", circle, outcome, at, units=admitted, recorded=late)
            keys.extend((unit, key) for unit, (_, key) in copies.items())
            if pick.random() < 0.04:
                legacy.reading("presence", circle, outcome, at, units=admitted, recorded=late)
            if pick.random() < 0.04:
                legacy.reading("presence", circle, "timeout", at, units=admitted, recorded=late)
        if at % 900 == 0:
            legacy.reading("signal", "", "down" if at == 2_700 else "up", at)
    legacy.reading("presence", "near", "ok", 6_000, units=())
    for unit, key in pick.sample(keys, 6):
        legacy.forget(unit, key)


def _intervals():
    for start in range(300, 5_400, 300):
        for length in (0, 99, 100, 200, 201, 400, 900):
            for shift in (0, 1):
                yield _T0 + start + shift, _T0 + start + shift + length


def test_every_decision_is_the_same_from_one_reading_as_from_each_units_copy(legacy):
    _generated_history(legacy)
    source_sets = (
        (("presence", "near"),), (("presence", "far"),), (("signal", ""),),
        (("presence", "near"), ("presence", "far"), ("signal", "")),
    )
    cases, presence = [], []
    for (start, end), recorded_after in itertools.product(_intervals(), (0, 400)):
        through = end + recorded_after
        for unit, sources in itertools.product(_UNITS, source_sets):
            rows = legacy.rows(unit, {source for source, _ in sources}, start, through, through)
            for rule, decide in (("silence", _silence), ("deadline", _deadline)):
                cases.append((unit, CoverageReference(
                    rule, sources, start, end, through, through, _GAP,
                ), decide(rows, sources, start, end)))
        for circle in _CIRCLES:
            polls = legacy.collector_polls(
                circle, start - _GAP, min(end + _GAP, through), through)
            presence.append((CoverageReference(
                "presence_event", (("presence", circle),), start, end, through, through, _GAP,
            ), coverage_healthy(
                polls, _LOCATABLE, circle=circle, interval=(start, end),
                observed_ms=through, gap_ms=_GAP)))
    latest = {
        (unit, source, at): legacy.latest(unit, *source, _T0 + at, _T0 + at)
        for unit in _UNITS for source in (("presence", "near"), ("presence", "far"), ("signal", ""))
        for at in range(-50, 6_100, 50)
    }
    copies = len(_current(legacy, "SELECT FROM source_health"))

    _convert(legacy.url)

    async def decide(conn):
        judged = [judge(ref, await coverage_rows(conn, ref, unit=unit)) for unit, ref, _ in cases]
        proved = []
        for ref, _ in presence:
            rows = await coverage_rows(conn, ref, unit=None)
            proved.append(concluded(ref, rows, covered=coverage_healthy(
                rows, _LOCATABLE, circle=ref.sources[0][1], interval=(ref.from_ms, ref.to_ms),
                observed_ms=ref.observed_ms, gap_ms=_GAP)))
        newest = {
            key: await latest_outcome(
                conn, unit, *source, through_ms=_T0 + at, recorded_by=_at(at))
            for key in latest for unit, source, at in (key,)
        }
        return judged, proved, newest
    judged, proved, newest = _read(legacy.url, decide)

    assert [ref.state == "covered" for ref in judged] == [covered for *_, covered in cases]
    assert [ref.state == "covered" for ref in proved] == [covered for _, covered in presence]
    assert newest == latest
    for found in ({covered for *_, covered in cases}, {covered for _, covered in presence}):
        assert found == {True, False}
    assert {"ok", "timeout", "up", "down", None} <= set(latest.values())
    assert len(_current(legacy, "SELECT FROM source_health")) < copies


def test_rows_become_one_reading_only_when_one_write_made_them(legacy):
    shared = legacy.reading("presence", "near", "ok", 0, detail="a")
    first = legacy.reading("presence", "near", "ok", 100, units=("u1",))
    second = legacy.reading("presence", "near", "ok", 100, units=("u2",))
    twice = [legacy.reading("presence", "near", "ok", 200, units=("u1",)) for _ in range(2)]
    unplaced = legacy.reading("signal", "", "up", 0, units=())

    _convert(legacy.url)

    assert _current(legacy, "SELECT id, units FROM source_health ORDER BY id") == [
        (shared["u1"][0], list(_UNITS)), (first["u1"][0], ["u1"]), (second["u2"][0], ["u2"]),
        *((made["u1"][0], ["u1"]) for made in twice), (unplaced[None][0], None),
    ]
    assert _current(legacy, """
        SELECT at_ms, extract(epoch FROM recorded_at) * 1000, detail FROM source_health
        ORDER BY id LIMIT 1
    """) == [(_T0, _T0, "a")]


def test_copies_recorded_moments_apart_stay_separate_and_decide_the_same(legacy):
    """The registry-era writer stamped each unit's copy as it wrote it."""
    for step, outcome in enumerate(("ok", "ok", "timeout", "ok", "ok")):
        with legacy.conn.transaction():
            for late, unit in enumerate(_UNITS):
                legacy.reading("presence", "near", outcome, step * 100, units=(unit,),
                               recorded=step * 100 + late)
    source = (("presence", "near"),)
    cases = {
        (unit, start, end): _silence(legacy.rows(
            unit, {"presence"}, _T0 + start, _T0 + end, _T0 + end), source, _T0 + start, _T0 + end)
        for unit in _UNITS for start, end in ((50, 102), (50, 150), (150, 250), (350, 450))}
    assert set(cases.values()) == {True, False}

    _convert(legacy.url)

    assert _current(legacy, "SELECT count(*), max(cardinality(units)) FROM source_health") == [
        (5 * len(_UNITS), 1)]

    async def decide(conn):
        return {key: judge(ref, await coverage_rows(conn, ref, unit=key[0])).state == "covered"
                for key in cases for ref in (CoverageReference(
                    "silence", source, *(_T0 + at for at in (key[1], key[2], key[2], key[2])),
                    _GAP),)}
    assert _read(legacy.url, decide) == cases


def test_one_write_that_repeats_a_unit_keeps_every_row(legacy):
    legacy.reading("presence", "near", "ok", 0, units=("u1", "u1"))
    legacy.reading("presence", "near", "ok", 100, units=("u1", "u2"))

    _convert(legacy.url)

    assert _current(legacy, "SELECT at_ms, units FROM source_health ORDER BY id") == [
        (_T0, ["u1"]), (_T0, ["u1"]), (_T0 + 100, ["u1", "u2"])]


def test_two_readings_of_one_instant_keep_each_units_order(legacy):
    """Two concurrent writes interleave their ids, so each unit has its own newest reading."""
    written = [(outcome, unit, legacy.reading("signal", "", outcome, 0, units=(unit,))[unit][1])
               for outcome, unit in (("up", "u1"), ("down", "u1"), ("down", "u2"), ("up", "u2"))]
    for outcome, unit, key in written:
        legacy.conn.execute(
            "UPDATE registry SET registered_at = to_timestamp(%s) WHERE (id, unit) = (%s, %s)",
            (1 if outcome == "up" else 2, key, unit))
    before = {unit: legacy.latest(unit, "signal", "", _T0, _T0) for unit in ("u1", "u2")}
    assert before == {"u1": "down", "u2": "up"}

    _convert(legacy.url)

    async def newest(conn):
        return {unit: await latest_outcome(conn, unit, "signal", "", through_ms=_T0)
                for unit in before}
    assert _read(legacy.url, newest) == before


def test_a_revoked_copy_is_denied_to_its_unit_and_to_the_collector(legacy):
    shared = legacy.reading("presence", "near", "ok", 0, units=("u1", "u2"))
    alone = legacy.reading("presence", "near", "ok", 100, units=("u1",))
    legacy.forget("u1", shared["u1"][1])
    legacy.forget("u1", alone["u1"][1])
    # A restore can deny a reading that was never placed in a unit.
    unplaced = legacy.reading("presence", "near", "ok", 50, units=())[None][0]
    legacy.conn.execute("""
        INSERT INTO graph_restore_revocation (unit, key_kind, key_value)
        VALUES ('', 'source_health', %s)
    """, (str(unplaced),))

    _convert(legacy.url)

    assert _current(legacy, "SELECT units, revoked FROM source_health ORDER BY at_ms") == [
        (["u2"], False), (None, True), ([], True)]
    everything = CoverageReference(
        "silence", (("presence", "near"),), _T0, _T0 + 100, _T0 + 100, _T0 + 100, _GAP)

    async def read(conn):
        return {unit: [row.at_ms - _T0 for row in await coverage_rows(conn, everything, unit=unit)]
                for unit in ("u1", "u2", None)}
    assert _read(legacy.url, read) == {"u1": [], "u2": [0], None: [0]}


@pytest.mark.parametrize("placed", [False, True], ids=["unplaced", "placed"])
@pytest.mark.parametrize("live", ["unconverted", "expired", "converted"])
def test_a_denial_held_by_the_live_database_reaches_only_its_own_reading(legacy, live, placed):
    """A copy made before a forget is restored under the live database's denials."""
    shared = legacy.reading("presence", "near", "ok", 0, units=("u1", "u2"))
    alone = legacy.reading("presence", "near", "ok", 100, units=("u1",))
    legacy.reading("presence", "near", "ok", 100, units=("u1",))
    unplaced = legacy.reading("presence", "near", "ok", 100, units=())[None][0]
    legacy.reading("presence", "near", "ok", 200, units=("u1", "u2"))
    legacy.reading("presence", "near", "ok", 300, units=())
    held = [(table, row) for table in ("registry", "source_health")
            for row, in _current(legacy, f"SELECT to_jsonb(t) FROM {table} t")]  # noqa: S608

    # The live database goes on: it places one reading, denies three, and may expire them.
    legacy.conn.execute(
        "INSERT INTO registry (id, unit, kind, table_name) "
        "VALUES ('placed', 'u1', 'item', 'source_health')")
    legacy.conn.execute(
        "UPDATE source_health SET unit = 'u1', graph_id = 'placed' WHERE id = %s", (unplaced,))
    for unit, key in (("u2", shared["u2"][1]), ("u1", alone["u1"][1]), ("u1", "placed")):
        legacy.forget(unit, key)
    if live == "converted":
        _convert(legacy.url)
    if live != "unconverted":
        legacy.conn.execute("DELETE FROM source_health")
    overlay = asyncio.run(capture_restore_revocations(legacy.url))

    # The copy is the database as it was before that.
    legacy.conn.execute("DELETE FROM forget_request")
    legacy.conn.execute("DELETE FROM source_health")
    legacy.conn.execute("DELETE FROM registry")
    if live == "converted":
        command.downgrade(alembic_config(legacy.url), _BEFORE)
    for table, row in held:
        legacy.conn.execute(
            f"INSERT INTO {table} SELECT * FROM jsonb_populate_record(NULL::{table}, %s)",  # noqa: S608
            (json.dumps(row),))
    _convert(legacy.url)
    if placed:
        legacy.conn.execute("UPDATE source_health SET units = '{u1,u2}' WHERE units IS NULL")

    async def install(engine):
        async with engine.begin() as conn:
            await install_revocations_in(conn, overlay)
    readings = "SELECT units, revoked FROM source_health ORDER BY id"
    both, one = ["u1", "u2"], ["u1"]
    stored = both if placed else None
    assert _current(legacy, readings) == [
        (both, False), (one, False), (one, False), (stored, False), (both, False), (stored, False)]
    denied = (["u2"], False) if placed else (None, True)
    for _ in range(2):
        legacy.graph(install)
        assert _current(legacy, readings) == [
            (one, False), ([], True), (one, False), denied, (both, False), (stored, False)]


async def _remember(engine):
    """A claim, its citation, an ended intention and the registrations they rest on."""
    graph = SqlCognitiveGraph(engine)
    for key in ("evidence", "claim"):
        await graph.create(CLAIM, claim_values(key, unit="u1"))
    await graph.create(EDGE, {
        "id": "cites", "unit": "u1", "kind": "edge", "basis": "computed", "state": "live",
        "exposure": "internal", "writer": "fixture", "type": "cites",
        "src_id": "claim", "dst_id": "evidence", "asserted_at": _at(0),
    })
    await graph.create(INTENTION, {
        "id": "waiting", "unit": "u1", "kind": "intention", "basis": "committed",
        "state": "open", "writer": "fixture", "exposure": "internal", "owner": "nora",
        "owed_to": "person", "form": "achieve", "done_when": "Generated condition",
        "done_when_form": "untyped", "asserted_at": _at(0), "deadline": _at(1_000),
        "delivery_mode": "when_it_comes_up",
    })


_QUEUED = """
    INSERT INTO registry (id, unit, kind) VALUES ('verdict', 'u1', 'aggregate');
    INSERT INTO intention_verdict (graph_id, unit, kind, basis, exposure, writer, state,
        intention_id, ending, ended_at, form, owed_to)
    VALUES ('verdict', 'u1', 'aggregate', 'computed', 'internal', 'fixture', 'live',
        'waiting', 'leaked', now(), 'achieve', 'person');
    INSERT INTO graph_stimulus (unit, kind, graph_id, eligible_at, source)
    VALUES ('u1', 'absence', 'evidence', now(), 'rollup');
    INSERT INTO graph_stimulus_claim (unit, kind, graph_id, occurrence, claimant, pass_id, state,
        claimed)
    VALUES ('u1', 'absence', 'evidence', '', 'wake', 'pass', 'claimed', now());
"""


def test_the_graph_and_its_open_work_are_untouched(legacy):
    legacy.reading("presence", "near", "ok", 0)
    legacy.graph(_remember)
    legacy.conn.execute(_QUEUED)
    held = legacy.contents()
    assert all(held[table] for table in (
        "claim", "edge", "intention", "intention_verdict", "graph_stimulus",
        "graph_stimulus_claim"))
    others = "SELECT * FROM registry WHERE table_name IS DISTINCT FROM 'source_health' ORDER BY id"
    registered = _current(legacy, others)
    history = "SELECT * FROM row_history WHERE image->>'id' = 'claim' ORDER BY id"
    versions = _current(legacy, history)
    assert registered and versions

    _convert(legacy.url)

    assert legacy.contents() == held
    assert _current(legacy, others) == registered == _current(
        legacy, "SELECT * FROM registry ORDER BY id")
    assert _current(legacy, history) == versions
    assert _current(legacy, """
        SELECT count(*) FROM row_history
         WHERE table_name = 'source_health' OR image->>'table_name' = 'source_health'
    """) == [(0,)]


@pytest.mark.parametrize(("place", "statement"), [
    ("edge.dst_id", "UPDATE edge SET dst_id = %(key)s"),
    ("graph_stimulus.graph_id", "UPDATE graph_stimulus SET graph_id = %(key)s"),
    ("graph_stimulus.dependents", "UPDATE graph_stimulus SET dependents = ARRAY[%(key)s]"),
    ("intention_verdict.witness_id", "UPDATE intention_verdict SET witness_id = %(key)s"),
    ("self_tension.citations", """
        INSERT INTO self_tension (unit, source, doctrine_file, doctrine_line, doctrine_text,
            would_have_said, citations, why, written_at, established_by)
        VALUES ('u1', 'lesson', 'f', 1, 'text', 'text', ARRAY[%(key)s], 'why', 1, 'fixture')
     """),
    ("claim.content", "UPDATE claim SET content = jsonb_build_object('seen', %(key)s::text) "
                      "WHERE id = 'claim'"),
])
def test_a_link_to_a_registration_stops_the_conversion_and_changes_nothing(
    legacy, place, statement,
):
    legacy.graph(_remember)
    legacy.conn.execute(_QUEUED)
    legacy.conn.execute("DELETE FROM graph_stimulus_claim")
    key = legacy.reading("presence", "near", "ok", 0)["u1"][1]
    legacy.conn.execute(statement, {"key": key})
    rows = "SELECT to_jsonb(s) FROM source_health s ORDER BY id"
    held = legacy.contents(), _current(legacy, rows), _current(
        legacy, "SELECT * FROM registry ORDER BY id, unit")

    with pytest.raises(Exception, match=f"unresolved links to source readings: .*{place}: 1"):
        _convert(legacy.url)

    assert (legacy.contents(), _current(legacy, rows), _current(
        legacy, "SELECT * FROM registry ORDER BY id, unit")) == held


@pytest.mark.parametrize("held", [
    {"content": {"seen": ["near", {"by": "KEY"}]}}, {"replaces": "KEY"}, {"tags": ["KEY"]},
])
def test_an_earlier_version_that_names_a_registration_stops_the_conversion(legacy, held):
    key = legacy.reading("presence", "near", "ok", 0)["u1"][1]
    image = json.dumps({"id": "claim", "unit": "u1", **held}).replace("KEY", key)
    legacy.conn.execute("""
        INSERT INTO row_history (table_name, row_key, op, image, recorded_at,
            superseded_at, superseded_by)
        VALUES ('claim', '{"id": "claim", "unit": "u1"}', 'insert', %s,
            now(), now(), 1)
    """, (image,))

    with pytest.raises(Exception, match="unresolved links to source readings: row_history: 1"):
        _convert(legacy.url)
    assert _current(legacy, "SELECT count(*) FROM source_health") == [(len(_UNITS),)]


def test_an_interrupted_conversion_leaves_the_old_rows_and_starts_again(legacy):
    legacy.reading("presence", "near", "ok", 0)
    legacy.conn.execute("ALTER TABLE graph_stimulus ADD COLUMN coverage JSONB")
    rows = "SELECT to_jsonb(s) FROM source_health s ORDER BY id"
    held = _current(legacy, rows)
    with pytest.raises(Exception, match="already exists"):
        _convert(legacy.url)
    assert _current(legacy, rows) == held
    assert len(held) == len(_UNITS)

    legacy.conn.execute("ALTER TABLE graph_stimulus DROP COLUMN coverage")
    _convert(legacy.url)
    assert _current(legacy, "SELECT units FROM source_health") == [(list(_UNITS),)]


def test_a_database_that_holds_readings_cannot_go_back(legacy):
    legacy.reading("presence", "near", "ok", 0)
    _convert(legacy.url)
    with pytest.raises(RuntimeError, match="Restore the copy"):
        command.downgrade(alembic_config(legacy.url), _BEFORE)
    assert _current(legacy, "SELECT count(*) FROM source_health") == [(1,)]
