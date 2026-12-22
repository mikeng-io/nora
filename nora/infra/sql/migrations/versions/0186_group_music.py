"""A group's music: one list per unit, the songs Nora found for it, their sounds, the work of
fetching them and the records of the operations that changed the list."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0186_group_music"
down_revision = "0185_holdings_range"
branch_labels = None
depends_on = None

_KINDS = "'add', 'go_past', 'pause', 'resume', 'put_next', 'remove', 'play_on', 'stop_on', 'report'"


def _clock() -> sa.TextClause:
    return sa.text("clock_timestamp()")


def upgrade() -> None:
    op.create_table(
        "music_lists",
        sa.Column("unit", sa.Text, primary_key=True),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("state", pg.JSONB, nullable=False),
        sa.Column("at", sa.Float, nullable=False, server_default="0"),
        sa.Column("as_of", sa.DateTime(timezone=True)),
        sa.Column("heard", sa.DateTime(timezone=True)),
        sa.Column("report_actor", sa.Text),
        sa.Column("report_id", pg.UUID(as_uuid=True)),
        sa.Column("report_number", sa.BigInteger),
        sa.Column("report_digest", sa.Text),
        sa.Column("report_recorded_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("length(unit) > 0", name="ck_music_lists_unit"),
        sa.CheckConstraint("revision >= 0", name="ck_music_lists_revision"),
        sa.CheckConstraint(
            "(report_id IS NULL) = (report_actor IS NULL) "
            "AND (report_id IS NULL) = (report_number IS NULL) "
            "AND (report_id IS NULL) = (report_digest IS NULL) "
            "AND (report_id IS NULL) = (report_recorded_at IS NULL)",
            name="ck_music_lists_report",
        ),
    )
    op.create_table(
        "music_songs",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("locator", sa.Text, nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("by_name", sa.Text),
        sa.Column("seconds", sa.Integer, nullable=False),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=_clock()),
        sa.Column("played_at", sa.DateTime(timezone=True)),
        sa.Column("last_added_by", sa.Text),
        sa.Column("unplayable", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("failed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("unit", "locator", name="uq_music_songs_unit_locator"),
        sa.CheckConstraint("seconds > 0", name="ck_music_songs_seconds"),
    )
    op.create_index(
        "idx_music_songs_played", "music_songs",
        ["unit", sa.text("played_at DESC"), sa.text("id DESC")],
        postgresql_where=sa.text("played_at IS NOT NULL"),
    )
    op.create_table(
        "music_sounds",
        sa.Column("song", pg.UUID(as_uuid=True),
                  sa.ForeignKey("music_songs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("blob_key", sa.Text, nullable=False),
        sa.Column("sha256", sa.Text, nullable=False),
        sa.Column("size", sa.BigInteger, nullable=False),
        sa.Column("levels", sa.LargeBinary, nullable=False),
        sa.Column("sounds_from", sa.Float, nullable=False),
        sa.Column("sounds_to", sa.Float, nullable=False),
        sa.Column("made_at", sa.DateTime(timezone=True), nullable=False, server_default=_clock()),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_music_sounds_sha256"),
        sa.CheckConstraint("size > 0", name="ck_music_sounds_size"),
        sa.CheckConstraint("0 <= sounds_from AND sounds_from <= sounds_to",
                           name="ck_music_sounds_heard"),
    )
    op.create_index("idx_music_sounds_key", "music_sounds", ["blob_key"])
    op.create_table(
        "music_work",
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("subject", sa.Text, nullable=False),
        sa.Column("unit", sa.Text),
        sa.Column("detail", sa.Text),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("began", sa.DateTime(timezone=True), nullable=False, server_default=_clock()),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=False,
                  server_default=_clock()),
        sa.Column("owner", sa.Text),
        sa.Column("expires", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("kind", "subject", name="pk_music_work"),
        sa.CheckConstraint("kind IN ('sound', 'pick', 'drop')", name="ck_music_work_kind"),
        sa.CheckConstraint("(owner IS NULL) = (expires IS NULL)", name="ck_music_work_claim"),
    )
    op.create_index("idx_music_work_due", "music_work", ["not_before"])
    op.create_table(
        "music_operations",
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("digest", sa.Text, nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("reason", sa.Text),
        sa.Column("revision", sa.BigInteger, nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=_clock()),
        sa.PrimaryKeyConstraint("actor", "id", name="pk_music_operations"),
        sa.CheckConstraint(f"kind IN ({_KINDS}) AND kind <> 'report'",
                           name="ck_music_operations_kind"),
        sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_music_operations_digest"),
        sa.CheckConstraint(
            "(outcome = 'complete' AND reason IS NULL) OR (outcome = 'rejected' AND reason IN "
            "('no_such_song', 'list_full'))",
            name="ck_music_operations_outcome",
        ),
    )


def downgrade() -> None:
    op.drop_table("music_operations")
    op.drop_table("music_work")
    op.drop_table("music_sounds")
    op.drop_table("music_songs")
    op.drop_table("music_lists")
