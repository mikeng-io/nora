"""Keep, beside the readings of `source_health`, one row for each stretch in which a source said
the same. The status read tells of ninety days, and those are a million readings of positions.

A trigger writes it in the reading's own transaction, so no writer passes by. A stretch ends with
another answer or a silence over `_GAP_MS`, the shortest silence that the status read tells of.
A reading older than the newest stretch has what lies around it folded again from the readings.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0222_source_health_stretch"
down_revision = "0221_claim_places"
branch_labels = None
depends_on = None

_GAP_MS = 300_000
#: Readings newer than what is folded of their source, looked for among the last written.
_MEANWHILE = """id > (SELECT max(id) FROM source_health) - 10000 AND at_ms > coalesce((
    SELECT max(s.until_ms) FROM source_health_stretch s
     WHERE s.source = source_health.source AND s.scope = source_health.scope), -1)"""


def _fold(readings: str) -> str:
    """At one moment the last written reading counts, so the ids are given in that order."""
    return f"""
    INSERT INTO source_health_stretch (source, scope, outcome, from_ms, until_ms)
    SELECT source, scope, outcome, min(at_ms), max(at_ms) FROM (
        SELECT *, count(*) FILTER (WHERE begins) OVER told AS part FROM (
            SELECT id, source, scope, outcome, at_ms,
                   outcome IS DISTINCT FROM lag(outcome) OVER told
                       OR at_ms - lag(at_ms) OVER told > {_GAP_MS} AS begins
              FROM source_health WHERE {readings}
            WINDOW told AS (PARTITION BY source, scope ORDER BY at_ms, id)
        ) compared WINDOW told AS (PARTITION BY source, scope ORDER BY at_ms, id)
    ) parted GROUP BY source, scope, outcome, part ORDER BY source, scope, part"""  # noqa: S608


_FUNCTIONS = f"""
CREATE FUNCTION nora_source_health_stretch() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    newest source_health_stretch;
    low bigint := NEW.at_ms - {_GAP_MS};
    high bigint := NEW.at_ms + {_GAP_MS};
    touched bigint;
BEGIN
    SELECT * INTO newest FROM source_health_stretch s
     WHERE s.source = NEW.source AND s.scope = NEW.scope
     ORDER BY s.from_ms DESC, s.id DESC LIMIT 1 FOR UPDATE;
    IF NOT FOUND OR NEW.at_ms > newest.until_ms THEN
        IF NEW.outcome = newest.outcome AND NEW.at_ms - newest.until_ms <= {_GAP_MS} THEN
            UPDATE source_health_stretch SET until_ms = NEW.at_ms WHERE id = newest.id;
        ELSE
            INSERT INTO source_health_stretch (source, scope, outcome, from_ms, until_ms)
            VALUES (NEW.source, NEW.scope, NEW.outcome, NEW.at_ms, NEW.at_ms);
        END IF;
        RETURN NULL;
    END IF;
    IF NEW.outcome = newest.outcome AND NEW.at_ms >= newest.from_ms THEN
        RETURN NULL;
    END IF;
    -- What it touches, and what touches that at the same moment.
    LOOP
        WITH around AS (
            DELETE FROM source_health_stretch s
             WHERE s.source = NEW.source AND s.scope = NEW.scope
               AND s.from_ms <= high AND s.until_ms >= low
            RETURNING s.from_ms, s.until_ms
        ) SELECT least(min(from_ms), low), greatest(max(until_ms), high), count(*)
            INTO low, high, touched FROM around;
        EXIT WHEN touched = 0;
    END LOOP;{_fold(
            "source = NEW.source AND scope = NEW.scope AND at_ms BETWEEN low AND high")};
    RETURN NULL;
END
$$;
CREATE TRIGGER nora_source_health_stretch AFTER INSERT ON source_health
    FOR EACH ROW EXECUTE FUNCTION nora_source_health_stretch();
"""  # noqa: S608 - no value from outside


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
    # A running Nora goes on writing readings, and a trigger's lock would stop her: so the long
    # fill comes before it, and under the lock only what was written meanwhile.
    op.execute(_fold("true"))
    op.execute(_FUNCTIONS)
    op.execute(_fold(_MEANWHILE))


def downgrade() -> None:
    op.execute("DROP TRIGGER nora_source_health_stretch ON source_health")
    op.execute("DROP FUNCTION nora_source_health_stretch()")
    op.drop_table("source_health_stretch")
