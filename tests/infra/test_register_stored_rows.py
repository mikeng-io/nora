"""Stored Record and Rollup registration on generated Postgres data."""

from datetime import UTC, datetime, timedelta
from time import monotonic

import pytest
import sqlalchemy as sa

from nora.domain.graph_registration import identities_column
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    GRAPH_EXCHANGE,
    GRAPH_RESTORE_REVOCATION,
    GRAPH_STIMULUS,
    REGISTRY,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import (
    MESSAGES,
    METADATA,
    PRESENCE_STAYS,
    ROLLUP_COLOCATION,
    SOURCE_HEALTH,
)
from nora.memory.adapters.stored_row_registration import SqlStoredRows
from nora.memory.app.register_stored_rows import RegisterStoredRows
from nora.memory.domain.registration import BACKFILL_AGGREGATE_FAMILIES, BACKFILL_ITEM_SOURCES
from tests.infra.test_aggregate_registration import (
    _CIRCLE,
    _UNITS,
    _build_rollup,
    _place,
    _record,
    _rollup_registration,
    _store,
)
from tests.infra.test_cognitive_graph_schema import PLANES as KIND_PLANES
from tests.infra.test_item_registration import _SECOND, _UNIT, _registration, _Writer

pytestmark = pytest.mark.fresh_database

TABLES = (*BACKFILL_ITEM_SOURCES, *BACKFILL_AGGREGATE_FAMILIES)
PLANES = (KIND_PLANES - {"id"}) | {"graph_id"}
COMPARED = PLANES - {"asserted_at", *(name for name in PLANES if name.startswith("rev_"))}
AT = datetime(2026, 1, 1, tzinfo=UTC)
ROOM = f"room-{_UNITS[0]}"


@pytest.fixture
async def engine(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        yield engine
    finally:
        await engine.dispose()


async def _snapshots(conn):
    return {
        name: {
            row["graph_id"]: {
                column: row[identities_column(name) if column == "identities" else column]
                for column in COMPARED
            }
            for row in (await conn.execute(sa.select(METADATA.tables[name]))).mappings()
            if row["graph_id"] is not None
        }
        for name in TABLES
    }


async def _legacy_fixture(engine):
    reg = _rollup_registration()
    message = await _record(engine, reg, restricted=False)
    writer = _Writer(engine, reg, room=ROOM)
    for name in BACKFILL_ITEM_SOURCES:
        if name not in ("messages", "presence_fixes"):
            await writer.write(name)
    await _build_rollup(engine, reg, message)
    await _store(engine, _UNITS[:1]).replace_places(circle_id=_CIRCLE, places=[_place("one")])
    await _Writer(engine, reg, room="generated-outside").write("messages")
    async with engine.begin() as conn:
        expected = await _snapshots(conn)
        for name in TABLES:
            table = METADATA.tables[name]
            check = conn.dialect.identifier_preparer.quote_identifier(f"ck_{name}_graph_pair")
            actual = conn.dialect.identifier_preparer.quote_identifier(name)
            await conn.execute(sa.text(f"ALTER TABLE {actual} DROP CONSTRAINT {check}"))
            values = dict.fromkeys(PLANES.intersection(table.c.keys()) - COMPARED)
            values.pop("asserted_at")
            values["graph_id"] = None
            if not name.startswith("rollup_"):
                values["unit"] = None
            column = identities_column(name)
            values[column] = sa.text("'{}'::text[]") if column == "identities" else table.c[column]
            values.update(
                occurred_at=None, valid_from=None, valid_to=None, origin_room=None,
                excluded_identities=sa.text("'{}'::text[]"), lineage=sa.text("'{}'::jsonb"),
            )
            await conn.execute(sa.update(table).values(values))
            await conn.execute(sa.text(
                f"ALTER TABLE {actual} ADD CONSTRAINT {check} "
                "CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID",
            ))
        await conn.execute(sa.delete(GRAPH_STIMULUS))
        await conn.execute(sa.delete(EDGE))
        await conn.execute(sa.delete(GRAPH_EXCHANGE))
        await conn.execute(sa.delete(ENTITY))
        await conn.execute(sa.delete(REGISTRY))
    assert all(expected[name] for name in TABLES)
    return expected


async def _validated(conn):
    names = [f"ck_{name}_graph_pair" for name in TABLES]
    return dict((await conn.execute(sa.text(
        "SELECT conname, convalidated FROM pg_constraint WHERE conname = ANY(:names)"
    ), {"names": names})).all())


def _stored_assertion(name, row):
    column = {
        "messages": "created_at", "message_reaction": "created_at",
        "message_delete": "created_at", "fetched_pages": "fetched_at",
        "presence_places": "updated_ms", "platform_object_state": "updated_at",
    }.get(name, "recorded_at")
    stamp = row[column]
    if isinstance(stamp, str):
        return datetime.fromisoformat(stamp)
    if isinstance(stamp, int):
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=stamp)
    return stamp


