"""Search the rebuilt projection through the restored subject's real tool."""

from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from evals.case import World
from evals.outcome import ERROR, PASS
from evals.plan import read_source_cut
from nora import memory as memory_area
from nora.domain.transcript_history import RecordQuery
from nora.infra.embedder import DIMENSIONS, fingerprint
from nora.infra.sql import create_sql_engine, graph_search_embed
from nora.infra.sql.audit import transcript_select
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_AGGREGATE_REVOCATION,
    GRAPH_RESTORE_REVOCATION,
    GRAPH_SEARCH,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.item_registration import item_graph_id
from nora.infra.sql.migrations_runner import alembic_config
from nora.infra.sql.schema import (
    EVENTS,
    MESSAGE_EDIT,
    MESSAGES,
    METADATA,
    PROFILE_DISPUTE,
    ROW_HISTORY,
)
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.persons import load_persons
from nora.subject.embedder_dependency import EMBEDDER_PATH, EmbedderDependency
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.evidence import EvidenceUnavailableError, evidence_at
from nora.subject.sandbox import (
    _sibling,
    eval_host_lock,
    restored_room,
    sandbox_as_of,
    sandbox_database,
)
from nora.subject.sandbox_index import GraphIndexRefusedError, IndexCache, index_sandbox
from nora.subject.sandbox_registration import RegisteredTemplates
from tests.infra.test_item_registration import _registration
from tests.integration.snapshot_rows import ROWS
from tests.integration.subject.eval_runner_support import (
    ADA,
    CUT_MS,
    IDENTITY,
    JUDGE,
    POLICY,
    ROOM,
    GeneratedModel,
    case,
    check,
    evidence_run,
    exchange_id,
    judged,
    runner,
    say,
)

pytestmark = pytest.mark.fresh_database
MODEL = "generated.gguf@123456789abc"
UNIT = "generated-unit"
MESSAGE_ID = 1
GRAPH_ID = item_graph_id("messages", (MESSAGE_ID,), UNIT)


BODY = "The generated telescope has a copper lens."
VECTOR = [1.0, *([0.0] * (DIMENSIONS - 1))]


def _request_template(templates, source_url, pg_template):
    at = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    return templates.get(
        source_url, at, blank=pg_template, policy=POLICY, identity=IDENTITY, channels=None,
    )


def _sandbox(pg_url, cut, pg_template):
    return sandbox_as_of(
        pg_url, cut, revocation_authority_url=pg_url, template=pg_template,
    )


async def _deferred_forget(url, graph_id=GRAPH_ID):
    engine = create_sql_engine(url)
    try:
        intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine))
        await intake.forget(
            unit=UNIT, author="miles_novak", targets=(graph_id,), at=datetime.now(UTC),
        )
    finally:
        await engine.dispose()


async def test_template_uses_revocations_from_configured_authority(pg_url, pg_template, tmp_path):
    await _cut_before_registration(pg_url, tmp_path)
    name = make_url(pg_url).database
    async with AsyncExitStack() as stack:
        clone = await stack.enter_async_context(sandbox_database(
            pg_url, template=name, name=f"{name}_history", disconnect_template=False,
        ))
        templates = RegisteredTemplates(stack, revocation_authority_url=pg_url)
        with evidence_run(tmp_path) as evidence:
            older = await _request_template(templates, clone, pg_template)
            await _deferred_forget(pg_url)
            current = await _request_template(templates, clone, pg_template)
            again = await _request_template(templates, clone, pg_template)
        assert older != current == again
        marks = [r for r in read_events(evidence.path)
                 if r.get("acquisition") == "registered_template"]
        assert [r["count"] for r in marks] == [0, 1, 1]
        assert GRAPH_ID not in json.dumps(marks)
        restored = create_sql_engine(_sibling(clone, current))
        try:
            async with restored.connect() as conn:
                native = (await conn.execute(sa.select(
                    MESSAGES.c.graph_id, MESSAGES.c.body,
                ).where(MESSAGES.c.id == MESSAGE_ID))).one()
                assert tuple(native) == (None, BODY)
                assert all(item.id != GRAPH_ID for item in await graph_search_embed.pick(
                    conn, limit=16, now_ms=CUT_MS,
                ))
                assert not await conn.scalar(sa.select(sa.exists().where(
                    GRAPH_SEARCH.c.text.contains(BODY),
                )))
        finally:
            await restored.dispose()


