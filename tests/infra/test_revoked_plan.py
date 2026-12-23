"""The revocation guard is planned once, however many rows a read asks it about."""

import sqlalchemy as sa

from nora.infra.sql.engine import create_sql_engine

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
    # The read itself and the guard's one plan.
    assert 2 <= len(planned) < _CALLS / 5, len(planned)