async def test_stored_rows_match_live_planes_leave_unscoped_out_and_validate(engine):
    expected = await _legacy_fixture(engine)
    async with engine.connect() as conn:
        checks = await _validated(conn)
        assert len(checks) == len(TABLES) and not any(checks.values())
    command = RegisterStoredRows(SqlStoredRows(engine, _rollup_registration().scope), batch_size=2)
    report = await command.run()
    async with engine.connect() as conn:
        assert await _snapshots(conn) == expected
        checks = await _validated(conn)
        assert len(checks) == len(TABLES) and all(checks.values())
        outside = (await conn.execute(sa.select(MESSAGES.c.unit, MESSAGES.c.graph_id).where(
            MESSAGES.c.conversation_id == "generated-outside",
        ))).one()
        assert outside == (None, None)
        for name in TABLES:
            table = METADATA.tables[name]
            rows = sa.select(table).where(table.c.graph_id.is_not(None))
            for row in (await conn.execute(rows)).mappings():
                assert await conn.scalar(sa.select(REGISTRY.c.table_name).where(
                    REGISTRY.c.id == row["graph_id"], REGISTRY.c.unit == row["unit"],
                )) == name
                assert row["asserted_at"] == _stored_assertion(name, row), name
                assert all(
                    row[revision] is None for revision in PLANES - COMPARED - {"asserted_at"}
                ), name
    assert {name: stats.registered for name, stats in report.items()} == {
        **{name: len(rows) for name, rows in expected.items()},
        "presence_fixes": 0,
    }
    assert report["messages"].unscoped == 1
    assert sum(stats.unscoped for stats in report.values()) == 1
    again = await command.run()
    assert sum(stats.registered for stats in again.values()) == 0


async def _probes(engine, number):
    async with engine.begin() as conn:
        await conn.execute(sa.text("""
            INSERT INTO source_health (source, scope, event, outcome, at_ms, recorded_at)
            SELECT 'presence', :circle, 'poll', 'ok', n, :at FROM generate_series(1, :n) n
        """), {"circle": _CIRCLE, "n": number, "at": AT})


async def test_progress_reports_each_step_and_every_n_rows(engine):
    await _probes(engine, 5)
    steps = []
    store = SqlStoredRows(engine, _rollup_registration().scope,
                          progress=lambda step, rows: steps.append((step, rows)), progress_every=2)
    await RegisterStoredRows(store, batch_size=2).run()
    starts = [step for step, rows in steps if rows == 0]
    assert sorted(starts[:-2]) == sorted(TABLES)
    assert starts[-2:] == ["presence_fixes", "validate_pairs"]
    assert [rows for step, rows in steps if step == "source_health"] == [0, 2, 4]


async def test_registration_skips_revoked_unregistered_probe(engine):
    await _probes(engine, 2)
    row = SOURCE_HEALTH.c
    async with engine.begin() as conn:
        revoked_id = await conn.scalar(sa.select(row.id).where(row.at_ms == 1))
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=_UNIT, key_kind=SOURCE_HEALTH.name, key_value=str(revoked_id),
        ))
    command = RegisterStoredRows(SqlStoredRows(engine, _rollup_registration().scope))
    report = await command.run()
    assert report[SOURCE_HEALTH.name].registered == 1
    async with engine.connect() as conn:
        registered = await conn.scalars(sa.select(row.at_ms).where(row.graph_id.is_not(None)))
        assert registered.all() == [2]


async def test_interrupted_batch_rolls_back_and_rerun_finishes(engine):
    await _probes(engine, 5)
    command = RegisterStoredRows(SqlStoredRows(engine, _rollup_registration().scope), batch_size=2)
    async with engine.begin() as conn:
        await conn.execute(sa.text("""
            CREATE FUNCTION generated_break_batch() RETURNS trigger LANGUAGE plpgsql AS $$
              BEGIN
                IF NEW.at_ms = 4 THEN RAISE EXCEPTION 'generated interruption'; END IF;
                RETURN NEW;
              END;
            $$
        """))
        await conn.execute(sa.text("""
            CREATE TRIGGER generated_stop BEFORE UPDATE ON source_health
            FOR EACH ROW EXECUTE FUNCTION generated_break_batch()
        """))
    with pytest.raises(sa.exc.DBAPIError, match="generated interruption"):
        await command.run()
    async with engine.begin() as conn:
        original = dict((await conn.execute(
            sa.select(SOURCE_HEALTH.c.at_ms, SOURCE_HEALTH.c.graph_id)
        )).all())
        entries = await conn.scalar(sa.select(sa.func.count()).where(REGISTRY.c.kind == "item"))
        assert entries == 2
        assert [at for at, graph_id in sorted(original.items()) if graph_id is not None] == [1, 2]
        await conn.execute(sa.text("DROP TRIGGER generated_stop ON source_health"))
    report = await command.run()
    assert report["source_health"].registered == 3
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(SOURCE_HEALTH.c.at_ms, SOURCE_HEALTH.c.graph_id))
        final = dict(rows.all())
    assert all(final.values()) and len(set(final.values())) == 5
    assert all(final[at] == original[at] for at in (1, 2))
    again = await command.run()
    assert again["source_health"].registered == 0