async def test_forget_during_copy_refuses_before_registration(pg_url, pg_template, tmp_path,
                                                             monkeypatch):
    from nora.subject import sandbox_restore

    await _cut_before_registration(pg_url, tmp_path)
    seed = sandbox_restore.snapshot_at.seed
    copies = []

    async def forget_after_copy(source, target, at, **kwargs):
        report = await seed(source, target, at, **kwargs)
        copies.append(target.url.database)
        await _deferred_forget(pg_url)
        return report

    monkeypatch.setattr(sandbox_restore.snapshot_at, "seed", forget_after_copy)
    async with AsyncExitStack() as stack:
        templates = RegisteredTemplates(stack, revocation_authority_url=pg_url)
        with evidence_run(tmp_path) as evidence, pytest.raises(
            EvidenceError, match="revocations changed",
        ):
            await _request_template(templates, pg_url, pg_template)
        assert not templates._templates
        assert not any(r["kind"] == "registration.restored" for r in read_events(evidence.path))
    (database,) = copies
    engine = create_sql_engine(pg_url)
    try:
        async with engine.connect() as conn:
            assert not await conn.scalar(sa.text(
                "SELECT EXISTS (SELECT FROM pg_database WHERE datname = :name)"
            ), {"name": database})
    finally:
        await engine.dispose()


async def test_restored_room_rechecks_authority_before_transcript_read(pg_url, pg_template):
    await _source_message(pg_url)
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)

    async def stale_transcript(**kwargs):
        pytest.fail("read the restored transcript after its source revocations moved")

    async with _sandbox(pg_url, cut, pg_template) as (url, _):
        await _deferred_forget(pg_url)
        deps = SimpleNamespace(clock=lambda: cut, audit=SimpleNamespace(recent=stale_transcript),
                               media_join=SimpleNamespace(enrich=None))
        subject = SimpleNamespace(room=ROOM, unit=UNIT, database_url=url, deps=deps)
        with pytest.raises(ValueError, match="revocations changed"):
            await restored_room(
                subject, revocation_authority_url=pg_url, source_url=pg_url, before_ms=CUT_MS,
            )


async def test_index_cache_rechecks_revocation_before_reusing_a_cut(pg_url, pg_template):
    await _source_message(pg_url)
    name = make_url(pg_url).database
    cache = IndexCache()
    async with AsyncExitStack() as stack:
        cut = await stack.enter_async_context(sandbox_database(
            pg_url, template=name, name=f"{name}_history", disconnect_template=False,
        ))
        target = await stack.enter_async_context(sandbox_database(
            cut, template=make_url(cut).database, disconnect_template=False,
        ))

        async def acquire(authority=pg_url):
            return await index_sandbox(
                target, source_url=cut, revocation_authority_url=authority, model_id=MODEL,
                cache=cache, key="generated-cut", require_vectors=False,
            )

        first = await acquire()
        assert first.coverage.embedded == 1 and not first.reused
        assert (await acquire()).reused
        await _deferred_forget(pg_url)
        with pytest.raises(GraphIndexRefusedError, match="revocations changed"):
            await acquire()
        assert not cache._entries
        target, _ = await stack.enter_async_context(sandbox_as_of(
            cut, datetime.fromtimestamp(CUT_MS / 1000, UTC), revocation_authority_url=pg_url,
            template=pg_template,
        ))
        after = await acquire()
        assert not after.reused
        assert (after.coverage.embedded, after.coverage.owed, after.coverage.given_up) == (0, 0, 0)
        assert (await acquire()).reused
        unreachable = make_url(pg_url).set(database=f"missing_{uuid4().hex}")
        with pytest.raises(GraphIndexRefusedError, match="revocation source is unavailable"):
            await acquire(unreachable.render_as_string(hide_password=False))
        assert not cache._entries


