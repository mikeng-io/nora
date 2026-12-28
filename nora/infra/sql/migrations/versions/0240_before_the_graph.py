"""Drop the tables of the memory from before the graph, and the copies of their rows in the history.

The way back is the backup alone. Where one of them holds rows, a restored backup has to have
counted them; `scripts/back_up_old_tables.sh` makes it and leaves that count in the database."""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0240_before_the_graph"
down_revision = "0237_history_kept_from_processes"
branch_labels = None
depends_on = None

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


def _refuse_what_no_backup_holds(conn: sa.Connection) -> None:
    """More rows than the backup counted are new ones; fewer are what was deleted since."""
    counts = " UNION ALL ".join(f"SELECT '{table}', count(*) FROM {table}"  # noqa: S608 -- own names
                                for table in TABLES if table != _OF_NOBODY)
    proof = conn.scalar(sa.text("SELECT obj_description('alembic_version'::regclass)"))
    held = json.loads(proof)["rows"] if proof else {}
    missing = [f"{table} ({rows})" for table, rows in conn.execute(sa.text(counts))
               if rows > held.get(table, 0)]
    if missing:
        raise RuntimeError(
            f"no proven backup holds the rows of {', '.join(missing)}. Nothing was changed. "
            "Run scripts/back_up_old_tables.sh --out FILE, then start this release again; see "
            "docs/operations/backup-and-upgrade.md#upgrades")


def _forget_their_history() -> None:
    op.get_bind().execute(
        sa.text("DELETE FROM row_history WHERE table_name = ANY(:gone)"), {"gone": list(TABLES)})


def upgrade() -> None:
    _refuse_what_no_backup_holds(op.get_bind())
    # The long part goes before the locks, so that messages wait only for the drop itself.
    _forget_their_history()
    op.execute("LOCK TABLE messages, message_edit, message_delete IN ACCESS EXCLUSIVE MODE")
    for table in ("messages", "message_edit", "message_delete"):
        op.execute(f"DROP TRIGGER extraction_changed ON {table}")
    op.execute("DROP FUNCTION extraction_source_changed()")
    op.execute("DROP FUNCTION extraction_retire(integer)")
    # What the trigger wrote while the history was read.
    _forget_their_history()
    # No CASCADE: something that still points at one of them stops the migration.
    op.execute(f"DROP TABLE {', '.join(TABLES)}")


def downgrade() -> None:
    raise RuntimeError(
        "the tables from before the graph come back only from a backup made before they were "
        "dropped; see docs/operations/backup-and-upgrade.md#restore")
