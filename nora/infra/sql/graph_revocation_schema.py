"""Indexed revocation projections and the acquired restore overlay."""

import sqlalchemy as sa

from nora.infra.sql.metadata import METADATA

GRAPH_RESTORE_REVOCATION = sa.Table(
    "graph_restore_revocation", METADATA,
    sa.Column("unit", sa.Text, primary_key=True),
    sa.Column("key_kind", sa.Text, primary_key=True),
    sa.Column("key_value", sa.Text, primary_key=True),
)
GRAPH_MEDIA_REVOCATION = sa.Table(
    "graph_media_revocation", METADATA,
    sa.Column("unit", sa.Text, primary_key=True),
    sa.Column("sha256", sa.Text, primary_key=True),
    sa.Column("owner_kind", sa.Text, primary_key=True),
    sa.Column("owner_id", sa.Text, primary_key=True),
    sa.Index("idx_graph_media_revocation_owner", "owner_kind", "owner_id"),
    sa.Index("idx_graph_media_revocation_digest", "sha256"),
)
GRAPH_CLAIM_REVOCATION = sa.Table(
    "graph_claim_revocation", METADATA,
    sa.Column("unit", sa.Text, primary_key=True),
    sa.Column("graph_id", sa.Text, primary_key=True),
)
GRAPH_AGGREGATE_REVOCATION = sa.Table(
    "graph_aggregate_revocation", METADATA,
    sa.Column("unit", sa.Text, primary_key=True),
    sa.Column("family", sa.Text, primary_key=True),
    sa.Column("native_key", sa.Text, primary_key=True),
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("restored", sa.Boolean, nullable=False),
    sa.Index("idx_graph_aggregate_revocation_build", "build_id"),
)