async def test_restored_visible_message_does_not_expose_its_revoked_edit(pg_url, pg_template):
    await _source_message(pg_url)
    engine = create_sql_engine(pg_url)
    bodies = (BODY, "synthetic private revision")
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    edit_id = "synthetic-edit"
    try:
        async with engine.begin() as conn:
            await conn.execute(REGISTRY.insert().values(
                id=edit_id, unit=UNIT, kind="item", table_name="message_edit",
            ))
            await conn.execute(MESSAGE_EDIT.insert().values(
                message_id=MESSAGE_ID, ts=CUT_MS - 1, body=bodies[1],
                unit=UNIT, graph_id=edit_id, created_at=cut.isoformat(),
            ))
            await conn.execute(ROW_HISTORY.update().where(
                sa.or_(ROW_HISTORY.c.table_name == "message_edit", sa.and_(
                    ROW_HISTORY.c.table_name == "registry",
                    ROW_HISTORY.c.row_key["id"].astext == edit_id,
                )),
            ).values(recorded_at=cut - timedelta(milliseconds=1)))
    finally:
        await engine.dispose()
    async with _sandbox(pg_url, cut, pg_template) as (url, _):
        engine = create_sql_engine(url)
        try:
            async with engine.connect() as conn:
                assert (await conn.execute(transcript_select())).one().edit_body == bodies[1]
        finally:
            await engine.dispose()
    await _deferred_forget(pg_url, edit_id)
    async with _sandbox(pg_url, cut, pg_template) as (url, _):
        engine = create_sql_engine(url)
        try:
            async with engine.connect() as conn:
                row = (await conn.execute(transcript_select())).one()
                assert row.body == bodies[0] and row.edit_body is None
        finally:
            await engine.dispose()


async def test_restored_floor_and_evidence_apply_revocations(pg_url, pg_template, tmp_path):
    await _source_message(pg_url)
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    scope = RecordQuery((ROOM,), CUT_MS - 2000, CUT_MS + 1, text="copper lens")
    async with AsyncExitStack() as stack:
        templates = RegisteredTemplates(stack, revocation_authority_url=pg_url)
        with evidence_run(tmp_path):
            first = await _request_template(templates, pg_url, pg_template)
        before_forget = create_sql_engine(_sibling(pg_url, first))
        try:
            (allowed,), more, _ = await SqlTranscriptHistory(before_forget).query(
                scope, as_of_ms=CUT_MS,
            )
            assert allowed.row.body == BODY and not more
            subject = SimpleNamespace(room=ROOM, unit=UNIT, database_url=_sibling(pg_url, first))
            allowed_evidence = await evidence_at(subject, at=cut, messages=(MESSAGE_ID,))
            assert [row.body for row in allowed_evidence.messages] == [BODY]
        finally:
            await before_forget.dispose()
        await _deferred_forget(pg_url)
        with evidence_run(tmp_path):
            template = await _request_template(templates, pg_url, pg_template)
        target = _sibling(pg_url, template)
        restored = create_sql_engine(target)
        restored.update_execution_options(item_registration=_registration())
        try:
            obligation = memory_area.DebriefObligation(
                UNIT, ":".join(ROOM), "generated-pass", "wake", None, cut,
                first_message_id=MESSAGE_ID, last_message_id=MESSAGE_ID,
            )
            assert await memory_area.wire.debrief_store(restored).room_messages(obligation) == ()
            hits, more, near = await SqlTranscriptHistory(restored).query(scope, as_of_ms=CUT_MS)
            assert (hits, more, near) == ((), False, frozenset())
            subject = SimpleNamespace(room=ROOM, unit=UNIT, database_url=target)
            with pytest.raises(EvidenceUnavailableError, match="held no messages row"):
                await evidence_at(subject, at=cut, messages=(MESSAGE_ID,))
        finally:
            await restored.dispose()


async def _pre_cutover_source(url):
    await asyncio.to_thread(command.upgrade, alembic_config(url), "0164_resource_registry")