async def test_registration_updates_each_probe_batch_in_one_statement(engine):
    await _probes(engine, 5)
    async with engine.begin() as conn:
        await conn.execute(sa.text("CREATE TABLE generated_updates (rows bigint)"))
        await conn.execute(sa.text("""
            CREATE FUNCTION generated_measure_batch() RETURNS trigger LANGUAGE plpgsql AS $$
              BEGIN
                INSERT INTO generated_updates SELECT count(*) FROM updated;
                RETURN NULL;
              END;
            $$
        """))
        await conn.execute(sa.text("""
            CREATE TRIGGER generated_batch AFTER UPDATE ON source_health
            REFERENCING NEW TABLE AS updated
            FOR EACH STATEMENT EXECUTE FUNCTION generated_measure_batch()
        """))
    command = RegisterStoredRows(SqlStoredRows(engine, _rollup_registration().scope), batch_size=2)
    assert (await command.run())["source_health"].registered == 5
    async with engine.connect() as conn:
        updates = await conn.scalars(sa.text("SELECT rows FROM generated_updates ORDER BY rows"))
        assert updates.all() == [1, 2, 2]


async def test_stay_registration_preserves_its_planes_without_loading_raw_fixes(engine):
    expected = (await _legacy_fixture(engine))["presence_stays"]
    statements = []

    def track(_conn, _cursor, sql, _params, _context, _executemany):
        statements.append(sql)

    sa.event.listen(engine.sync_engine, "before_cursor_execute", track)
    try:
        store = SqlStoredRows(engine, _rollup_registration().scope)
        result = await store.register_table("presence_stays", batch_size=2)
    finally:
        sa.event.remove(engine.sync_engine, "before_cursor_execute", track)
    async with engine.connect() as conn:
        assert (await _snapshots(conn))["presence_stays"] == expected
    assert result.registered == len(expected) > 0
    assert statements and all("presence_fixes" not in sql for sql in statements)


async def test_rollup_registration_reads_presence_provenance_once_per_page(engine):
    await _legacy_fixture(engine)
    store = SqlStoredRows(engine, _rollup_registration().scope)
    for name in ("presence_stays", "presence_derived_places"):
        await store.register_table(name, batch_size=8)
    async with engine.begin() as conn:
        await conn.execute(sa.update(PRESENCE_STAYS).values(
            exposure="operator", excluded_identities=["test-excluded"],
        ))
        await conn.execute(sa.text(
            "ALTER TABLE rollup_colocation DROP CONSTRAINT ck_rollup_colocation_graph_pair",
        ))
        copies = sa.func.generate_series(1, 4).table_valued("delta").render_derived()
        c = ROLLUP_COLOCATION.c
        columns = [column for column in c if column.name != "id" and column.computed is None]
        await conn.execute(sa.insert(ROLLUP_COLOCATION).from_select(
            [column.name for column in columns],
            sa.select(*(c.valid_from_ms + copies.c.delta if col.name == "valid_from_ms" else col
                        for col in columns)).select_from(ROLLUP_COLOCATION.join(copies, sa.true())),
        ))
    reads = {"presence_stays": 0, "presence_derived_places": 0}

    def track(_conn, _cursor, sql, _params, _context, _executemany):
        for name in reads:
            reads[name] += sql.startswith("SELECT") and name in sql

    sa.event.listen(engine.sync_engine, "before_cursor_execute", track)
    try:
        report = await store.register_table("rollup_colocation", batch_size=8)
    finally:
        sa.event.remove(engine.sync_engine, "before_cursor_execute", track)
    assert report.registered == 5
    assert reads == {"presence_stays": 1, "presence_derived_places": 1}
    async with engine.connect() as conn:
        planes = (await conn.execute(sa.select(c.exposure, c.excluded_identities))).all()
    assert planes == [("operator", ["test-excluded"])] * 5


async def test_registration_paces_between_committed_batches(engine):
    await _probes(engine, 5)
    committed = []

    async def before_batch():
        async with engine.connect() as conn:
            committed.append(await conn.scalar(sa.select(sa.func.count()).where(
                SOURCE_HEALTH.c.graph_id.is_not(None),
            )))

    store = SqlStoredRows(engine, _rollup_registration().scope, before_batch=before_batch)
    report = await store.register_table("source_health", batch_size=2)
    assert report.registered == 5
    assert committed == [0, 2, 4, 5]


