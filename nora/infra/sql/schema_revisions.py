"""System-time row history, revision records, assessment reports, and self-tension tables."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA
from nora.infra.sql.schema_helpers import recorded_at

# System time records when Nora held each version, independently of when the event occurred.
ROW_HISTORY = sa.Table(
    "row_history",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("table_name", sa.Text, nullable=False),
    sa.Column("row_key", pg.JSONB, nullable=False),
    sa.Column("op", sa.Text, nullable=False),
    sa.Column("image", pg.JSONB, nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("superseded_by", sa.BigInteger, nullable=True),
    sa.CheckConstraint(
        "op IN ('backfill', 'insert', 'update', 'delete')",
        name="row_history_op_is_known_check",
    ),
    sa.CheckConstraint(
        "(superseded_at IS NULL) = (superseded_by IS NULL)",
        name="row_history_supersession_is_whole_check",
    ),
)

#: At most ONE open version per row: the trigger closes the previous version
#: before it inserts the next, and this is what makes a second open version a
#: constraint violation rather than an as-of read that returns two heads.
IDX_ROW_HISTORY_OPEN = sa.Index(
    "uq_row_history_open",
    ROW_HISTORY.c.table_name, ROW_HISTORY.c.row_key,
    unique=True,
    postgresql_where=ROW_HISTORY.c.superseded_at.is_(None),
)

#: One row's chain, oldest first: the trigger's close and a chain read.
IDX_ROW_HISTORY_KEY = sa.Index(
    "idx_row_history_key",
    ROW_HISTORY.c.table_name, ROW_HISTORY.c.row_key, ROW_HISTORY.c.recorded_at,
)

#: The as-of read: every version of one table recorded at or before T.
IDX_ROW_HISTORY_TABLE_RECORDED = sa.Index(
    "idx_row_history_table_recorded",
    ROW_HISTORY.c.table_name, ROW_HISTORY.c.recorded_at,
)

# Share identical instruction and config text across revisions by digest.
REVISION_BLOB = sa.Table(
    "revision_blob",
    METADATA,
    sa.Column("sha256", sa.Text, primary_key=True),
    sa.Column("content", sa.Text, nullable=False),
    recorded_at(),
    sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="revision_blob_sha256_check"),
)

# Record each process load so repeated use of identical instructions is observable.
DOCTRINE_REVISION = sa.Table(
    "doctrine_revision",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("corpus", sa.Text, nullable=False),
    sa.Column("content_sha256", sa.Text, nullable=False),
    sa.Column("assembled_sha256", sa.Text, nullable=True),
    sa.Column("files", pg.JSONB, nullable=False),
    sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("hostname", sa.Text, nullable=False, server_default=""),
    recorded_at(),
    sa.CheckConstraint(
        "corpus IN ('doctrine', 'dreamer')", name="doctrine_revision_corpus_check",
    ),
)

IDX_DOCTRINE_REVISION_CORPUS_LOADED = sa.Index(
    "idx_doctrine_revision_corpus_loaded",
    DOCTRINE_REVISION.c.corpus, DOCTRINE_REVISION.c.loaded_at,
)

#: One row per config file per load (at start, and each accepted `policy.toml`/`identity.toml`
#: reload that changed it), keyed to `revision_blob` by content hash. File `circles` is the
#: managed circles' membership, one row per change (`nora.app.audience.RecordingCircles`).
CONFIG_REVISION = sa.Table(
    "config_revision",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("file", sa.Text, nullable=False),
    sa.Column("path", sa.Text, nullable=False),
    sa.Column("content_sha256", sa.Text, nullable=False),
    sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("hostname", sa.Text, nullable=False, server_default=""),
    recorded_at(),
    sa.CheckConstraint(
        "file IN ('config.toml', 'policy.toml', 'identity.toml', 'circles')",
        name="config_revision_file_check",
    ),
)

IDX_CONFIG_REVISION_FILE_LOADED = sa.Index(
    "idx_config_revision_file_loaded",
    CONFIG_REVISION.c.file, CONFIG_REVISION.c.loaded_at,
)

# Bind each process start to its code version, including packaged skills, and to the declared
# settings it ran with, by name: NULL where it did not say.
DEPLOY_REVISION = sa.Table(
    "deploy_revision",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("manifest_status", sa.Text, nullable=False),
    sa.Column("version", sa.Text, nullable=True),
    sa.Column("git_sha", sa.Text, nullable=True), sa.Column("built_at", sa.Text, nullable=True),
    sa.Column("image_id", sa.Text, nullable=True),
    sa.Column("hostname", sa.Text, nullable=False, server_default=""), recorded_at(),
    sa.Column("settings", pg.JSONB(none_as_null=True), nullable=True),
    sa.CheckConstraint(
        "manifest_status IN ('ok', 'absent', 'unreadable')",
        name="deploy_revision_manifest_status_check",
    ),
)

# Assessment reports and metrics stay separate from memory.
ASSESS_REPORT = sa.Table(
    "assess_report",
    METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("run_at_ms", sa.BigInteger, nullable=False),
    sa.Column(
        "results", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb"),
    ),
    recorded_at(),
    sa.CheckConstraint(
        "kind IN ('nightly_dq')", name="ck_assess_report_kind",
    ),
    sa.CheckConstraint(
        "jsonb_typeof(results) = 'array'", name="ck_assess_report_results_shape",
    ),
)

IDX_ASSESS_REPORT_KIND_RUN = sa.Index(
    "idx_assess_report_kind_run", ASSESS_REPORT.c.kind, ASSESS_REPORT.c.run_at_ms,
)

# A lesson the doctrine check refused because it would loosen or contradict a LAW rule,
# with the rule quoted. Operator-only: no read tool returns a row and no block renders one.
SELF_TENSION = sa.Table(
    "self_tension",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=False), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("doctrine_file", sa.Text, nullable=False),
    sa.Column("doctrine_line", sa.Integer, nullable=False),
    sa.Column("doctrine_text", sa.Text, nullable=False),
    sa.Column("would_have_said", sa.Text, nullable=False),
    sa.Column("citations", pg.ARRAY(sa.Text), nullable=False),
    sa.Column("why", sa.Text, nullable=False),
    sa.Column("written_at", sa.BigInteger, nullable=False),
    sa.Column("established_by", sa.Text, nullable=False),
    sa.Column("instruction_sha256", sa.Text),
    sa.Column("model", sa.Text),
    sa.Column("check_model", sa.Text),
    recorded_at(),
    sa.CheckConstraint("length(btrim(unit)) > 0", name="ck_self_tension_has_a_unit"),
    sa.CheckConstraint("source IN ('lesson', 'skill')", name="ck_self_tension_source"),
    sa.CheckConstraint(
        "length(btrim(doctrine_text)) > 0", name="ck_self_tension_quotes_the_law",
    ),
    sa.CheckConstraint(
        "length(btrim(would_have_said)) > 0", name="ck_self_tension_says_what_it_would",
    ),
    sa.CheckConstraint(
        "length(btrim(established_by)) > 0", name="ck_self_tension_names_its_writer",
    ),
)

IDX_SELF_TENSION_UNIT = sa.Index(
    "idx_self_tension_unit", SELF_TENSION.c.unit, SELF_TENSION.c.written_at,
)