async def test_forgotten_outing_before_graph_registration_is_unavailable(pg_url, pg_template):
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    outing = METADATA.tables["rollup_outing"]
    graph_id = "synthetic-outing"
    held = ROWS["rollup_outing"](0)
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(METADATA.tables["rollup_build"].insert().values(
                {**ROWS["rollup_build"](0), "status": "current"},
            ))
            await conn.execute(REGISTRY.insert().values(
                id=graph_id, unit=UNIT, kind="aggregate", table_name="rollup_outing",
            ))
            await conn.execute(outing.insert().values({
                **held, "unit": UNIT, "graph_id": graph_id,
                "valid_from_ms": CUT_MS - 1000, "valid_to_ms": CUT_MS,
            }))
            await conn.execute(ROW_HISTORY.update().where(ROW_HISTORY.c.table_name.in_((
                "rollup_outing", "rollup_build",
            ))).values(recorded_at=cut - timedelta(seconds=1)))
            # The pre-0165 image had its original rollup unit and no graph ID.
            await conn.execute(sa.text("""
                UPDATE row_history SET image = image - 'graph_id'
                 WHERE table_name = 'rollup_outing'
            """))
            await conn.execute(outing.update().where(outing.c.id == held["id"])
                               .values(valid_to_ms=CUT_MS + 1))
        await engine.dispose()
        async with _sandbox(pg_url, cut, pg_template) as (url, _):
            subject = SimpleNamespace(room=ROOM, unit=UNIT, database_url=url)
            assert len((await evidence_at(subject, at=cut, outings=(held["id"],))).outings) == 1
        await _deferred_forget(pg_url, graph_id)
        async with _sandbox(pg_url, cut, pg_template) as (url, _):
            subject = SimpleNamespace(room=ROOM, unit=UNIT, database_url=url)
            with pytest.raises(EvidenceUnavailableError, match="held no rollup_outing row"):
                await evidence_at(subject, at=cut, outings=(held["id"],))
            assert (await evidence_at(subject, at=cut, window_days=1)).window_outings == ()
    finally:
        await engine.dispose()


async def test_eval_evidence_resolves_only_open_event_keys_in_the_requested_scope(pg_url):
    engine = create_sql_engine(pg_url)
    subject = SimpleNamespace(room=ROOM, unit=UNIT, database_url=pg_url)
    prefix = "ca1eca5e"
    own, foreign, removed = (
        UUID(f"{prefix}-0000-0000-0000-{number:012x}") for number in (1, 2, 3)
    )
    at = datetime.now(UTC)
    try:
        async with engine.begin() as conn:
            await conn.execute(EVENTS.insert(), [
                {"id": event_id, "title": title, "unit_id": unit, "conversation_id": room,
                 "platform": ROOM[0], "created_by": ADA.person_id, "when": at,
                 "created_at": at, "status": "proposed"}
                for event_id, title, unit, room in (
                    (own, "Visible event", UNIT, ROOM[1]),
                    (foreign, "Another unit", "foreign-unit", "foreign-room"),
                    (removed, "Deleted event", UNIT, ROOM[1]),
                )
            ])
            await conn.execute(EVENTS.delete().where(EVENTS.c.id == removed))
            cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
        evidence = await evidence_at(subject, at=cut, events=(prefix,))
        assert [(row.id, row.title) for row in evidence.events] == [(str(own), "Visible event")]
    finally:
        await engine.dispose()


