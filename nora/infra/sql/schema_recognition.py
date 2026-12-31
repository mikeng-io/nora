"""Recognition's tables: a person's choice to be off or on (people's), and the face references
learned in a unit, the pictures a person kept out, the record of what they said and which posts
were compared (media's).

None keeps a history: a restore must never bring back a deleted face or an earlier choice."""

from __future__ import annotations

import sqlalchemy as sa
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

#: The length of one face's numbers, as the default matcher makes them.
FACE_VECTOR_DIMENSIONS = 128

# `recognition`: being recognised in pictures. `social`: one's own social accounts being read; every
# identity has a row from its registration on, and an id without one is unknown, never a yes.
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
    sa.CheckConstraint(
        "consent IN ('recognition', 'social')", name="ck_person_consent_consent"),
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
    sa.Column("learned", sa.Boolean, nullable=False, server_default=sa.true()),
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

# Append-only. `subject` has no foreign key: an id nothing has is recorded as rejected too.
FACE_OPERATION = sa.Table(
    "face_operation",
    METADATA,
    sa.Column("actor", sa.Text, nullable=False),
    sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("subject", sa.Text, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=True),
    sa.Column("turned_off", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column(
        "recorded_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.PrimaryKeyConstraint("actor", "id", name="pk_face_operation"),
    sa.CheckConstraint(
        "length(actor) > 0 AND length(subject) > 0", name="ck_face_operation_ids",
    ),
    sa.CheckConstraint(
        "kind IN ('name_own_face', 'refuse_name', 'remove_reference')",
        name="ck_face_operation_kind",
    ),
    sa.CheckConstraint(
        "outcome IN ('complete', 'rejected')", name="ck_face_operation_outcome",
    ),
    sa.CheckConstraint(
        "reason IS NULL OR reason IN ('no_such_mark', 'no_such_medium', 'no_such_reference', "
        "'recognition_off', 'already_named', 'taken_back')",
        name="ck_face_operation_reason",
    ),
    sa.CheckConstraint(
        "(outcome = 'rejected') = (reason IS NOT NULL)", name="ck_face_operation_outcome_reason",
    ),
    sa.CheckConstraint(
        "NOT turned_off OR (outcome = 'complete' AND kind = 'remove_reference')",
        name="ck_face_operation_turned_off",
    ),
)

#: `known` stands for what a post's faces were last compared with in the unit: null when it shows
#: no face, and empty when the comparison was not finished.
FACE_WEIGHED = sa.Table(
    "face_weighed",
    METADATA,
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("graph_id", sa.Text, nullable=False),
    sa.Column("known", sa.Text, nullable=True),
    sa.Column(
        "weighed_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.PrimaryKeyConstraint("unit", "graph_id", name="pk_face_weighed"),
)