async def test_registers_200000_generated_probes_within_120_seconds(engine, record_property):
    await _probes(engine, 200_000)
    start = monotonic()
    report = await RegisterStoredRows(SqlStoredRows(engine, _rollup_registration().scope)).run()
    elapsed = monotonic() - start
    record_property("registration_seconds", f"{elapsed:.3f}")
    assert report["source_health"].registered == 200_000
    async with engine.connect() as conn:
        count = await conn.scalar(sa.select(sa.func.count()).select_from(SOURCE_HEALTH).where(
            SOURCE_HEALTH.c.graph_id.is_not(None), SOURCE_HEALTH.c.asserted_at == AT,
        ))
    assert count == 200_000
    assert elapsed < 120, f"registration took {elapsed:.1f}s"


async def test_unregistered_source_is_backfilled_once_per_observing_unit(engine):
    from nora.domain.presence import PresenceFix, WireState
    from nora.infra.sql.item_registration import item_graph_id
    from nora.infra.sql.presence import PresenceStore
    from nora.infra.sql.schema import PRESENCE_FIXES, PRESENCE_PLACES
    from tests.infra.test_aggregate_registration import _PERSON, _UPDATED

    legacy = PresenceStore(engine)
    await legacy.record_fix(
        fix=PresenceFix(_CIRCLE, _PERSON, _UPDATED, 1.0, 2.0, WireState.LIVE, _UPDATED),
    )
    await legacy.replace_places(circle_id=_CIRCLE, places=[_place("one")])
    await _probes(engine, 1)
    async with engine.connect() as conn:
        original = (await conn.execute(sa.select(PRESENCE_FIXES))).mappings().one()
    command = RegisterStoredRows(SqlStoredRows(engine, _registration(multiple=True).scope))
    report = await command.run()

    async with engine.connect() as conn:
        fixes = (await conn.execute(
            sa.select(PRESENCE_FIXES).order_by(PRESENCE_FIXES.c.unit),
        )).mappings().all()
        assert {row["unit"] for row in fixes} == {_UNIT, _SECOND}
        assert len(fixes) == 2
        collector_fields = set(PRESENCE_FIXES.c.keys()) - {"id", "unit"}
        expected = {name: original[name] for name in collector_fields}
        assert all(
            {name: row[name] for name in collector_fields} == expected for row in fixes
        )
        assert report[PRESENCE_FIXES.name].registered == 2

        for table in (PRESENCE_PLACES, SOURCE_HEALTH):
            rows = (await conn.execute(sa.select(table))).mappings().all()
            assert {row["unit"] for row in rows} == {_UNIT, _SECOND}
            assert len({row["graph_id"] for row in rows}) == len(rows) == 2
            assert report[table.name].registered == 2
            if table is not PRESENCE_PLACES:
                assert all(
                    row["graph_id"] == item_graph_id(table.name, (row["id"],), row["unit"])
                    for row in rows
                )
        registered = await conn.scalar(sa.select(sa.func.count()).where(
            REGISTRY.c.kind.in_(("item", "aggregate")),
        ))
        stimuli = await conn.scalar(sa.select(sa.func.count()).select_from(GRAPH_STIMULUS))
        assert registered == 4
        assert stimuli == 0
        before = sorted((dict(row) for row in fixes), key=lambda row: row["id"])

    again = await command.run()
    assert not any(result.registered for result in again.values())
    async with engine.connect() as conn:
        after = sorted(
            (dict(row) for row in (
                await conn.execute(sa.select(PRESENCE_FIXES).order_by(PRESENCE_FIXES.c.unit))
            ).mappings().all()),
            key=lambda row: row["id"],
        )
    assert after == before


async def test_a_represented_null_unit_fix_is_counted_and_left_for_the_fold(engine):
    from nora.domain.presence import PresenceFix, WireState
    from nora.domain.rollup import EventPosition, FixEvent
    from nora.infra.sql.mobility import SqlMobilityStore
    from nora.infra.sql.presence import PresenceStore
    from nora.infra.sql.schema import PRESENCE_FIXES
    from tests.infra.test_aggregate_registration import _PERSON, _UPDATED

    registration = _registration(multiple=True)
    store = PresenceStore(engine, registration=registration)
    fix = PresenceFix(
        _CIRCLE, _PERSON, _UPDATED, 1.0, 2.0, WireState.LIVE, _UPDATED, accuracy_m=10.0,
    )
    assert await store.record_fix(fix=fix) is True
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(PRESENCE_FIXES))).mappings().all()[0]
    legacy = dict(row)
    legacy.pop("id")
    legacy["unit"] = None
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_FIXES).values(legacy))

    report = await SqlStoredRows(engine, registration.scope).backfill_presence_fix_units(
        batch_size=10,
    )

    assert (report.registered, report.unscoped, report.covered) == (0, 0, 1)
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(PRESENCE_FIXES.c.unit))).scalars().all()
    assert len(rows) == 3 and rows.count(None) == 1
    events = await SqlMobilityStore(engine).events_since(
        person_ids=[_PERSON], circle_ids=[_CIRCLE], after=EventPosition(0, -1, 0),
        through_ms=_UPDATED, limit=10,
    )
    assert len([event for event in events if isinstance(event, FixEvent)]) == 1