async def test_eval_evidence_rejects_an_outing_with_revoked_inputs(pg_url):
    engine = create_sql_engine(pg_url)
    affected, control = (ROWS["rollup_outing"](i)["id"] for i in (0, 1))
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    subject = SimpleNamespace(room=ROOM, unit=UNIT, database_url=pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(METADATA.tables["rollup_build"].insert().values(
                {**ROWS["rollup_build"](0), "status": "current"},
            ))
            await conn.execute(REGISTRY.insert(), [
                {"id": f"evidence-outing-{i}", "unit": UNIT,
                 "kind": "aggregate", "table_name": "rollup_outing"}
                for i in (0, 1)
            ])
            await conn.execute(METADATA.tables["rollup_outing"].insert(), [
                {**ROWS["rollup_outing"](i), "unit": UNIT, "persons": [person, "shared"],
                 "graph_id": f"evidence-outing-{i}",
                 "valid_from_ms": CUT_MS - 1000, "valid_to_ms": CUT_MS}
                for i, person in enumerate(("synthetic-withheld", "synthetic-visible"))
            ])
            await conn.execute(ROW_HISTORY.update().where(ROW_HISTORY.c.table_name.in_((
                "rollup_outing", "rollup_build",
            ))).values(recorded_at=cut - timedelta(seconds=1)))
        before = await evidence_at(subject, at=cut, window_days=1)
        assert [row.id for row in before.window_outings] == [affected, control]
        async with engine.begin() as conn:
            await conn.execute(sa.insert(GRAPH_AGGREGATE_REVOCATION).values(
                unit=UNIT, family="rollup_outing", native_key=str(affected), build_id=1,
                revoked_at=cut + timedelta(seconds=1), restored=True,
            ))
        with pytest.raises(EvidenceUnavailableError, match="held no rollup_outing row") as exc:
            await evidence_at(subject, at=cut, outings=(affected,))
        assert "synthetic-withheld" not in str(exc.value)
        visible = await evidence_at(subject, at=cut, outings=(control,))
        assert "synthetic-visible" in str(visible) and "synthetic-withheld" not in str(visible)
        with pytest.raises(EvidenceUnavailableError, match="outing evidence window is incomplete"):
            await evidence_at(subject, at=cut, window_days=1)
    finally:
        await engine.dispose()


async def test_legacy_withdrawal_after_cut_stays_absent(empty_pg_url, pg_template, tmp_path):
    await _pre_cutover_source(empty_pg_url)
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    digest = "a" * 64
    engine = create_sql_engine(empty_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(MESSAGES.insert().values(
                id=MESSAGE_ID, platform=ROOM[0], conversation_id=ROOM[1],
                conversation_type="group", ts=CUT_MS - 1, sender_id="+852111",
                person_id="miles_novak", sender_name="Miles", body=BODY, is_nora=0,
                media_json=json.dumps([{"sha256": digest}]),
            ))
            await conn.execute(ROW_HISTORY.update().where(
                ROW_HISTORY.c.table_name == "messages",
            ).values(recorded_at=datetime.fromtimestamp((CUT_MS - 1) / 1000, UTC)))
        await engine.dispose()
        async with AsyncExitStack() as stack:
            templates = RegisteredTemplates(stack, revocation_authority_url=empty_pg_url)
            with evidence_run(tmp_path):
                before = await _request_template(templates, empty_pg_url, pg_template)
                async with engine.begin() as conn:
                    await conn.execute(MESSAGES.update().where(
                        MESSAGES.c.id == MESSAGE_ID,
                    ).values(hidden_at=CUT_MS + 1))
                await engine.dispose()
                after = await _request_template(templates, empty_pg_url, pg_template)
            assert before != after
            url = _sibling(empty_pg_url, after)
            restored = create_sql_engine(url)
            restored.update_execution_options(item_registration=_registration())
            try:
                async with restored.connect() as conn:
                    held = await conn.execute(sa.select(MESSAGES.c.graph_id, MESSAGES.c.body))
                    row = held.one()
                    assert tuple(row) == (None, BODY)
                    assert not (await conn.execute(transcript_select())).all()
                    assert not await conn.scalar(sa.select(sa.exists().where(
                        GRAPH_SEARCH.c.text == BODY,
                    )))
                    assert await conn.scalar(sa.select(sa.func.nora_graph_revoked(
                        UNIT, None, "media_objects", digest,
                    )))
                scope = RecordQuery((ROOM,), CUT_MS - 2000, CUT_MS + 1, text="copper lens")
                assert await SqlTranscriptHistory(restored).query(scope, as_of_ms=CUT_MS) == (
                    (), False, frozenset(),
                )
                obligation = memory_area.DebriefObligation(
                    UNIT, ":".join(ROOM), "generated-pass", "wake", None, cut,
                    first_message_id=MESSAGE_ID, last_message_id=MESSAGE_ID,
                )
                with pytest.raises(LookupError, match="pass transcript bounds are unavailable"):
                    await memory_area.wire.debrief_store(restored).room_messages(obligation)
                subject = SimpleNamespace(room=ROOM, unit=UNIT, database_url=url)
                with pytest.raises(EvidenceUnavailableError, match="held no messages row"):
                    await evidence_at(subject, at=cut, messages=(MESSAGE_ID,))
                # A stale derived row may still carry the graph ID assigned after the cut.
                async with restored.begin() as conn:
                    await conn.execute(REGISTRY.insert().values(
                        unit=UNIT, id=GRAPH_ID, kind="item", table_name="messages",
                    ))
                    await conn.execute(MESSAGES.update().where(MESSAGES.c.id == MESSAGE_ID)
                                       .values(unit=UNIT, graph_id=GRAPH_ID))
                    await conn.execute(GRAPH_SEARCH.insert().values(
                        unit=UNIT, graph_id=GRAPH_ID, text=BODY,
                    ))
                    picks = await graph_search_embed.pick(conn, limit=16, now_ms=CUT_MS)
                    assert all(item.id != GRAPH_ID for item in picks)
            finally:
                await restored.dispose()
    finally:
        await engine.dispose()


async def test_zero_legacy_disputes_reuse_an_empty_overlay(empty_pg_url, pg_template, tmp_path):
    await _pre_cutover_source(empty_pg_url)
    async with AsyncExitStack() as stack:
        templates = RegisteredTemplates(stack, revocation_authority_url=empty_pg_url)
        with evidence_run(tmp_path) as evidence:
            first = await _request_template(templates, empty_pg_url, pg_template)
            assert await _request_template(templates, empty_pg_url, pg_template) == first
        assert [r["count"] for r in read_events(evidence.path)
                if r.get("acquisition") == "registered_template"] == [0, 0]
        restored = create_sql_engine(_sibling(empty_pg_url, first))
        try:
            async with restored.connect() as conn:
                assert not await conn.scalar(sa.select(sa.exists().where(
                    GRAPH_RESTORE_REVOCATION.c.unit != "",
                )))
        finally:
            await restored.dispose()


async def test_late_legacy_dispute_refuses_acquisition(empty_pg_url, pg_template, tmp_path):
    await _pre_cutover_source(empty_pg_url)
    async with AsyncExitStack() as stack:
        templates = RegisteredTemplates(stack, revocation_authority_url=empty_pg_url)
        with evidence_run(tmp_path) as evidence:
            await _request_template(templates, empty_pg_url, pg_template)
            engine = create_sql_engine(empty_pg_url)
            try:
                async with engine.begin() as conn:
                    await conn.execute(PROFILE_DISPUTE.insert().values(
                        id=str(uuid4()), profile_key="generated", disputed_by="generated",
                        kind="forget", claim="synthetic dispute", message_id=1,
                        unit=UNIT, written_at=CUT_MS + 1,
                    ))
            finally:
                await engine.dispose()
            with pytest.raises(EvidenceError, match="legacy profile dispute mark"):
                await _request_template(templates, empty_pg_url, pg_template)
        assert [r["kind"] for r in read_events(evidence.path)].count("registration.restored") == 1


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")


async def _source_message(url: str, *, later_edit: bool = False) -> None:
    prior = datetime.fromtimestamp((CUT_MS - 1_000) / 1000, UTC)
    engine = create_sql_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(REGISTRY.insert().values(
                id=GRAPH_ID, unit=UNIT, kind="item", registered_at=prior, occurred_at=prior,
            ))
            await conn.execute(MESSAGES.insert().values(
                platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group",
                ts=CUT_MS - 1_000, sender_id="+852111", person_id="miles_novak",
                body=BODY, is_nora=0, sender_name="Miles", unit=UNIT, graph_id=GRAPH_ID,
                origin_room=ROOM[1], identities=["miles_novak"], created_at=prior.isoformat(),
                occurred_at=prior, asserted_at=prior, valid_from=prior,
            ))
            await conn.execute(ROW_HISTORY.update().where(
                ROW_HISTORY.c.table_name.in_(["registry", "messages"]),
            ).values(recorded_at=prior))
        async with engine.begin() as conn:
            # A source that has only the newer text cannot supply the older vector.
            if later_edit:
                await conn.execute(MESSAGES.update().where(MESSAGES.c.graph_id == GRAPH_ID)
                                   .values(body="The generated telescope has a silver lens."))
            await SqlExchanges().rebuild_exchanges(conn)
            exchange = await exchange_id(conn, GRAPH_ID)
            assert exchange is not None
            picks = await graph_search_embed.pick(conn, limit=16, now_ms=CUT_MS)
            item, = [candidate for candidate in picks if candidate.id == exchange]
            assert await graph_search_embed.store(
                conn, item, vector=VECTOR, model=fingerprint(MODEL), now_ms=CUT_MS)
    finally:
        await engine.dispose()


async def _cut_before_registration(url, tmp_path, *, embed_pointers=False):
    prior = datetime.fromtimestamp((CUT_MS - 1_000) / 1000, UTC)
    policy, identity = tmp_path / "policy.toml", tmp_path / "identity.toml"
    policy.write_text(POLICY, encoding="utf-8")
    identity.write_text(IDENTITY, encoding="utf-8")
    engine = create_sql_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(MESSAGES.insert().values(
                id=MESSAGE_ID, platform=ROOM[0], conversation_id=ROOM[1],
                conversation_type="group", ts=CUT_MS - 1_000, created_at=prior.isoformat(),
                sender_id="+852111", person_id="miles_novak",
                body=BODY, is_nora=0, sender_name="Miles",
            ))
            await conn.execute(ROW_HISTORY.update().where(
                ROW_HISTORY.c.table_name == "messages",
            ).values(recorded_at=prior))
        counts = await memory_area.wire.register_with_policy(
            engine, policy_path=policy, persons=load_persons(identity), channel_directory=None)
        assert counts["messages"].registered == 1
        async with engine.begin() as conn:
            registered_at = await conn.scalar(sa.select(ROW_HISTORY.c.recorded_at).where(
                ROW_HISTORY.c.table_name == "registry",
            ))
            assert registered_at > datetime.fromtimestamp(CUT_MS / 1000, UTC)
            picks = await graph_search_embed.pick(conn, limit=16, now_ms=CUT_MS)
            exchange = await exchange_id(conn, GRAPH_ID)
            assert exchange in {item.id for item in picks}
            for item in picks:
                if embed_pointers or item.id == exchange:
                    assert await graph_search_embed.store(
                        conn, item, vector=VECTOR, model=fingerprint(MODEL), now_ms=CUT_MS)
    finally:
        await engine.dispose()


def _search_trial(source, template, tmp_path):
    world = World(
        {EMBEDDER_PATH: "embedder"}, {"embedder": [
            {"method": "GET", "path": "/props", "response": {
                "status": 200, "json": {"model_path": "/models/generated.gguf"},
            }},
            {"method": "POST", "path": "/embedding", "response": {
                "status": 200, "json": [{"embedding": VECTOR}],
            }},
        ]}, {"signal": "up"}, {"signal": "generated-self"},
    )
    model = GeneratedModel(first_tool=("graph_search", {"query": "telescope"}))
    run = runner(source, template, model, tmp_path, overrides={
        "memory.index.embed": True, "memory.index.embedder_model": MODEL,
    })
    run.embedder = EmbedderDependency(fingerprint(MODEL))
    row = case((say("ask"),), (
        check("ask", "tools", all=["graph_search", "message_send"]), judged("ask"),
    ), world=world)
    return run, row, model


async def test_graph_search_finds_a_restored_row(clean_pg_url, pg_template, tmp_path):
    await _cut_before_registration(clean_pg_url, tmp_path, embed_pointers=True)
    run, row, model = _search_trial(clean_pg_url, pg_template, tmp_path)
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(row)
        events = read_events(evidence.path)

    assert trial.verdict == PASS, trial
    results = [json.loads(msg["content"]) for body in model.requests if body["model"] != JUDGE
               for msg in body["messages"] if msg["role"] == "tool"]
    assert any(
        any(kind == "aggregate" for kind, _ in result.get("keys", [])) and BODY in result["rows"]
        for result in results
    ), results
    # Only prefetch embeds a query. The restored exchange answers the tool lexically.
    assert [(hit["method"], hit["path"]) for hit in row.world.http.request_log] == [
        ("GET", "/props"), ("POST", "/embedding"),
    ]
    summary, = [event["summary"] for event in events if event["kind"] == "index.restored"]
    assert summary.startswith("graph search index: 5 with a vector, 0 owed")
    judge, = [request for request in model.requests if request["model"] == JUDGE]
    assert "graph search index:" not in json.dumps(judge["messages"])


async def test_cutover_registration_restores_debrief_transcript_and_reuses_template(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    model = GeneratedModel()
    row = case((say("ask", ADA),), (
        check("ask", "outcome", **{"is": "silent:sender_not_allowed"}),
    ))
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    trial_urls = []

    await _cut_before_registration(clean_pg_url, tmp_path)
    async with AsyncExitStack() as stack:
        source_cut = await read_source_cut(clean_pg_url)
        templates = RegisteredTemplates(
            stack, source_cut=source_cut.model_dump_json(), code_sha="a" * 40,
            revocation_authority_url=clean_pg_url)
        run = runner(clean_pg_url, pg_template, model, tmp_path, registered_templates=templates)
        drive = run._drive

        async def probe(case, driver, *args):
            trial_urls.append(driver.subject.database_url)
            engine = driver.subject.deps.audit._engine
            obligation = memory_area.DebriefObligation(
                UNIT, ":".join(ROOM), "generated-pass", "wake", None, cut,
                first_message_id=MESSAGE_ID, last_message_id=MESSAGE_ID,
            )
            try:
                rows = await memory_area.wire.debrief_store(engine).room_messages(obligation)
            except LookupError as exc:
                pytest.fail(str(exc))
            assert [item.id for item in rows] == [GRAPH_ID]
            async with engine.connect() as conn:
                message = (await conn.execute(sa.select(
                    MESSAGES.c.unit, MESSAGES.c.graph_id,
                ).where(MESSAGES.c.id == MESSAGE_ID))).one()
                assert tuple(message) == (UNIT, GRAPH_ID)
                assert await conn.scalar(sa.select(REGISTRY.c.kind).where(
                    REGISTRY.c.id == GRAPH_ID, REGISTRY.c.unit == UNIT,
                )) == "item"
            return await drive(case, driver, *args)

        monkeypatch.setattr(run, "_drive", probe)
        with evidence_run(tmp_path) as evidence:
            first = await run.run(row)
            assert first.verdict == PASS, first.error
            second = await run.run(row)
            events = read_events(evidence.path)

    assert second.verdict == PASS, second.error
    assert len(set(trial_urls)) == 2
    build, = [event for event in events if event["kind"] == "registration.restored"]
    assert build["cut"] == cut.isoformat()
    assert build["registered"]["messages"] == build["items"] == build["messages_with_unit"] == 1
    assert build["registered"]["graph_exchange"] == build["aggregates"] == 1
    assert build["seconds"] >= 0
    assert not model.requests


async def test_missing_discord_directory_errors_before_ingress(
    tmp_path, monkeypatch,
):
    monkeypatch.delenv("NORA_EVAL_DISCORD_CHANNELS", raising=False)
    model = GeneratedModel()
    run = runner("postgresql+asyncpg://127.0.0.1:1/never-opened", "", model, tmp_path)
    policy = (
        POLICY + '\n[[conversations]]\nplatform = "discord"\nguild = "100000000000000101"\n'
        'unit = "generated-discord"\nlabel = "Generated Guild"\npersons = "*"\n'
    )
    run.spec = replace(run.spec, policy=policy)
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(case((say("ask"),), ()))
        events = read_events(evidence.path)

    assert trial.verdict == ERROR
    assert trial.error == (
        "EvidenceError: cutover registration: Discord channel snapshot is missing a guild"
    )
    assert {"registration.restored", "stimulus.started"}.isdisjoint(
        event["kind"] for event in events)
    assert not model.requests


async def test_startup_sweep_preserves_connected_and_current_databases(clean_pg_url, pg_template):
    async with AsyncExitStack() as stack:
        current = RegisteredTemplates(stack)
        previous = RegisteredTemplates(stack)
        active = previous.database_name(clean_pg_url, registered=True)
        owned = current.database_name(clean_pg_url)
        active_url = await stack.enter_async_context(
            sandbox_database(clean_pg_url, template=pg_template, name=active))
        await stack.enter_async_context(
            sandbox_database(clean_pg_url, template=pg_template, name=owned))
        engine = create_sql_engine(active_url)
        with eval_host_lock():
            try:
                async with engine.connect():
                    assert await current.sweep(clean_pg_url) == ()
            finally:
                await engine.dispose()
            assert await current.sweep(clean_pg_url) == (active,)


async def test_index_is_ready_before_ingress_on_each_trial(
    clean_pg_url, pg_template, tmp_path,
):
    await _source_message(clean_pg_url)
    model = GeneratedModel()
    run = runner(clean_pg_url, pg_template, model, tmp_path)
    row = case((say("ask"),), (check("ask", "tools", all=["message_send"]),))
    with evidence_run(tmp_path) as evidence:
        first = await run.run(row)
        second = await run.run(row)
        events = read_events(evidence.path)

    assert (first.verdict, second.verdict) == (PASS, PASS), (first, second)
    relevant = [event for event in events
                if event["kind"] in {"index.restored", "stimulus.started"}]
    assert [event["kind"] for event in relevant] == ["index.restored", "stimulus.started"] * 2


async def test_a_refusing_index_errors_before_the_first_stimulus(
    clean_pg_url, pg_template, tmp_path,
):
    await _source_message(clean_pg_url, later_edit=True)
    run, row, model = _search_trial(clean_pg_url, pg_template, tmp_path)
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(row)
        events = read_events(evidence.path)

    assert trial.verdict == ERROR and trial.error == "GraphIndexRefusedError", trial
    assert any(event["kind"] == "case_started" for event in events)
    assert not any(event["kind"] == "stimulus.started" for event in events)
    assert not model.requests
