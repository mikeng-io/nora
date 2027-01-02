"""Drop the private note a pass could leave for the next one, and every one that is there.

With a note goes what was made of it alone: a call that sent nothing but the note, a deed that folds
nothing else worth one, the answers to that deed, and the lines, search rows, stimuli and history of
all of these. A deed that folds more stays, without the note, and is owed an answer only for what it
still holds. A claim that cited a note keeps its other sources."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0256_no_note_to_itself"
down_revision = "0255_first_linked_account"
branch_labels = None
depends_on = None

_KINDS = ("expression", "silence", "tool_call", "failure", "deed_answer", "lost_tool", "started")
_WITH_NOTE = (*_KINDS[:4], "handoff_note", *_KINDS[4:])

#: As the fold of a deed reads them (nora/memory/domain/deeds.py at this revision).
_SENT = ("ok", "success")
_NOT_DONE = ("error", "failed", "refused", "unavailable", "cancelled")

_GONE = "(t.unit, t.graph_id) IN (SELECT unit, id FROM gone)"

#: What is left of a list of ids, in its order.
_REST = """ARRAY(SELECT x.id FROM unnest({ids}) WITH ORDINALITY x(id, n)
    WHERE NOT EXISTS (SELECT FROM gone WHERE gone.unit = t.unit AND gone.id = x.id) ORDER BY n)"""
_HOLDS_ONE = "{ids} && ARRAY(SELECT gone.id FROM gone WHERE gone.unit = t.unit)"

#: What stays names none of them, and its history notes that change.
_UNLINK = tuple(
    f"UPDATE {table} t SET {ids} = {_REST.format(ids=ids)} WHERE {_HOLDS_ONE.format(ids=ids)}"  # noqa: S608 - names of this file
    for table, ids in (("graph_deed", "items"), ("graph_stimulus", "dependents")))

_DELETE = (
    f"DELETE FROM graph_stimulus_claim t WHERE {_GONE}",  # noqa: S608 - a phrase of this file
    f"DELETE FROM graph_stimulus t WHERE {_GONE}",  # noqa: S608
    f"DELETE FROM graph_search t WHERE {_GONE}",  # noqa: S608
    "DELETE FROM edge t WHERE (t.unit, t.id) IN (SELECT unit, id FROM gone)",
    f"DELETE FROM graph_deed t WHERE {_GONE}",  # noqa: S608
    # No row of it may be changed or deleted, so its trigger stands aside for this one statement.
    "ALTER TABLE nora_pass_output DISABLE TRIGGER nora_pass_output_append_only",
    f"DELETE FROM nora_pass_output t WHERE t.output_kind = 'handoff_note' OR {_GONE}",  # noqa: S608
    "ALTER TABLE nora_pass_output ENABLE TRIGGER nora_pass_output_append_only",
    "DELETE FROM registry t WHERE (t.unit, t.id) IN (SELECT unit, id FROM gone)",
)

#: A copy of an earlier hour is made of the history, so that names none of them either.
_HISTORY = (
    """DELETE FROM row_history h USING gone WHERE h.table_name IN (
            'registry', 'edge', 'graph_deed', 'graph_stimulus_claim')
        AND h.image ->> 'unit' = gone.unit
        AND coalesce(h.image ->> 'graph_id', h.image ->> 'id') = gone.id""",
    """UPDATE row_history h SET image = h.image || jsonb_build_object('items', (
            SELECT coalesce(jsonb_agg(x.id ORDER BY x.n), '[]'::jsonb)
              FROM jsonb_array_elements_text(h.image -> 'items') WITH ORDINALITY x(id, n)
             WHERE NOT EXISTS (SELECT FROM gone
                                WHERE gone.unit = h.image ->> 'unit' AND gone.id = x.id)))
        WHERE h.table_name = 'graph_deed'
          AND h.image -> 'items' ?| ARRAY(SELECT gone.id FROM gone)""",
    "UPDATE row_history SET image = image - 'handoff_note_id' WHERE table_name = 'graph_deed'",
)

_REVOKED = """
CREATE FUNCTION nora_handoff_note_revoked(p_unit text, p_started text, p_intention text)
        RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT nora_deed_revoked(p_unit, p_started, p_intention, '[]'::jsonb)
                OR EXISTS (SELECT FROM registry r
                           WHERE r.unit = p_unit AND r.state = 'tombstoned'
                             AND (r.id IN (p_started, p_intention) OR r.id IN (
                                 SELECT e.dst_id FROM edge e
                                 WHERE e.unit = p_unit AND e.src_id = p_intention
                                   AND e.type IN ('rests_on', 'cites') AND e.state = 'live')))
        $$
"""


def _call(content: Any) -> dict[str, Any]:
    """A recorded call; an unreadable one is nobody's reply, so its deed stays."""
    try:
        found = json.loads(content[0])
    except (TypeError, ValueError, IndexError, KeyError):
        return {}
    return found if isinstance(found, dict) else {}


def _asked(call: dict[str, Any], *names: str) -> bool:
    arguments = call.get("arguments")
    return isinstance(arguments, dict) and any(arguments.get(name) for name in names)


def _is_reply(call: dict[str, Any]) -> bool:
    return (call.get("tool") == "message_send" and call.get("status") in _SENT
            and not _asked(call, "room", "heads_up"))


