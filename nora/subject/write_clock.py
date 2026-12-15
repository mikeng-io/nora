"""Bind PostgreSQL-owned observation timestamps on a disposable E6 trial."""

import re

import sqlalchemy as sa
from sqlalchemy.engine import make_url

from nora.subject.eval_evidence import EvidenceError
from nora.subject.sandbox_restore import harness_engine

_CLOCK = sa.text("""
CREATE OR REPLACE FUNCTION nora_eval_clock.clock_timestamp() RETURNS timestamptz
LANGUAGE sql VOLATILE AS $$
    SELECT coalesce(nullif(current_setting('nora.subject_clock', true), '')::timestamptz,
                    pg_catalog.clock_timestamp())
$$
""")

_DEFAULTS = sa.text(r"""
DO $$
DECLARE target record;
BEGIN
    FOR target IN
        SELECT table_name, column_name, column_default
          FROM information_schema.columns
         WHERE table_schema = 'public'
           AND column_name NOT IN ('due_at', 'expires_at', 'deadline_at', 'leased_until')
           AND column_default ~ (
               '(clock_timestamp|now|statement_timestamp|transaction_timestamp)\(\)'
           )
           -- A clone of a checkpoint was bound when its own trial ran.
           AND column_default !~ 'nora_eval_clock\.'
    LOOP
        EXECUTE format('ALTER TABLE public.%I ALTER COLUMN %I SET DEFAULT %s',
            target.table_name, target.column_name,
            regexp_replace(target.column_default,
                '(pg_catalog\.)?(clock_timestamp|now|statement_timestamp|transaction_timestamp)\(\)',
                'nora_eval_clock.clock_timestamp()', 'g'));
    END LOOP;
END $$
""")


async def prepare_trial_write_clock(url: str) -> None:
    """Bind the trial's native defaults and history recorder to its SQL session clock."""
    if not re.fullmatch(r"nora_e6_trial_(?:[0-9a-f]{12}_){2}[0-9a-f]{12}",
                        make_url(url).database or ""):
        raise EvidenceError("write clock requires a disposable eval trial")
    engine = harness_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE SCHEMA IF NOT EXISTS nora_eval_clock"))
            await conn.execute(_CLOCK)
            await conn.execute(_DEFAULTS)
            await conn.execute(sa.text(
                "ALTER FUNCTION public.nora_row_history() "
                "SET search_path TO nora_eval_clock, pg_catalog, public"
            ))
    finally:
        await engine.dispose()
