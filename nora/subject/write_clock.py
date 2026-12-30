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

#: A writer that asks PostgreSQL itself for the time would stamp a story's row with today's.
_NO_LATER = sa.text(r"""
CREATE OR REPLACE FUNCTION nora_eval_clock.no_later() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    clock timestamptz := nora_eval_clock.clock_timestamp();
    stamp text;
    written timestamptz;
BEGIN
    FOREACH stamp IN ARRAY TG_ARGV LOOP
        EXECUTE format('SELECT ($1).%I', stamp) INTO written USING NEW;
        IF written > clock THEN
            NEW := jsonb_populate_record(NEW, jsonb_build_object(stamp, clock));
        END IF;
    END LOOP;
    RETURN NEW;
END $$
""")
_NO_LATER_ANYWHERE = sa.text(r"""
DO $$
DECLARE target record;
BEGIN
    FOR target IN
        SELECT table_name, string_agg(quote_literal(column_name), ', ') AS stamps
          FROM information_schema.columns JOIN information_schema.tables
               USING (table_schema, table_name)
         WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
           AND column_name IN ('asserted_at', 'recorded_at', 'tombstoned_at')
           AND data_type = 'timestamp with time zone'
         GROUP BY table_name
    LOOP
        EXECUTE format('CREATE OR REPLACE TRIGGER nora_eval_no_later BEFORE INSERT OR UPDATE '
            'ON public.%I FOR EACH ROW EXECUTE FUNCTION nora_eval_clock.no_later(%s)',
            target.table_name, target.stamps);
    END LOOP;
END $$
""")


#: A backfill clone's name; the driver refuses any other database.
BACKFILL_DATABASE = re.compile(r"nora_backfill_[a-z0-9_]+")


async def prepare_trial_write_clock(url: str) -> None:
    """Bind the trial's native defaults and history recorder to its SQL session clock."""
    _require_trial(url)
    await _install(url)


async def prepare_story_write_clock(url: str) -> None:
    """Let no row of a story's trial say that it was written later than the story's own time."""
    _require_trial(url)
    engine = harness_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(_NO_LATER)
            await conn.execute(_NO_LATER_ANYWHERE)
    finally:
        await engine.dispose()


def _require_trial(url: str) -> None:
    if not re.fullmatch(r"nora_e6_trial_(?:[0-9a-f]{12}_){2}[0-9a-f]{12}",
                        make_url(url).database or ""):
        raise EvidenceError("write clock requires a disposable eval trial")


async def prepare_backfill_write_clock(url: str) -> bool:
    """Bind a backfill clone's defaults to its session clock once; return whether it installed.

    A resumed run finds the clock already installed: rewriting the defaults twice
    would nest the clock function inside itself.
    """
    if not BACKFILL_DATABASE.fullmatch(make_url(url).database or ""):
        raise EvidenceError("write clock requires a backfill clone")
    engine = harness_engine(url)
    try:
        async with engine.connect() as conn:
            installed = await conn.scalar(sa.text(
                "SELECT to_regprocedure('nora_eval_clock.clock_timestamp()') IS NOT NULL"))
    finally:
        await engine.dispose()
    if installed:
        return False
    await _install(url)
    return True


async def _install(url: str) -> None:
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
