"""Keep, beside the readings of `source_health`, one row for each stretch in which a source said
the same: the status read tells of ninety days, and those are a million readings. A trigger writes
it with the reading; only a copy of readings, which turns capture off, folds them at its end. A
stretch ends with another answer or a silence over `_GAP_MS`, the shortest that is told."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0224_source_health_stretch"
down_revision = "0223_claim_repeats"
branch_labels = None
depends_on = None

_GAP_MS = 300_000
#: How many readings from before the fill are told again: more than can have been on their way.
_ON_THEIR_WAY = 1000


def _fold(readings: str) -> str:
    """At one moment the last written reading counts, so the ids are given in that order."""
    return f"""
    INSERT INTO source_health_stretch (source, scope, outcome, from_ms, until_ms)
    SELECT source, scope, outcome, min(at_ms), max(at_ms) FROM (
        SELECT *, count(*) FILTER (WHERE begins) OVER told AS part FROM (
            SELECT id, source, scope, outcome, at_ms,
                   outcome IS DISTINCT FROM lag(outcome) OVER told
                       OR at_ms - lag(at_ms) OVER told > {_GAP_MS} AS begins
              FROM source_health h WHERE {readings}
            WINDOW told AS (PARTITION BY source, scope ORDER BY at_ms, id)
        ) compared WINDOW told AS (PARTITION BY source, scope ORDER BY at_ms, id)
    ) parted GROUP BY source, scope, outcome, part ORDER BY source, scope, part;"""  # noqa: S608


_FUNCTIONS = f"""
CREATE FUNCTION nora_source_health_fold() RETURNS void LANGUAGE sql AS $$
    DELETE FROM source_health_stretch;{_fold("true")}
$$;

-- Tell the stretches of one reading that is written. The same reading told again changes nothing.
CREATE FUNCTION nora_source_health_told(
    p_source text, p_scope text, p_outcome text, p_at bigint
) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    newest source_health_stretch;
    low bigint := p_at - {_GAP_MS};
    high bigint := p_at + {_GAP_MS};
    touched bigint;
BEGIN
    -- One writer of a source at a time, or two would each make the newest stretch longer.
    PERFORM pg_advisory_xact_lock(hashtext(p_source), hashtext(p_scope));
    SELECT * INTO newest FROM source_health_stretch s
     WHERE s.source = p_source AND s.scope = p_scope
     ORDER BY s.from_ms DESC, s.id DESC LIMIT 1;
    IF NOT FOUND OR p_at > newest.until_ms THEN
        IF p_outcome = newest.outcome AND p_at - newest.until_ms <= {_GAP_MS} THEN
            UPDATE source_health_stretch SET until_ms = p_at WHERE id = newest.id;
        ELSE
            INSERT INTO source_health_stretch (source, scope, outcome, from_ms, until_ms)
            VALUES (p_source, p_scope, p_outcome, p_at, p_at);
        END IF;
        RETURN;
    END IF;
    -- A late one inside a single stretch that says the same is told already.
    IF (SELECT count(*) = 1 AND min(near.outcome) = p_outcome FROM (
            SELECT s.outcome, s.until_ms FROM source_health_stretch s
             WHERE s.source = p_source AND s.scope = p_scope AND s.from_ms <= p_at
             ORDER BY s.from_ms DESC, s.id DESC LIMIT 3) near
         WHERE near.until_ms >= p_at) THEN
        RETURN;
    END IF;
    -- What it touches, and what touches that at the same moment.
    LOOP
        WITH around AS (
            DELETE FROM source_health_stretch s
             WHERE s.source = p_source AND s.scope = p_scope
               AND s.from_ms <= high AND s.until_ms >= low
            RETURNING s.from_ms, s.until_ms
        ) SELECT least(min(from_ms), low), greatest(max(until_ms), high), count(*)
            INTO low, high, touched FROM around;
        EXIT WHEN touched = 0;
    END LOOP;{_fold(
        "h.source = p_source AND h.scope = p_scope AND h.at_ms BETWEEN low AND high")}
END
$$;

CREATE FUNCTION nora_source_health_stretch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM nora_source_health_told(NEW.source, NEW.scope, NEW.outcome, NEW.at_ms);
    RETURN NULL;
END
$$;
"""  # noqa: S608 - no value from outside

_TRIGGER = """
CREATE TRIGGER nora_source_health_stretch AFTER INSERT ON source_health FOR EACH ROW
    WHEN (current_setting('nora.row_history', true) IS DISTINCT FROM 'off')
    EXECUTE FUNCTION nora_source_health_stretch()
"""


def upgrade() -> None:
    op.create_table(
        "source_health_stretch",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("scope", sa.Text, nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("from_ms", sa.BigInteger, nullable=False),
        sa.Column("until_ms", sa.BigInteger, nullable=False),
    )
    op.create_index(
        "idx_source_health_stretch", "source_health_stretch",
        ["source", "scope", "from_ms", "id"])
    op.execute(_FUNCTIONS)
    # A running Nora goes on writing readings, and the trigger's lock stops her: so the long fold
    # comes before it, and under the lock only what was written meanwhile.
    last = op.get_bind().scalar(sa.text("SELECT coalesce(max(id), 0) FROM source_health"))
    op.execute("SELECT nora_source_health_fold()")
    op.execute(_TRIGGER)
    op.execute(sa.text("""
        SELECT nora_source_health_told(r.source, r.scope, r.outcome, r.at_ms) FROM (
            SELECT * FROM source_health WHERE id > :last ORDER BY id) r
    """).bindparams(last=last - _ON_THEIR_WAY))


def downgrade() -> None:
    op.execute("DROP TRIGGER nora_source_health_stretch ON source_health")
    op.execute("DROP FUNCTION nora_source_health_stretch()")
    op.execute("DROP FUNCTION nora_source_health_told(text, text, text, bigint)")
    op.execute("DROP FUNCTION nora_source_health_fold()")
    op.drop_table("source_health_stretch")
