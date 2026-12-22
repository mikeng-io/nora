"""A group's music: one list per unit, the songs Nora found for it, their sounds, the work of
fetching them, and the records of the operations that changed the list.

A report rewrites only `at`, `as_of`, `heard` and the `report_*` columns, and none of them is
indexed, so its update stays on its page.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

#: The kinds and stored reasons of `nora.music`'s operations, which this layer may not import.
OPERATION_KINDS = ("add", "go_past", "pause", "resume", "put_next", "remove", "play_on",
                   "stop_on", "report")
STORED_REASONS = ("no_such_song", "list_full")


def _sql_in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


MUSIC_LISTS = sa.Table(
    "music_lists",
    METADATA,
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

MUSIC_SONGS = sa.Table(
    "music_songs",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("locator", sa.Text, nullable=False),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("by_name", sa.Text),
    sa.Column("seconds", sa.Integer, nullable=False),
    sa.Column("found_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.Column("played_at", sa.DateTime(timezone=True)),
    sa.Column("last_added_by", sa.Text),
    sa.Column("unplayable", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("failed_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("unit", "locator", name="uq_music_songs_unit_locator"),
    sa.CheckConstraint("seconds > 0", name="ck_music_songs_seconds"),
)

IDX_MUSIC_SONGS_PLAYED = sa.Index(
    "idx_music_songs_played",
    MUSIC_SONGS.c.unit, MUSIC_SONGS.c.played_at.desc(), MUSIC_SONGS.c.id.desc(),
    postgresql_where=MUSIC_SONGS.c.played_at.isnot(None),
)

MUSIC_SOUNDS = sa.Table(
    "music_sounds",
    METADATA,
    sa.Column("song", pg.UUID(as_uuid=True),
              sa.ForeignKey("music_songs.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("blob_key", sa.Text, nullable=False),
    sa.Column("sha256", sa.Text, nullable=False),
    sa.Column("size", sa.BigInteger, nullable=False),
    sa.Column("levels", sa.LargeBinary, nullable=False),
    sa.Column("sounds_from", sa.Float, nullable=False),
    sa.Column("sounds_to", sa.Float, nullable=False),
    sa.Column("made_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_music_sounds_sha256"),
    sa.CheckConstraint("size > 0", name="ck_music_sounds_size"),
    sa.CheckConstraint("0 <= sounds_from AND sounds_from <= sounds_to",
                       name="ck_music_sounds_heard"),
)

IDX_MUSIC_SOUNDS_KEY = sa.Index("idx_music_sounds_key", MUSIC_SOUNDS.c.blob_key)

MUSIC_WORK = sa.Table(
    "music_work",
    METADATA,
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("subject", sa.Text, nullable=False),
    sa.Column("unit", sa.Text),
    sa.Column("detail", sa.Text),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("began", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.Column("not_before", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.Column("owner", sa.Text),
    sa.Column("expires", sa.DateTime(timezone=True)),
    sa.PrimaryKeyConstraint("kind", "subject", name="pk_music_work"),
    sa.CheckConstraint("kind IN ('sound', 'pick', 'drop')", name="ck_music_work_kind"),
    sa.CheckConstraint("(owner IS NULL) = (expires IS NULL)", name="ck_music_work_claim"),
)

IDX_MUSIC_WORK_DUE = sa.Index("idx_music_work_due", MUSIC_WORK.c.not_before)

MUSIC_OPERATIONS = sa.Table(
    "music_operations",
    METADATA,
    sa.Column("actor", sa.Text, nullable=False),
    sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("digest", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("reason", sa.Text),
    sa.Column("revision", sa.BigInteger, nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.PrimaryKeyConstraint("actor", "id", name="pk_music_operations"),
    sa.CheckConstraint(
        f"kind IN ({_sql_in(OPERATION_KINDS)}) AND kind <> 'report'",
        name="ck_music_operations_kind",
    ),
    sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_music_operations_digest"),
    sa.CheckConstraint(
        "(outcome = 'complete' AND reason IS NULL) OR (outcome = 'rejected' AND reason IN "
        f"({_sql_in(STORED_REASONS)}))",
        name="ck_music_operations_outcome",
    ),
)
