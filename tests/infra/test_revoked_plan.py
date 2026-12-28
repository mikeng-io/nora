"""The revocation guard is planned once, however many rows a read asks it about."""

from datetime import UTC, datetime

import sqlalchemy as sa

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_revocations import (
    RestoreRevocations,
    RevocationMark,
    install_revocations_in,
)

_CALLS = 50


async def test_the_guard_is_not_planned_again_for_every_row(clean_pg_url):
    """The session plans every statement on each run, as Postgres may choose to by its
    statistics; the server reports each plan it makes."""
    engine = create_sql_engine(clean_pg_url, session_settings={
        "plan_cache_mode": "force_custom_plan"})
    plans: list[str] = []
    try:
        async with engine.connect() as conn:
            raw = await conn.get_raw_connection()
            raw.driver_connection.add_log_listener(
                lambda _, notice: plans.append(notice.message))
            await conn.exec_driver_sql("SET debug_print_plan = on")
            await conn.exec_driver_sql("SET client_min_messages = log")
            rows = await conn.scalar(sa.text(
                "SELECT count(*) FROM generate_series(1, :calls) AS n "
                "WHERE NOT nora_graph_revoked('unit', 'claim:' || n, 'messages', n::text)"),
                {"calls": _CALLS})
            await conn.exec_driver_sql("SET client_min_messages = warning")
    finally:
        await engine.dispose()
    assert rows == _CALLS
    planned = [message for message in plans if message.startswith("plan")]
    # The read itself and the guard once. Tables that other tests make on this server can have the
    # session drop its plans, and then a plan is made anew; one for each row is 51.
    assert 2 <= len(planned) < _CALLS / 2, len(planned)


async def test_the_guard_plans_with_the_counts_of_the_revocations_just_installed(clean_pg_url):
    """Its one plan reads the whole list on each call when it is made without them."""
    engine = create_sql_engine(clean_pg_url)
    keys = tuple(("unit", "graph", f"claim:{number}") for number in range(300))
    try:
        async with engine.begin() as conn:
            await install_revocations_in(
                conn, RestoreRevocations(RevocationMark("synthetic", 1, datetime.now(UTC)), keys))
            counted = await conn.scalar(sa.text(
                "SELECT reltuples FROM pg_class WHERE relname = 'graph_restore_revocation'"))
    finally:
        await engine.dispose()
    assert counted == len(keys) + 1
