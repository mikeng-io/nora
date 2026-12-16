"""A room's model-facing media reads apply current unit and digest revocations."""

import asyncio
from contextlib import AsyncExitStack
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command

from nora.agent.room import Room
from nora.agent.tools import build_tool_specs
from nora.domain.media import MediaBlob, MediaObject
from nora.domain.media_join import MediaJoin
from nora.domain.models import NormalizedMessage
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import FORGET_REQUEST
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_revocations import (
    RestoreRevocations,
    RevocationMark,
    install_revocations_in,
)
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.migrations_runner import (
    alembic_config,
    current_revision,
    head_revision,
    prepare_graph_query_schema,
    run_migrations,
)
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.adapters.debrief_store import SqlDebriefStore
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.domain.debrief import DebriefObligation
from nora.obs.metrics import Metrics
from nora.policy import Conversation, Policy
from nora.subject import sandbox_as_of
from nora.subject.evidence import EvidenceUnavailableError, evidence_at
from nora.testing import FakeBlobStore
from tests.fakes import SinkSender
from tests.fixtures.receipt import received_when_sent
from tests.infra.test_item_registration import _FixedRevisions
from tests.test_media_fetch import RED_PNG, CountingVision
from tests.unit import test_transcript_before as transcript
from tests.unit.test_transcript_before import persons as persons

_REVOKED = MediaBlob("aabbcc" * 10 + "0001", "image/png", size=5)
_VISIBLE = MediaBlob("123456" * 10 + "0002", "image/png", size=5)
_MISSING = MediaBlob("deadbe" * 10 + "0003", "image/png", size=5)
_ROOMS = {"g1": "friends", "source-room": "friends", "g2": "other"}


def _registration(persons):
    rooms = tuple(Conversation(
        "signal", frozenset({room}), frozenset({"miles"}), unit=unit, primary_id=room,
    ) for room, unit in _ROOMS.items())
    return SqlItemRegistration(RegistrationScope(
        Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms}), persons,
    ), _FixedRevisions())


async def _append(store, offset, text, attachments, *, room="g1"):
    body = " ".join([text, *(f"[image {blob.handle}]" for blob in attachments)])
    row = await store.append(person_id="miles", message=NormalizedMessage(
        "signal", room, "group", "+852111", "Miles", transcript._at(24, 18, offset),
        body, {}, media_blobs=attachments,
    ))
    async with store._engine.begin() as conn:  # the tools read as of their fixed clock
        await received_when_sent(conn)
    return row


def _tools(persons, audit, index, blobs, vision, room_id):
    metrics = Metrics()
    join = MediaJoin(store=index, screen=lambda _: None, metrics=metrics)
    room = Room(platform="signal", conversation_id=room_id, roster_source=None, persons=persons)
    return {spec.name: spec.call for spec in build_tool_specs(
        store=audit, conversation_id=room_id, conversation_type="group", persons=persons,
        deliverer=SinkSender(), metrics=metrics, room=room, transit_source=None,
        media_join=join, media_store=index, blob_store=blobs, supplied_unit=_ROOMS[room_id],
        clock=lambda: transcript.NOW, vision_source=vision, describe_models={"image": "test"},
    )}


