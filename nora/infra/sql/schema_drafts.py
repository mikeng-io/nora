"""Words Nora proposes to say in a room for somebody, until they approve them: one row for a
draft, its approval and what became of it. Only the state columns ever change."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

DRAFTS = sa.Table(
    "drafts",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("asker", sa.Text, nullable=False),
    sa.Column("said_as", sa.Text, nullable=False),
    # Where it was asked, and the room it is for, each by platform and primary conversation id.
    sa.Column("source_platform", sa.Text, nullable=False),
    sa.Column("source_conversation_id", sa.Text, nullable=False),
    # The asker's message it was asked for in; empty where none was recorded.
    sa.Column("message_id", sa.BigInteger),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("conversation_id", sa.Text, nullable=False),
    sa.Column("body", sa.Text, nullable=False),
    # What Nora had looked up for the words, asked about again when they go; empty is not known.
    sa.Column("sources", pg.JSONB(none_as_null=True)),
    sa.Column("made_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("open_until", sa.DateTime(timezone=True), nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default="waiting"),
    sa.Column("reason", sa.Text),
    sa.Column("approval_id", pg.UUID(as_uuid=True)),
    sa.Column("approved_at", sa.DateTime(timezone=True)),
    sa.Column("claimed_at", sa.DateTime(timezone=True)),
    sa.Column("settled_at", sa.DateTime(timezone=True)),
    sa.CheckConstraint("length(asker) > 0 AND length(said_as) > 0 AND length(body) > 0",
                       name="ck_drafts_said"),
    sa.CheckConstraint("open_until > made_at", name="ck_drafts_open"),
    sa.CheckConstraint(
        "(state IN ('waiting', 'approved', 'sending', 'sent', 'uncertain') AND reason IS NULL) "
        "OR (state = 'lapsed' AND reason IN ('expired', 'replaced', 'said')) "
        "OR (state = 'refused' AND reason IN ('not_allowed', 'guard', 'unreachable'))",
        name="ck_drafts_state",
    ),
    sa.CheckConstraint(
        "(approval_id IS NULL) = (approved_at IS NULL) "
        "AND (approval_id IS NULL OR state NOT IN ('waiting', 'lapsed')) "
        "AND (approval_id IS NOT NULL OR state IN ('waiting', 'lapsed', 'uncertain')) "
        "AND (claimed_at IS NOT NULL OR state NOT IN ('sending', 'sent', 'uncertain'))",
        name="ck_drafts_approval",
    ),
)

IDX_DRAFTS_ASKER = sa.Index(
    "idx_drafts_asker", DRAFTS.c.asker, DRAFTS.c.made_at.desc(), DRAFTS.c.id.desc())
UQ_DRAFTS_APPROVAL = sa.Index(
    "uq_drafts_approval", DRAFTS.c.asker, DRAFTS.c.approval_id, unique=True,
    postgresql_where=DRAFTS.c.approval_id.isnot(None))
UQ_DRAFTS_WAITING = sa.Index(
    "uq_drafts_waiting", DRAFTS.c.asker, DRAFTS.c.platform, DRAFTS.c.conversation_id, unique=True,
    postgresql_where=DRAFTS.c.state == "waiting")
IDX_DRAFTS_OWED = sa.Index(
    "idx_drafts_owed", DRAFTS.c.approved_at,
    postgresql_where=DRAFTS.c.state.in_(("approved", "sending")))
IDX_DRAFTS_WAITING = sa.Index(
    "idx_drafts_waiting", DRAFTS.c.open_until, postgresql_where=DRAFTS.c.state == "waiting")