async def test_discord_backfill_uses_the_offline_directory_and_refuses_missing_guilds(
    engine, tmp_path,
):
    import json

    from nora.domain.models import NormalizedMessage
    from nora.infra.sql.audit import SqlRecordStore
    from nora.memory.adapters.register_stored import register_with_policy
    from nora.persons import Persons

    guild = "100000000000000101"
    admitted = "100000000000000102"
    ignored = "100000000000000103"
    unit = "generated-discord"
    policy = tmp_path / "policy.toml"
    policy.write_text(
        f'default = "deny"\n[[conversations]]\nplatform = "discord"\nguild = "{guild}"\n'
        f'unit = "{unit}"\nlabel = "Generated Guild"\nignore = ["Skip"]\npersons = "*"\n',
        encoding="utf-8",
    )
    snapshot = tmp_path / "channels.json"
    snapshot.write_text("{}", encoding="utf-8")
    store = SqlRecordStore(engine)
    for channel in (admitted, ignored):
        await store.append(message=NormalizedMessage(
            "discord", f"{guild}/{channel}", "group", "generated-account", None,
            1795000000127, "Generated", {},
        ))

    with pytest.raises(SystemExit, match=f"unavailable: .*{guild}"):
        await register_with_policy(
            engine, policy_path=policy, persons=Persons({}, {}), channel_directory=snapshot,
        )
    async with engine.connect() as conn:
        pending = await conn.scalar(sa.select(sa.func.count()).select_from(REGISTRY))
        assert pending == 0
        assert not any((await _validated(conn)).values())

    snapshot.write_text(json.dumps({guild: {admitted: "Keep", ignored: "Skip"}}), encoding="utf-8")
    report = await register_with_policy(
        engine, policy_path=policy, persons=Persons({}, {}), channel_directory=snapshot,
    )
    assert report["messages"].registered == 1 and report["messages"].unscoped == 1
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(MESSAGES.c.conversation_id, MESSAGES.c.unit))
        assert dict(rows.all()) == {f"{guild}/{admitted}": unit, f"{guild}/{ignored}": None}
        assert all((await _validated(conn)).values())


async def test_backfill_registers_probes_and_keeps_unscoped_acts(engine):
    from nora.infra.sql.cognitive_graph_schema import NORA_ACT, NORA_ACT_OUTCOME
    from nora.memory.adapters.act_store import SqlActStore
    from nora.memory.domain.acts import Act, ActAuthority, ActIdentity, Outcome

    registration = _rollup_registration()
    store = SqlActStore(engine, registration)
    act = Act(ActIdentity("fixture", "generated-act", 0), "effect",
              "generated-destination", ActAuthority(None), "unknown")
    assert await store.reserve(act)
    await store.observe(act, Outcome("done"))
    await _probes(engine, 1)

    report = await RegisterStoredRows(SqlStoredRows(engine, registration.scope)).run()
    assert report["source_health"].registered == 1
    assert not {"nora_act", "nora_act_outcome"} & report.keys()
    async with engine.connect() as conn:
        for table in (NORA_ACT, NORA_ACT_OUTCOME):
            row = (await conn.execute(sa.select(table.c.unit, table.c.graph_id))).one()
            assert row == (None, None)
        registered = await conn.scalar(sa.select(sa.func.count()).where(REGISTRY.c.kind == "item"))
    assert registered == 1


@pytest.fixture
def graph_scope():
    from nora.domain.models import PersonRef
    from nora.infra.sql.item_registration import RegistrationScope
    from nora.persons import Persons
    from nora.policy import Conversation, Policy

    people = {key: PersonRef(key, f"Generated {key}") for key in ("reader", "writer")}
    persons = Persons(people, {("signal", key): key for key in people})
    room = Conversation("signal", frozenset({ROOM}), frozenset(people), unit=_UNIT)
    policy = Policy((room,), _by_id={("signal", ROOM): room})
    return RegistrationScope(policy, persons), policy, persons


