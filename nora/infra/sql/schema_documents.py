"""Document identity, append-only revisions, lifecycle states and operation records."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.domain.documents import (
    DOCUMENT_OPERATION_KINDS,
    DOCUMENT_OPERATION_OUTCOMES,
    DOCUMENT_STATES,
    STORED_REJECTION_REASONS,
)
from nora.infra.sql.metadata import METADATA


def _recorded_at() -> sa.Column[Any]:
    return sa.Column(
        "recorded_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("clock_timestamp()"),
    )


def _sql_in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


# Keep published document revisions immutable.
DOCUMENTS = sa.Table(
    "documents",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("created_by", sa.Text, nullable=False),
    _recorded_at(),
)
IDX_DOCUMENTS_ROOM = sa.Index(
    "idx_documents_room", DOCUMENTS.c.platform, DOCUMENTS.c.conversation_id,
)
IDX_DOCUMENTS_CREATOR = sa.Index("idx_documents_creator", DOCUMENTS.c.created_by)

DOCUMENT_REVISION = sa.Table(
    "document_revision",
    METADATA,
    sa.Column("document_id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("spec", pg.JSONB, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("sha256", sa.Text, nullable=False),
    sa.Column(
        "media", pg.ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column("written_by", sa.Text, nullable=False),
    _recorded_at(),
    # What it was made from (`nora.domain.lineage`); null is not known.
    sa.Column("sources", pg.JSONB(none_as_null=True), nullable=True),
    sa.PrimaryKeyConstraint("document_id", "revision", name="pk_document_revision"),
    sa.CheckConstraint("revision >= 1", name="ck_document_revision_positive"),
    sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_document_revision_sha256"),
    # Every element of `media` is a content address, and a spec is bounded: the checker
    # caps a document at 256 KiB and the table says so too, so a raw insert cannot
    # land a path-like media entry or an oversize spec.
    sa.CheckConstraint(
        "array_to_string(media, ',') ~ '^([0-9a-f]{64}(,[0-9a-f]{64})*)?$'",
        name="ck_document_revision_media",
    ),
    sa.CheckConstraint(
        "octet_length(spec::text) <= 1048576", name="ck_document_revision_spec_size",
    ),
    sa.CheckConstraint(
        "sources IS NULL OR jsonb_typeof(sources) = 'array'", name="ck_document_revision_sources",
        postgresql_not_valid=True,
    ),
)

# Record lifecycle transitions independently of document content revisions.
DOCUMENT_STATE = sa.Table(
    "document_state",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("document_id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("set_by", sa.Text, nullable=False),
    _recorded_at(),
    sa.CheckConstraint(
        f"state IN ({_sql_in(DOCUMENT_STATES)})", name="ck_document_state_state",
    ),
    sa.CheckConstraint("length(set_by) > 0", name="ck_document_state_set_by"),
)
IDX_DOCUMENT_STATE_LATEST = sa.Index(
    "idx_document_state_latest", DOCUMENT_STATE.c.document_id, DOCUMENT_STATE.c.id,
)

# Append-only operation records keyed per actor so one person's id is never an oracle.
DOCUMENT_OPERATION = sa.Table(
    "document_operation",
    METADATA,
    sa.Column("actor", sa.Text, nullable=False),
    sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("subject", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("digest", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=True),
    sa.Column("revision", sa.Integer, nullable=True),
    sa.Column("state", sa.Text, nullable=True),
    _recorded_at(),
    sa.PrimaryKeyConstraint("actor", "id", name="pk_document_operation"),
    sa.CheckConstraint("length(actor) > 0", name="ck_document_operation_actor"),
    sa.CheckConstraint(
        f"kind IN ({_sql_in(DOCUMENT_OPERATION_KINDS)})",
        name="ck_document_operation_kind",
    ),
    sa.CheckConstraint(
        "digest ~ '^[0-9a-f]{64}$'",
        name="ck_document_operation_digest",
    ),
    sa.CheckConstraint(
        f"outcome IN ({_sql_in(DOCUMENT_OPERATION_OUTCOMES)})",
        name="ck_document_operation_outcome",
    ),
    sa.CheckConstraint(
        f"reason IS NULL OR reason IN ({_sql_in(STORED_REJECTION_REASONS)})",
        name="ck_document_operation_reason",
    ),
    sa.CheckConstraint(
        "(outcome = 'complete' AND reason IS NULL) "
        "OR (outcome = 'rejected' AND reason IS NOT NULL)",
        name="ck_document_operation_outcome_reason",
    ),
    sa.CheckConstraint(
        "revision IS NULL OR revision >= 1",
        name="ck_document_operation_revision",
    ),
    sa.CheckConstraint(
        f"state IS NULL OR state IN ({_sql_in(DOCUMENT_STATES)})",
        name="ck_document_operation_state",
    ),
)
