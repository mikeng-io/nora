"""0256_no_note_to_itself: afterwards a database reads as if no pass had ever left a note."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command

from nora.infra.sql.migrations_runner import alembic_config
from nora.memory import ActAuthority, ActEnvelope, Outcome
from nora.memory.domain.acts import Act, ActIdentity
from tests.infra.test_pass_leftovers import CONTEXT, tool_use, wiring
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

_BEFORE, _REVISION = "0255_first_linked_account", "0256_no_note_to_itself"
NOTE = "invented words to herself 7731"
_TABLES = ("nora_pass_output", "graph_deed", "edge", "registry", "graph_search", "graph_stimulus",
           "graph_stimulus_claim")


def _authority(pass_id: str, occasion: str = "called") -> ActAuthority:
    context = replace(CONTEXT, pass_id=pass_id, occasion=occasion, look=occasion == "proactive")
    return ActAuthority(UNIT, room=context.room, pass_context=context)


async def _passes(scenario: Any) -> None:
    """What passes left beside a note: some of it makes a deed, some does not."""
    _, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)

    async def work(pass_id: str, status: str, occasion: str = "called") -> ActAuthority:
        authority = _authority(pass_id, occasion)
        await envelope.record_tool(authority, 0, tool_use("web_search"), status, {}, native=True)
        return authority

    async def reply(authority: ActAuthority, pass_id: str) -> None:
        act = Act(ActIdentity("platform.reply", pass_id, 0), "delivery", f"signal:{ROOM}",
                  authority, "unknown", fulfils=True)
        assert await store.reserve(act)
        await store.observe(act, Outcome("done"))
        await envelope.record_tool(authority, 1, tool_use("message_send", text="Hi"), "ok", {})

    for pass_id in ("found", "never noted"):
        authority = await work(pass_id, "ok")
        await reply(authority, pass_id)
        await store.settle_pass(authority)
    await store.settle_pass(await work("failed", "error"))

    authority = _authority("job")
    job = Act(ActIdentity("subagent.launch", "job", 0), "delegation", "job:1", authority, "unknown")
    assert await store.reserve(job)
    await store.observe(job, Outcome("uncertain", {"status": "started"}))
    await reply(authority, "job")
    await store.settle_pass(authority)

    authority = await work("look", "ok", "proactive")
    await envelope.record_silence(authority)
    await store.settle_pass(authority)

    authority = _authority("only replied")
    await reply(authority, "only replied")
    await store.settle_pass(authority)
    authority = _authority("only looked", "proactive")
    await envelope.record_silence(authority)
    await store.settle_pass(authority)


_ITEM = sa.text("""
    INSERT INTO nora_pass_output SELECT (jsonb_populate_record(o, CAST(:new AS jsonb))).*
      FROM nora_pass_output o WHERE o.pass = :pass ORDER BY o.id LIMIT 1""")
_DEED = sa.text("""
    INSERT INTO graph_deed SELECT (jsonb_populate_record(d, CAST(:new AS jsonb))).*
      FROM graph_deed d WHERE d.pass_id = 'found'""")
_REGISTER = sa.text("INSERT INTO registry (id, unit, kind, table_name) "
                    "VALUES (:id, :unit, :kind, :table)")


def _register(conn: sa.Connection, row_id: str, kind: str, table: str) -> None:
    conn.execute(_REGISTER, {"id": row_id, "unit": UNIT, "kind": kind, "table": table})


def _item(conn: sa.Connection, pass_id: str, kind: str, content: Any) -> str:
    row_id = f"{kind}:{pass_id}"
    _register(conn, row_id, "item", "nora_pass_output")
    conn.execute(_ITEM, {"pass": pass_id, "new": json.dumps(
        {"id": row_id, "graph_id": row_id, "output_kind": kind, "content": content})})
    return row_id


def _cite(conn: sa.Connection, deed: str, item: str) -> None:
    _register(conn, f"edge:{deed}:{item}", "edge", "edge")
    conn.execute(sa.text(
        "INSERT INTO edge (id, unit, kind, basis, state, exposure, writer, type, src_id, dst_id) "
        "VALUES (:id, :unit, 'edge', 'computed', 'live', 'internal', 'SqlActStore', 'cites', "
        ":deed, :item)"),
        {"id": f"edge:{deed}:{item}", "unit": UNIT, "deed": deed, "item": item})


def _leave_notes(conn: sa.Connection) -> None:
    """The notes as the release before wrote them: a note alone made a deed and had it answered."""
    for pass_id in ("found", "failed", "job", "look", "only replied", "only looked"):
        added = [_item(conn, pass_id, "handoff_note", {"text": NOTE, "ordinal": 0})]
        if "look" in pass_id:  # the call that left the note and sent nothing
            added.append(_item(conn, pass_id, "tool_call", [json.dumps({
                "tool": "message_send", "native": True, "arguments": {}, "status": "ok"})]))
        deed = conn.scalar(sa.text("SELECT graph_id FROM graph_deed WHERE pass_id = :pass"),
                           {"pass": pass_id})
        if deed is None:
            deed = f"deed:{pass_id}"
            _register(conn, deed, "aggregate", "graph_deed")
            conn.execute(_DEED, {"new": json.dumps({
                "graph_id": deed, "pass_id": pass_id, "pass": pass_id, "items": [],
                "occasion": "proactive" if "look" in pass_id else "called",
                "outcome": "silent" if "look" in pass_id else "answered"})})
            conn.execute(sa.text(
                "INSERT INTO graph_stimulus (unit, kind, graph_id, occurrence, eligible_at, source)"
                " VALUES (:unit, 'leftovers', :deed, :pass, now(), 'engagement')"),
                {"unit": UNIT, "deed": deed, "pass": pass_id})
            conn.execute(sa.text(
                "INSERT INTO graph_stimulus_claim (unit, kind, graph_id, occurrence, claimant, "
                "pass_id, state, claimed) VALUES (:unit, 'leftovers', :deed, :pass, 'reflection', "
                "'wake', 'claimed', now())"), {"unit": UNIT, "deed": deed, "pass": pass_id})
            _item(conn, pass_id, "deed_answer", {
                "deed_id": deed, "revision": 1, "covers": [1], "dismissal_reason": NOTE})
        conn.execute(sa.text(
            "UPDATE graph_deed SET items = CAST(:added AS text[]) || items, needs_answer = true, "
            "handoff_note_id = :note WHERE graph_id = :deed"),
            {"added": added, "note": added[0], "deed": deed})
        for item in added:
            _cite(conn, deed, item)


def _held(conn: sa.Connection) -> dict[str, list[str]]:
    return {table: list(conn.scalars(sa.text(
        f"SELECT (to_jsonb(t) - 'handoff_note_id')::text FROM {table} t ORDER BY 1")))  # noqa: S608 - names of this file
        for table in _TABLES}


async def test_the_notes_go_and_every_deed_is_as_if_there_had_been_none(scenario, clean_pg_url):
    await _passes(scenario)
    await scenario.item("said", body="Generated words")
    url = clean_pg_url
    engine = sa.create_engine(sa.make_url(url).set(drivername="postgresql+psycopg"))
    try:
        with engine.connect() as conn:
            before = _held(conn)
            assert set(conn.scalars(sa.text(
                "SELECT pass_id || ' ' || needs_answer FROM graph_deed"))) == {
                    "found false", "never noted false", "failed true", "job true", "look false"}
        command.downgrade(alembic_config(url), _BEFORE)
        with engine.begin() as conn:
            _leave_notes(conn)
            _cite(conn, "said", "handoff_note:found")
        command.upgrade(alembic_config(url), _REVISION)

        with engine.connect() as conn:
            assert _held(conn) == before
            images = list(conn.scalars(sa.text("SELECT image::text FROM row_history")))
            assert images and not [image for image in images if "handoff_note" in image]
            assert not [image for image in images if "deed:only" in image or NOTE in image]
            assert conn.scalar(sa.text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'graph_deed' AND column_name = 'handoff_note_id'")) == 0
            assert conn.scalar(sa.text("SELECT to_regproc('nora_handoff_note_revoked')")) is None
        for forbidden in ("handoff_note", "anything"):
            with (pytest.raises(sa.exc.IntegrityError, match="ck_nora_pass_output_kind"),
                  engine.begin() as conn):
                _item(conn, "found", forbidden, {"text": NOTE})
        with (pytest.raises(sa.exc.IntegrityError, match="append-only"), engine.begin() as conn):
            conn.execute(sa.text("DELETE FROM nora_pass_output"))
    finally:
        engine.dispose()