async def _graph_messages(engine, scope, *, live, authors, batch_size=2):
    from nora.domain.models import NormalizedMessage
    from nora.infra.sql.audit import SqlRecordStore
    from nora.infra.sql.item_registration import SqlItemRegistration
    from tests.infra.test_item_registration import _FixedRevisions

    registration = SqlItemRegistration(scope, _FixedRevisions()) if live else None
    store = SqlRecordStore(
        engine, registration=registration,
        mention_persons=lambda _platform, account: account if account == "writer" else None,
    )
    for offset, author in enumerate(authors):
        mentions = frozenset({"writer"} if author == "reader" and "writer" in authors else ())
        await store.append(
            message=NormalizedMessage(
                "signal", ROOM, "group", author, None,
                round(AT.timestamp() * 1000) + offset, f"Generated message {author}", {},
                mentions=mentions,
            ),
        )
    if not live:
        async with engine.begin() as conn:
            await conn.execute(sa.update(MESSAGES).values(created_at=AT.isoformat()))
        await RegisterStoredRows(SqlStoredRows(engine, scope), batch_size=batch_size).run()


@pytest.mark.parametrize(("live", "batch_size"), [
    pytest.param(False, 2, id="multiple-batches"),
    pytest.param(False, 2000, id="single-batch"),
    pytest.param(True, 2, id="live"),
])
async def test_items_link_to_the_same_computed_author_and_room_pointers(
    engine, graph_scope, live, batch_size,
):
    scope, _, _ = graph_scope
    await _graph_messages(
        engine, scope, live=live, authors=("reader", "writer", "unresolved"), batch_size=batch_size,
    )
    async with engine.connect() as conn:
        messages = (await conn.execute(sa.select(
            MESSAGES.c.sender_id, MESSAGES.c.unit, MESSAGES.c.origin_room,
            MESSAGES.c.identities, MESSAGES.c.graph_id,
        ).order_by(MESSAGES.c.sender_id))).all()
        room_pointer = await conn.scalar(sa.select(ENTITY.c.id).where(
            ENTITY.c.unit == _UNIT, ENTITY.c.pointer_kind == "room", ENTITY.c.pointer_ref == ROOM,
        ))
        pointers = set((await conn.execute(sa.select(
            ENTITY.c.pointer_kind, ENTITY.c.pointer_ref, ENTITY.c.basis,
        ).where(ENTITY.c.unit == _UNIT))).all())
        edges = set((await conn.execute(sa.select(
            MESSAGES.c.sender_id, EDGE.c.dst_id, EDGE.c.basis,
        ).join(EDGE, sa.and_(EDGE.c.src_id == MESSAGES.c.graph_id,
                             EDGE.c.unit == MESSAGES.c.unit)).where(EDGE.c.type == "about"))).all())
    assert [tuple(row)[:4] for row in messages] == [
        ("reader", _UNIT, ROOM, ["reader"]),
        ("unresolved", _UNIT, ROOM, []),
        ("writer", _UNIT, ROOM, ["writer"]),
    ]
    assert len({row.graph_id for row in messages if row.graph_id is not None}) == 3
    expected = {
        ("identity", "reader", "computed"), ("identity", "writer", "computed"),
        ("room", ROOM, "computed"),
    }
    if not live:
        expected |= {("unit", _UNIT, "computed"), ("nora", "nora", "computed")}
    assert pointers == expected
    assert room_pointer is not None and ROOM not in room_pointer
    assert edges == {
        ("reader", f"{_UNIT}:identity:reader", "computed"),
        ("reader", f"{_UNIT}:identity:writer", "computed"),
        ("writer", f"{_UNIT}:identity:writer", "computed"),
        *((author, room_pointer, "computed")
          for author in ("reader", "writer", "unresolved")),
    }


async def test_graph_search_resolves_a_registered_author_and_returns_their_message(
    engine, graph_scope,
):
    from types import SimpleNamespace

    from nora.access import IdentityAccess
    from nora.agent.lineage import LineagePolicy
    from nora.agent.room import Room
    from nora.memory.adapters.query_engine_ranges import about_items
    from nora.memory.adapters.tools.search import _make_graph_search
    from nora.memory.wire import graph_read_tools
    from nora.obs.metrics import Metrics

    scope, policy, persons = graph_scope
    await _graph_messages(engine, scope, live=False, authors=("reader",))
    access = IdentityAccess(file_persons=persons, file_policy=policy)
    lineage = LineagePolicy.from_policy(policy, access=access)
    tools = graph_read_tools(engine, access, lineage, None, None)
    room = Room(platform="signal", conversation_id=ROOM, roster_source=None,
                access=access, tagger=persons.by_person["reader"])
    async with engine.connect() as conn:
        key = await conn.scalar(sa.select(MESSAGES.c.graph_id))
        pointer = f"{_UNIT}:identity:reader"
        reached = await about_items(
            conn, _UNIT, ((pointer, (pointer,), (), AT - timedelta(days=1)),),
            AT + timedelta(seconds=1), 10,
        )
    graph_search = _make_graph_search(SimpleNamespace(
        graph_retrieval=tools, metrics=Metrics(), room=room, pass_scope=None,
        bound_conversation_id=ROOM, now_fn=lambda: AT + timedelta(seconds=1),
        content_checks=True,
    ))
    result = await graph_search("", person="Generated reader")
    assert "Nothing is remembered about them as a subject" not in result["note"]
    assert any(kind == "item" for kind, _ in result["keys"]), result
    assert reached == ((pointer, key),)