@pytest.mark.parametrize("mode", ["live", "restored"])
@pytest.mark.parametrize("write", ["forget", "hide"])
async def test_transcript_erases_only_revoked_custody_markers(
    clean_pg_url, pg_template, persons, mode, write,
):
    registration = _registration(persons)
    async with AsyncExitStack() as stack:
        engine = create_sql_engine(clean_pg_url)
        stack.push_async_callback(engine.dispose)
        audit = SqlRecordStore(engine, registration=registration)
        media = SqlMediaObjectStore(engine)
        blobs = FakeBlobStore()
        vision = CountingVision()
        for blob in (_REVOKED, _VISIBLE):
            assert await media.save(obj=MediaObject(
                sha256=blob.sha256, media_type=blob.media_type, size=blob.size,
                source="inbound", description="Generated media reading", created_at_ms=100,
            ))
            blobs.blobs[blob.sha256] = RED_PNG
        source = await _append(audit, 0, "Original attachment", (_REVOKED,), room="source-room")
        first_message = await _append(audit, 1, "Some parent text", (_REVOKED, _VISIBLE))
        await _append(audit, 2, "Keep this caption", (_REVOKED,))
        last_message = await _append(audit, 3, "Missing ordinary media", (_MISSING,))
        await _append(audit, 4, "Control unit", (_REVOKED,), room="g2")
        primary = _tools(persons, audit, media, blobs, vision, "g1")
        before = await primary["transcript_read"](kind="all")
        assert _REVOKED.handle in str(before) and _VISIBLE.handle in str(before)
        assert (await primary["media_fetch"](code=_REVOKED.handle))["status"] == "ok"
        async with engine.connect() as conn:
            cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
            target_graph = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(
                MESSAGES.c.id == source,
            ))
        if write == "hide":
            await audit.hide_message(message_id=source, now_ms=transcript._at(24, 18, 5))
        else:
            await SqlMemoryIntake(engine, registration, SqlCognitiveGraph(engine)).forget(
                unit="friends", author="miles", targets=(target_graph,), at=cut,
            )
        if mode == "restored":
            url, _ = await stack.enter_async_context(
                sandbox_as_of(
                    clean_pg_url, cut, template=pg_template, revocation_authority_url=clean_pg_url,
                ),
            )
            target = create_sql_engine(url)
            stack.push_async_callback(target.dispose)
            audit, media = SqlRecordStore(target), SqlMediaObjectStore(target)
        else:
            target = engine

        primary = _tools(persons, audit, media, blobs, vision, "g1")
        refused = await primary["media_fetch"](code=_REVOKED.handle)
        assert refused["status"] == "nothing_found" and _REVOKED.handle not in str(refused)
        hidden_source = _tools(persons, audit, media, blobs, vision, "source-room")
        refused = await hidden_source["media_fetch"](code=_REVOKED.handle)
        assert refused["status"] == "nothing_found" and _REVOKED.handle not in str(refused)
        fresh = await primary["media_fetch"](code=_REVOKED.handle, question="What is in it?")
        assert fresh["status"] == "nothing_found" and vision.calls == 0
        after = await primary["transcript_read"](kind="all")
        first, second, third = [message["body"] for message in after["messages"]]
        assert first.startswith("Some parent text") and _VISIBLE.handle in first
        assert second == "Keep this caption"
        assert third == f"Missing ordinary media [image {_MISSING.handle}]"
        assert _REVOKED.handle not in str(after)
        assert (await primary["media_fetch"](code=_VISIBLE.handle))["status"] == "ok"

        evidence_subject = SimpleNamespace(
            unit="friends", room=("signal", "g1"),
            database_url=target.url.render_as_string(hide_password=False),
        )
        held = await evidence_at(evidence_subject, at=cut, messages=(first_message,),
                                 media=(_VISIBLE.sha256,))
        assert held.messages[0].body == f"Some parent text [image {_VISIBLE.handle}]"
        assert held.messages[0].media == ((_VISIBLE.sha256, _VISIBLE.media_type),)
        with pytest.raises(EvidenceUnavailableError) as denied:
            await evidence_at(evidence_subject, at=cut, media=(_REVOKED.sha256,))
        assert _REVOKED.sha256 not in str(denied.value)

        debrief = SqlDebriefStore(target, SqlActStore(target, registration))
        floor = DebriefObligation(
            "friends", "signal:g1", "synthetic-debrief", "called", None, cut,
            first_message, last_message,
        )
        statements = []

        def count_statement(*args):
            statements.append(args[2])

        sa.event.listen(target.sync_engine, "before_cursor_execute", count_statement)
        try:
            messages = await debrief.room_messages(floor)
        finally:
            sa.event.remove(target.sync_engine, "before_cursor_execute", count_statement)
        assert len(statements) == 1
        assert [message.content for message in messages] == [
            f"Some parent text [image {_VISIBLE.handle}]", "Keep this caption",
            f"Missing ordinary media [image {_MISSING.handle}]",
        ]

        control = _tools(persons, audit, media, blobs, vision, "g2")
        intact = await control["transcript_read"](kind="all")
        assert _REVOKED.handle in str(intact)
        assert (await control["media_fetch"](code=_REVOKED.handle))["status"] == "ok"
        fresh = await control["media_fetch"](code=_REVOKED.handle, question="What is in it?")
        assert fresh["status"] == "ok" and vision.calls == 1

        if mode == "live" and write == "hide":
            # Lifting one source cannot clear a digest that a second source still revokes.
            await SqlMemoryIntake(engine, registration, SqlCognitiveGraph(engine)).forget(
                unit="friends", author="miles", targets=(target_graph,), at=cut,
            )
            async with engine.begin() as conn:
                await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == source).values(
                    hidden_at=None,
                ))
            assert (await primary["media_fetch"](code=_REVOKED.handle))["status"] == "nothing_found"
            async with engine.begin() as conn:
                await conn.execute(sa.delete(FORGET_REQUEST).where(
                    FORGET_REQUEST.c.unit == "friends",
                ))
            assert (await primary["media_fetch"](code=_REVOKED.handle))["status"] == "ok"


