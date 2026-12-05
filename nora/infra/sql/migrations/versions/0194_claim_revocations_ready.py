"""Require complete claim revocations and activate point probes in all readers."""

import sqlalchemy as sa
from alembic import op

revision = "0194_claim_revocations_ready"
down_revision = "0193_claim_revocations"
branch_labels = None
depends_on = None


def _read_guard(*, family: bool) -> None:
    chain_probe = """
            ) OR EXISTS (
                SELECT FROM graph_claim_revocation r
                 WHERE r.unit = p_unit AND r.graph_id = p_id
    """ if family else ""
    op.execute(f"""
        CREATE OR REPLACE FUNCTION nora_graph_revoked(
            p_unit text, p_id text, p_source text DEFAULT NULL, p_key text DEFAULT NULL
        ) RETURNS boolean LANGUAGE sql STABLE AS $$
            SELECT EXISTS (
                SELECT FROM graph_restore_revocation o WHERE
                    (o.unit = p_unit AND o.key_kind = 'graph' AND o.key_value = p_id) OR
                    ((o.unit = p_unit OR o.unit = '' OR p_unit IS NULL) AND o.key_kind = p_source
                        AND o.key_value = p_key)
            ) OR EXISTS (
                SELECT FROM forget_request f
                 WHERE f.unit = p_unit AND f.state = 'live' AND f.targets @> ARRAY[p_id]
            ) OR EXISTS (
                SELECT FROM claim c WHERE c.unit = p_unit AND c.id = p_id
                   AND c.state = 'hidden'
            {chain_probe}
            ) OR EXISTS (
                SELECT FROM messages m WHERE m.unit = p_unit AND m.graph_id = p_id AND (
                    m.hidden_at IS NOT NULL OR EXISTS (
                        SELECT FROM graph_restore_revocation o
                         WHERE (o.unit = p_unit OR o.unit = '') AND o.key_kind = 'messages'
                           AND o.key_value = m.id::text
                    )
                )
            )
        $$
    """)  # noqa: S608 -- the optional probe is frozen SQL defined above.


def upgrade() -> None:
    conn = op.get_bind()
    mismatch = conn.scalar(sa.text("""
        WITH seeds(unit, id) AS (
            SELECT unit, id FROM claim WHERE state = 'hidden'
            UNION
            SELECT unit, unnest(targets) FROM forget_request WHERE state = 'live'
        ), expected AS (
            SELECT s.unit, member.graph_id FROM seeds s
            CROSS JOIN LATERAL nora_graph_claim_family(s.unit, s.id) AS member(graph_id)
        )
        SELECT EXISTS (
            (SELECT * FROM expected EXCEPT SELECT * FROM graph_claim_revocation)
            UNION ALL
            (SELECT * FROM graph_claim_revocation EXCEPT SELECT * FROM expected)
        )
    """))
    if mismatch:
        raise RuntimeError(
            "claim revocation preparation is incomplete. "
            "Run python -m nora.infra.sql.graph_query_prepare --claim-revocations before startup."
        )
    op.execute("SET LOCAL lock_timeout = '750ms'")
    _read_guard(family=True)


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM graph_claim_revocation)")):
        raise RuntimeError("downgrading would remove active claim revision revocation protection")
    op.execute("SET LOCAL lock_timeout = '750ms'")
    _read_guard(family=False)