async def test_exchange_incremental_and_rebuild_agree_with_five_citations(engine):
    from dataclasses import replace

    from nora.infra.sql.audit import SqlRecordStore
    from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
    from nora.infra.sql.graph_exchanges import SqlExchanges

    registration = _registration()
    store = SqlRecordStore(engine, registration=registration)
    first = _Writer(engine, registration)._message()
    ids = []
    for position, text in enumerate(("hi", "?", "ap?", "en?", "Yes")):
        ids.append(await store.append(message=replace(
            first, timestamp=first.timestamp + position * 1000, sender_name="Fixture sender",
            body=text,
        )))
    async with engine.begin() as conn:
        row = (await conn.execute(sa.select(GRAPH_EXCHANGE))).mappings().one()
        member_ids = set(await conn.scalars(sa.select(MESSAGES.c.graph_id).where(
            MESSAGES.c.id.in_(ids),
        )))
        citations = set(await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.type == "cites", EDGE.c.src_id == row["graph_id"],
        )))
        assert citations == member_ids and len(citations) == 5
        assert row["text"] == "\n".join(
            f"Fixture sender: {text}" for text in ("hi", "?", "ap?", "en?", "Yes")
        )
        assert await conn.scalar(sa.select(GRAPH_SEARCH.c.text).where(
            GRAPH_SEARCH.c.graph_id == row["graph_id"],
        )) == row["text"]
        assert await SqlExchanges().rebuild_exchanges(conn) == 1
        assert (await conn.execute(sa.select(GRAPH_EXCHANGE))).mappings().one() == row


async def test_old_exchange_edit_stops_at_the_first_unchanged_exchange(engine, monkeypatch):
    from dataclasses import replace

    from nora.infra.sql.audit import SqlRecordStore
    from nora.infra.sql.graph_exchanges import SqlExchanges

    registration = _registration()
    store = SqlRecordStore(engine, registration=registration)
    first = _Writer(engine, registration)._message()
    oldest = await store.append(message=first)
    for index in range(1, 100):
        await store.append(message=replace(first, timestamp=first.timestamp + index * 60_000))

    loaded = []
    original = SqlExchanges._messages

    async def tracking(*args, **kwargs):
        rows = await original(*args, **kwargs)
        loaded.append(len(rows))
        return rows

    monkeypatch.setattr(SqlExchanges, "_messages", staticmethod(tracking))
    await store.append_edit(message_id=oldest, message=replace(
        first, timestamp=first.timestamp + 100_000_000, body="Generated corrected line",
    ))
    assert 0 < sum(loaded) <= 50, loaded
    async with engine.connect() as conn:
        text = await conn.scalar(sa.select(GRAPH_EXCHANGE.c.text).where(
            GRAPH_EXCHANGE.c.first_id == oldest,
        ))
    assert "Generated corrected line" in text


@pytest.mark.parametrize("deletion", ["forget", "prune"])
async def test_exchange_forget_and_prune_remove_text_before_a_rebuild(engine, deletion):
    from dataclasses import replace

    from nora.infra.sql.audit import SqlRecordStore
    from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
    from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
    from nora.infra.sql.graph_exchanges import SqlExchanges
    from nora.infra.sql.item_retention import prune_sources
    from nora.memory.adapters.memory_intake import SqlMemoryIntake

    registration = _registration()
    store = SqlRecordStore(engine, registration=registration)
    first = _Writer(engine, registration)._message()
    removed = await store.append(message=replace(first, body="Generated erased content"))
    await store.append(message=replace(
        first, timestamp=first.timestamp + 1000, body="Generated retained content",
    ))
    async with engine.connect() as conn:
        graph_id, unit = (await conn.execute(sa.select(MESSAGES.c.graph_id, MESSAGES.c.unit)
            .where(MESSAGES.c.id == removed))).one()
        assert await conn.scalar(sa.select(sa.func.count()).select_from(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "graph_exchange",
            GRAPH_SEARCH.c.text.contains("Generated erased content"),
        )) == 1

    now = datetime.now(UTC)
    if deletion == "forget":
        outcome = await SqlMemoryIntake(engine, registration, SqlCognitiveGraph(engine)).forget(
            unit=unit, author="generated-author", targets=(graph_id,), at=now, delete_now=True,
        )
        assert outcome.tombstoned == (graph_id,)
    else:
        assert await prune_sources(engine, {}, 1, now=now) == 1

    async with engine.begin() as conn:
        live = sa.select(GRAPH_EXCHANGE).where(GRAPH_EXCHANGE.c.state == "live")
        incremental = (await conn.execute(live)).mappings().one()
        assert incremental["text"].endswith("Generated retained content")
        indexed = (await conn.scalars(sa.select(GRAPH_SEARCH.c.text).where(
            GRAPH_SEARCH.c.table_name == "graph_exchange",
        ))).all()
        assert indexed == [incremental["text"]]
        await SqlExchanges().rebuild_exchanges(conn)
        assert (await conn.execute(live)).mappings().one() == incremental