async def test_media_activation_requires_the_old_hide_to_be_prepared(
    empty_pg_url, persons, monkeypatch,
):
    command.upgrade(alembic_config(empty_pg_url), "0206_search_room_key_ready")
    engine = create_sql_engine(empty_pg_url)
    try:
        audit = SqlRecordStore(engine, registration=_registration(persons))
        # Seed with the writer set available at revision 0206.
        monkeypatch.setattr(audit, "_exchanges", None)
        source = await _append(audit, 0, "Original", (_REVOKED,), room="source-room")
        assert await audit.hide_message(message_id=source, now_ms=transcript._at(24, 18, 5))
        command.upgrade(alembic_config(empty_pg_url), "0209_media_revocation_keys")
        with pytest.raises(RuntimeError, match="media revocation preparation is incomplete"):
            run_migrations(empty_pg_url)
        await asyncio.to_thread(prepare_graph_query_schema, empty_pg_url, reader_indexes=True)
        assert current_revision(empty_pg_url) == "0209_media_revocation_keys"
        run_migrations(empty_pg_url)
        assert current_revision(empty_pg_url) == head_revision()
        scoped = SqlMediaObjectStore(engine).for_audience
        assert (await scoped("friends").lookup(sha256s=(_REVOKED.sha256,))).revoked == {
            _REVOKED.sha256,
        }
        assert not (await scoped("other").lookup(sha256s=(_REVOKED.sha256,))).revoked
    finally:
        await engine.dispose()


async def test_legacy_overlay_denies_media_to_scoped_readers(clean_pg_url, persons):
    engine = create_sql_engine(clean_pg_url)
    try:
        audit = SqlRecordStore(engine, registration=_registration(persons))
        media = SqlMediaObjectStore(engine)
        scoped = media.for_audience("friends")
        digests = (_REVOKED.sha256, _VISIBLE.sha256)
        for blob in (_REVOKED, _VISIBLE):
            assert await media.save(obj=MediaObject(
                sha256=blob.sha256, media_type=blob.media_type, size=blob.size,
                source="generated", description="Overlay fixture", created_at_ms=100,
            ))
        message = await _append(audit, 1, "Keep this caption", (_REVOKED, _VISIBLE))
        tools = _tools(persons, audit, media, FakeBlobStore(), CountingVision(), "g1")
        assert set((await scoped.lookup(sha256s=digests)).objects) == set(digests)
        assert _REVOKED.handle in str(await tools["transcript_read"](kind="all"))
        async with engine.begin() as conn:
            cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
            overlay = RestoreRevocations(
                RevocationMark("legacy-fixture", 1, cut), (("", "media_objects", _REVOKED.sha256),),
            )
            await install_revocations_in(conn, overlay)

        lookup = await scoped.lookup(sha256s=digests)
        search = await scoped.lookup_search(query="Overlay fixture")
        prefix = await scoped.lookup_prefix(handle=_REVOKED.handle)
        transcript_result = await tools["transcript_read"](kind="all")
        assert lookup.available and search.available and prefix.available
        assert {
            "lookup": set(lookup.objects),
            "revoked": lookup.revoked,
            "prefix": set(prefix.objects),
            "search": set(search.objects),
            "transcript": [row["body"] for row in transcript_result["messages"]],
        } == {
            "lookup": {_VISIBLE.sha256},
            "revoked": {_REVOKED.sha256},
            "prefix": set(),
            "search": {_VISIBLE.sha256},
            "transcript": [f"Keep this caption [image {_VISIBLE.handle}: Overlay fixture]"],
        }

        subject = SimpleNamespace(unit="friends", room=("signal", "g1"), database_url=clean_pg_url)
        held = await evidence_at(subject, at=cut, messages=(message,), media=(_VISIBLE.sha256,))
        assert held.messages[0].media == ((_VISIBLE.sha256, _VISIBLE.media_type),)
        with pytest.raises(EvidenceUnavailableError):
            await evidence_at(subject, at=cut, media=(_REVOKED.sha256,))
    finally:
        await engine.dispose()
