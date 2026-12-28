"""Drop the tables of the memory from before the graph.

The way back is the backup alone. Where they or their history hold rows, a restored backup has to
have counted them; `scripts/back_up_old_tables.sh` makes it and leaves that count in the database.
The history goes afterwards, in the running Nora: nora/infra/sql/dropped_history.py."""

from __future__ import annotations

import json
import logging
import time

import sqlalchemy as sa
from alembic import op

revision = "0243_before_the_graph"
down_revision = "0242_longer_room_notes"
branch_labels = None
depends_on = None

log = logging.getLogger(__name__)

TABLES = (
    "artifacts", "cognition_carry", "cognition_self_wake", "cognition_session",
    "cognition_session_close", "cognition_wake", "cognition_wake_outcome", "comprehend_result",
    "comprehend_web_page", "consolidation_watermark", "culture", "culture_revision",
    "dream_schedule_state", "event_revision", "event_rsvps", "events", "exchange_observation",
    "extraction", "extraction_attempt", "extraction_claim", "extraction_queue", "fact",
    "fact_asserter", "fact_candidate", "fact_entity", "fact_premise", "language_observation",
    "legacy_entity", "legacy_graph_arrival", "legacy_graph_refusal", "legacy_memory_work_item",
    "legacy_relation", "legacy_relation_evidence", "lesson", "lesson_revision", "memo",
    "memo_revision", "memory_edge", "memory_index_state", "memory_node", "memory_projection_queue",
    "note", "note_candidate", "note_entity", "note_merge_decision", "note_revision",
    "notebook_entry", "notebook_entry_revision", "presence_corridor_speed", "profile",
    "profile_dispute", "profile_line", "reminders", "rendered_claim", "room_exchange",
    "room_lexeme", "room_portrait", "standing", "standing_commitment",
    "standing_commitment_revision", "standing_decision", "standing_decision_revision",
    "standing_revision", "standing_thread", "standing_thread_revision", "stimulus",
    "stimulus_claim", "stimulus_pending", "stimulus_retraction", "turn_verdict",
    "version_announcements",
)
#: A row in every database, made by the migrations: how far an index was built.
_OF_NOBODY = "memory_index_state"

#: Messages wait while the drop waits for its locks, so it waits briefly and tries again. All tries
#: together stay under the 110 seconds after which a starting Nora counts as unhealthy.
_TRIES = 20
_LOCK_TIMEOUT = "750ms"
_PAUSE_SECONDS = 0.25
_LOCK_TIMED_OUT, _DEADLOCK = "55P03", "40P01"

_HISTORY = "SELECT count(*) FROM row_history WHERE table_name = ANY(:gone)"
#: Up to the backup every row counts. Since then not a delete, whose row the backup has, nor what
#: the one trigger that still writes marks as retired; any other can hold words that no file has.
_NEW_IN_HISTORY = _HISTORY + """
    AND (id <= :upto OR op <> 'delete' AND NOT (op = 'update' AND table_name IN (
        'extraction', 'extraction_claim', 'extraction_queue')))"""

#: Runs with its owner's rights, because no process may write the history; so it names the tables.
_FORGET = f"""
    CREATE FUNCTION nora_forget_dropped_history(most integer) RETURNS bigint
    LANGUAGE sql SECURITY DEFINER SET search_path TO 'public', 'pg_temp' AS $$
        WITH gone AS (
            DELETE FROM row_history WHERE id IN (
                SELECT id FROM row_history
                 WHERE table_name = ANY('{{{",".join(TABLES)}}}'::text[])
                 ORDER BY table_name, recorded_at
                 LIMIT least(greatest(coalesce(most, 0), 0), 10000))
            RETURNING 1)
        SELECT count(*) FROM gone
    $$
"""  # noqa: S608 -- own names


def _refuse_what_no_backup_holds(conn: sa.Connection) -> None:
    """More rows than the backup counted are new ones; fewer are what was deleted since."""
    counts = " UNION ALL ".join(f"SELECT '{table}', count(*) FROM {table}"  # noqa: S608 -- own names
                                for table in TABLES if table != _OF_NOBODY)
    written = conn.scalar(sa.text("SELECT obj_description('alembic_version'::regclass)"))
    proof = json.loads(written) if written else {}
    held = proof.get("rows", {})
    found = dict(conn.execute(sa.text(counts)).tuples().all())
    found["row_history"] = conn.scalar(sa.text(_HISTORY), {"gone": list(TABLES)})
    if "history_upto" in proof and found["row_history"] > held.get("row_history", 0):
        found["row_history"] = conn.scalar(sa.text(_NEW_IN_HISTORY), {
            "gone": list(TABLES), "upto": proof["history_upto"]})
    missing = [f"{table} ({rows})" for table, rows in found.items() if rows > held.get(table, 0)]
    if missing:
        raise RuntimeError(
            f"no proven backup holds the rows of {', '.join(missing)}. Nothing was changed. "
            "Run scripts/back_up_old_tables.sh --out FILE, then start this release again; see "
            "docs/operations/backup-and-upgrade.md#upgrades")


def _drop() -> None:
    # `messages` last: until its turn comes, messages come and go.
    op.execute("LOCK TABLE message_edit, message_delete, messages IN ACCESS EXCLUSIVE MODE")
    for table in ("messages", "message_edit", "message_delete"):
        op.execute(f"DROP TRIGGER extraction_changed ON {table}")
    op.execute("DROP FUNCTION extraction_source_changed()")
    op.execute("DROP FUNCTION extraction_retire(integer)")
    # No CASCADE: something that still points at one of them stops the migration.
    op.execute(f"DROP TABLE {', '.join(TABLES)}")


def _between_the_messages(conn: sa.Connection) -> None:
    """Drop in one short moment. A try that got no lock lets go of all of them before the next."""
    before = conn.exec_driver_sql("SHOW lock_timeout").scalar_one()
    for number in range(1, _TRIES + 1):
        try:
            with conn.begin_nested():
                conn.exec_driver_sql(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
                _drop()
            break
        except sa.exc.DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) not in (_LOCK_TIMED_OUT, _DEADLOCK):
                raise
            if number == _TRIES:
                raise RuntimeError(
                    "another program holds the messages, a backup for instance. Nothing was "
                    "changed. Start this release again when it has ended") from exc
            log.warning("the drop got no lock, try %d of %d", number, _TRIES)
            time.sleep(_PAUSE_SECONDS)
    conn.exec_driver_sql("SELECT set_config('lock_timeout', %s, true)", (before,))


def upgrade() -> None:
    conn = op.get_bind()
    _refuse_what_no_backup_holds(conn)
    conn.exec_driver_sql(_FORGET)
    # The role of the main process alone, which is who takes the history.
    op.execute("REVOKE ALL ON FUNCTION nora_forget_dropped_history(integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION nora_forget_dropped_history(integer) "
               "TO nora_credential_opener")
    _between_the_messages(conn)


def downgrade() -> None:
    raise RuntimeError(
        "the tables from before the graph come back only from a backup made before they were "
        "dropped; see docs/operations/backup-and-upgrade.md#restore")
