"""Backfill wake claim subjects from their admitted person links."""

from alembic import op

revision = "0223_wake_claim_identities"
down_revision = "0222_intention_content"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        WITH subjects AS (
            SELECT c.unit, c.id,
                   array_agg(DISTINCT p.pointer_ref ORDER BY p.pointer_ref) AS people
              FROM claim c
              JOIN edge e ON (e.unit, e.src_id) = (c.unit, c.id)
              JOIN entity p ON (p.unit, p.id) = (e.unit, e.dst_id)
             WHERE c.occasion IN ('wake', 'wake_history')
               AND c.state NOT IN ('hidden', 'tombstoned')
               AND e.type = 'about' AND e.state = 'live'
               AND p.pointer_kind = 'identity' AND p.state = 'admitted'
               AND NOT nora_graph_revoked(e.unit, e.id)
               AND NOT nora_graph_revoked(p.unit, p.id)
             GROUP BY c.unit, c.id
        )
        UPDATE claim c
           SET identities = ARRAY(
               SELECT DISTINCT person
                 FROM unnest(c.identities || s.people) AS person
                WHERE person IS NOT NULL ORDER BY person
           )
          FROM subjects s
         WHERE (c.unit, c.id) = (s.unit, s.id) AND NOT s.people <@ c.identities
    """)


def downgrade() -> None:
    # Derived identities remain valid on the older schema.
    pass
