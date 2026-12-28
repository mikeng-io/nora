"""A part of a read that costs the rest nothing: with its own time, and undone where it fails."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import monotonic
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.domain.retrieval import RetrievalUnavailableError


@asynccontextmanager
async def aside(conn: AsyncConnection, until: float) -> AsyncIterator[None]:
    """Run what is inside in a savepoint until the event-loop time `until`, and not a statement
    longer. Whatever fails or overruns in it is one `RetrievalUnavailableError`."""
    loop, started = asyncio.get_running_loop(), monotonic()
    try:
        async with conn.begin_nested(), _ends_by(conn, until):
            yield
    except (sa.exc.SQLAlchemyError, GraphReadError, RetrievalUnavailableError, TimeoutError) as exc:
        late = loop.time() >= until
        statement_failure("question", exc, started, expired=late)
        raise RetrievalUnavailableError("questions_time" if late else "question_unread") from exc


@asynccontextmanager
async def _ends_by(conn: AsyncConnection, until: float) -> AsyncIterator[None]:
    # Postgres ends each statement, for one that is cancelled from here takes its connection
    # along. Each is given what is left when it begins, so that many short ones end in time too.
    loop, sync = asyncio.get_running_loop(), conn.sync_connection

    def limit(on: Any, *_: object) -> None:
        if (left := until - loop.time()) <= 0:
            raise TimeoutError
        on.connection.cursor().execute(f"SET LOCAL statement_timeout = {int(left * 1000) + 1}")

    was = await conn.scalar(sa.text("SHOW statement_timeout"))
    sa.event.listen(sync, "before_cursor_execute", limit)
    try:
        yield
    finally:
        sa.event.remove(sync, "before_cursor_execute", limit)
    await conn.execute(sa.text("SELECT set_config('statement_timeout', :to, true)"), {"to": was})
