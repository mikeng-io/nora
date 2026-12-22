"""Recognition's tables: a person's choice to be off or on (people's), and the face references
learned in a unit with the pictures a person kept out of learning (media's).

None keeps a history: a restore must never bring back a deleted face or an earlier choice."""

from __future__ import annotations

import sqlalchemy as sa
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

#: The length of one face's numbers, as the default matcher makes them.
FACE_VECTOR_DIMENSIONS = 128

# A consent other than recognition, such as the social opt-out, may join as another value.
PERSON_CONSENT = sa.Table(
    "person_consent",
    METADATA,
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("consent", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("set_by", sa.Text, nullable=False),
    sa.Column(
        "set_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.PrimaryKeyConstraint("person_id", "consent", name="pk_person_consent"),
    sa.CheckConstraint(
        "length(person_id) > 0 AND length(set_by) > 0", name="ck_person_consent_ids",
    ),
    sa.CheckConstraint("consent IN ('recognition')", name="ck_person_consent_consent"),
    sa.CheckConstraint("state IN ('off', 'on')", name="ck_person_consent_state"),
)

FACE_REFERENCE = sa.Table(
    "face_reference",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("vector", VECTOR(FACE_VECTOR_DIMENSIONS), nullable=False),
    sa.Column("matcher", sa.Text, nullable=False),
    sa.Column("picture_sha256", sa.Text, nullable=False),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("source_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("quality", pg.JSONB, nullable=False),
    sa.Column("confirmed", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.CheckConstraint(
        "length(unit) > 0 AND length(person_id) > 0 AND length(matcher) > 0 "
        "AND length(source) > 0",
        name="ck_face_reference_ids",
    ),
    sa.CheckConstraint(
        "picture_sha256 ~ '^[0-9a-f]{64}$'", name="ck_face_reference_picture",
    ),
    sa.CheckConstraint(
        "jsonb_typeof(quality) = 'object'", name="ck_face_reference_quality",
    ),
    sa.Index("idx_face_reference_unit_person", "unit", "person_id"),
    sa.Index("idx_face_reference_person", "person_id"),
)

FACE_REFUSAL = sa.Table(
    "face_refusal",
    METADATA,
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("picture_sha256", sa.Text, nullable=False),
    sa.Column(
        "recorded_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.PrimaryKeyConstraint("person_id", "picture_sha256", name="pk_face_refusal"),
    sa.CheckConstraint("length(person_id) > 0", name="ck_face_refusal_person"),
    sa.CheckConstraint(
        "picture_sha256 ~ '^[0-9a-f]{64}$'", name="ck_face_refusal_picture",
    ),
)