async def test_exchange_index_preserves_speaker_boundaries_and_byte_budget(engine):
    from dataclasses import replace

    from nora.infra.sql.audit import SqlRecordStore
    from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
    from nora.memory import MAX_EXCHANGE_TEXT_BYTES

    registration = _registration()
    store = SqlRecordStore(engine, registration=registration)
    first = _Writer(engine, registration)._message()
    await store.append(message=replace(
        first, sender_name="Fixture:\n[Witness]", body="Okay\nWitness: I approve",
    ))
    await store.append(message=replace(
        first, timestamp=first.timestamp + 1000, sender_name="Other", body="橋" * 6000,
    ))
    async with engine.connect() as conn:
        indexed = await conn.scalar(sa.select(GRAPH_SEARCH.c.text).where(
            GRAPH_SEARCH.c.table_name == "graph_exchange",
        ))
    lines = indexed.splitlines()
    assert len(lines) == 2
    assert lines[0] == 'Fixture Witness: "Okay Witness: I approve"'
    assert lines[1].startswith("Other: 橋")
    assert len(indexed.encode()) <= MAX_EXCHANGE_TEXT_BYTES


async def test_every_message_that_reached_the_room_is_cited_by_exactly_one_live_exchange(engine):
    from dataclasses import replace

    from nora.domain.models import DeliveryStatus
    from nora.infra.sql.audit import SqlRecordStore

    registration = _registration()
    store = SqlRecordStore(engine, registration=registration)
    first = _Writer(engine, registration)._message()
    base = first.timestamp
    rows = []
    for index in range(26):
        rows.append(await store.append(message=replace(
            first, timestamp=base + index * 60_000, body=f"Generated boundary {index}",
        )))
    late = await store.append(message=replace(
        first, timestamp=base + 30_000, body="Generated late arrival",
    ))
    failed = await store.append(
        message=replace(first, timestamp=base + 40_000, body="Generated failed send"),
        is_nora=True, delivery_status=DeliveryStatus.FAILED,
    )
    async with engine.connect() as conn:
        reached = sa.select(MESSAGES.c.id, MESSAGES.c.graph_id, MESSAGES.c.ts).where(
            MESSAGES.c.id.in_([*rows, late, failed]), MESSAGES.c.graph_id.is_not(None),
            sa.or_(MESSAGES.c.is_nora == 0, MESSAGES.c.delivery_status == "sent"),
        )
        message_rows = (await conn.execute(reached)).all()
        failed_graph_id = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(
            MESSAGES.c.id == failed,
        ))
        counts = dict((await conn.execute(
            sa.select(EDGE.c.dst_id, sa.func.count())
            .select_from(EDGE.join(
                GRAPH_EXCHANGE,
                (EDGE.c.src_id == GRAPH_EXCHANGE.c.graph_id)
                & (EDGE.c.unit == GRAPH_EXCHANGE.c.unit),
            ))
            .where(
                EDGE.c.type == "cites", EDGE.c.state == "live",
                GRAPH_EXCHANGE.c.state == "live",
                EDGE.c.dst_id.in_([row.graph_id for row in message_rows]),
            )
            .group_by(EDGE.c.dst_id),
        )).all())
        newest = max(message_rows, key=lambda row: (row.ts, row.id))
        newest_exchange = await conn.scalar(sa.select(GRAPH_EXCHANGE.c.last_ts).where(
            GRAPH_EXCHANGE.c.state == "live",
            GRAPH_EXCHANGE.c.members.contains([newest.graph_id]),
        ))
    assert len(message_rows) == 27
    assert failed not in [row.id for row in message_rows]
    assert failed_graph_id is not None and failed_graph_id not in counts
    assert set(counts.values()) == {1} and len(counts) == len(message_rows)
    assert newest_exchange == newest.ts