def _without_the_note(
    deed: sa.Row[Any], outputs: Sequence[sa.Row[Any]], acts: Sequence[sa.Row[Any]],
) -> tuple[bool, bool]:
    """Whether the rest of the pass makes a deed, and whether it is owed an answer."""
    calls = [_call(row.content) for row in outputs if row.output_kind == "tool_call"]
    silences = [row for row in outputs if row.output_kind == "silence"]
    answered, called = deed.outcome == "answered", deed.occasion == "called"
    broken = deed.incomplete or any(
        row.output_kind in ("failure", "lost_tool") for row in outputs)
    makes_one = (
        broken or deed.occasion == "live" or (called and (not answered or bool(silences)))
        or any(row.output_kind == "expression" for row in outputs)
        or any(row.silence_reason for row in silences)
        or not all(map(_is_reply, calls))
        or any(act.act_kind != "delivery" or act.verdict != "done" for act in acts))
    owed = (
        broken or deed.revision > 1 or deed.outcome in ("failed", "cut_off")
        or any(act.verdict != "done" for act in acts)
        or any(call.get("status") in _NOT_DONE for call in calls)
        or (not answered and any(
            call.get("tool") == "message_send" and _asked(call, "heads_up") for call in calls)))
    return makes_one, owed


def _mark_gone(conn: sa.Connection, unit: str, graph_id: str) -> None:
    conn.execute(sa.text("INSERT INTO gone VALUES (:unit, :id) ON CONFLICT DO NOTHING"),
                 {"unit": unit, "id": graph_id})


def _judge(conn: sa.Connection) -> None:
    """Mark the calls and deeds that go with the notes, and set what the other deeds are owed."""
    passes = conn.execute(sa.text(
        "SELECT DISTINCT unit, pass FROM nora_pass_output "
        "WHERE output_kind = 'handoff_note' AND unit IS NOT NULL AND pass IS NOT NULL")).all()
    for of_pass in passes:
        key = dict(of_pass._mapping)
        outputs: list[sa.Row[Any]] = []
        for row in conn.execute(sa.text(
            "SELECT graph_id, output_kind, content, silence_reason FROM nora_pass_output "
            "WHERE unit = :unit AND pass = :pass AND output_kind <> 'handoff_note'"), key,
        ).all():
            call = _call(row.content) if row.output_kind == "tool_call" else {}
            if _is_reply(call) and not _asked(call, "text", "media", "reaction"):
                _mark_gone(conn, of_pass.unit, row.graph_id)
            else:
                outputs.append(row)
        acts = conn.execute(sa.text(
            "SELECT a.act_kind, (SELECT o.verdict FROM nora_act_outcome o "
            "  WHERE o.act_id = a.id AND o.unit = a.unit ORDER BY o.id DESC LIMIT 1) AS verdict "
            "FROM nora_act a WHERE a.unit = :unit AND a.pass = :pass"), key).all()
        for deed in conn.execute(sa.text(
            "SELECT unit, graph_id, occasion, outcome, incomplete, revision FROM graph_deed "
            "WHERE unit = :unit AND pass_id = :pass"), key,
        ).all():
            makes_one, owed = _without_the_note(deed, outputs, acts)
            if makes_one:
                conn.execute(sa.text("UPDATE graph_deed SET needs_answer = :owed "
                                     "WHERE unit = :unit AND graph_id = :id"),
                             {"owed": owed, "unit": deed.unit, "id": deed.graph_id})
            else:
                _mark_gone(conn, deed.unit, deed.graph_id)


def _take_out(conn: sa.Connection) -> None:
    conn.exec_driver_sql("CREATE TEMP TABLE gone (unit text, id text, PRIMARY KEY (unit, id))")
    conn.exec_driver_sql(
        "INSERT INTO gone SELECT unit, graph_id FROM nora_pass_output "
        "WHERE output_kind = 'handoff_note' AND unit IS NOT NULL AND graph_id IS NOT NULL")
    _judge(conn)
    conn.exec_driver_sql(
        "INSERT INTO gone SELECT t.unit, t.graph_id FROM nora_pass_output t "
        "WHERE t.output_kind = 'deed_answer' "
        "AND (t.unit, t.content ->> 'deed_id') IN (SELECT unit, id FROM gone) "
        "ON CONFLICT DO NOTHING")
    conn.exec_driver_sql(
        "INSERT INTO gone SELECT e.unit, e.id FROM edge e JOIN gone g "
        "ON g.unit = e.unit AND g.id IN (e.src_id, e.dst_id) ON CONFLICT DO NOTHING")
    for statement in _UNLINK:
        conn.exec_driver_sql(statement)
    before = conn.exec_driver_sql("SELECT current_setting('nora.row_history', true)").scalar()
    conn.exec_driver_sql("SET LOCAL nora.row_history = 'off'")
    for statement in (*_DELETE, *_HISTORY):
        conn.exec_driver_sql(statement)
    conn.exec_driver_sql("SELECT set_config('nora.row_history', %s, true)", (before or "",))
    conn.exec_driver_sql("DROP TABLE gone")


def _kinds(allowed: tuple[str, ...]) -> None:
    op.drop_constraint("ck_nora_pass_output_kind", "nora_pass_output", type_="check")
    op.create_check_constraint(
        "ck_nora_pass_output_kind", "nora_pass_output", f"output_kind IN {allowed!s}")


def upgrade() -> None:
    _take_out(op.get_bind())
    op.execute("DROP FUNCTION nora_handoff_note_revoked(text, text, text)")
    op.drop_column("graph_deed", "handoff_note_id")
    _kinds(_KINDS)


def downgrade() -> None:
    _kinds(_WITH_NOTE)
    op.add_column("graph_deed", sa.Column("handoff_note_id", sa.Text))
    op.execute(_REVOKED)
