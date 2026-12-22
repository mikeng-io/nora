"""One long-lived async engine over `postgresql+asyncpg://…`.

Nothing here is file-shaped: a URL has no parent directory to create, no
PRAGMAs are set on connect, and the read-only engine's guarantee is enforced
by Postgres, not by a URI flag.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

#: No query is compiled before it runs. The graph's reads branch over every source table, so
#: Postgres costs a large one high enough to compile it, which takes seconds and ignores a cancel.
_SESSION = {"jit": "off"}


def create_sql_engine(
    url: str, *, session_settings: Mapping[str, str] | None = None,
    pool_size: int | None = None, pool_timeout: float | None = None,
) -> AsyncEngine:
    """Create the application read/write engine from the supplied async PostgreSQL URL. A
    `pool_size` caps its connections with no overflow; a checkout waits `pool_timeout` at most."""
    bounded: dict[str, Any] = {} if pool_size is None else {"pool_size": pool_size,
                                                            "max_overflow": 0}
    if pool_timeout is not None:
        bounded["pool_timeout"] = pool_timeout
    return create_async_engine(
        url, connect_args={"server_settings": {**_SESSION, **(session_settings or {})}},
        **bounded,
    )


def create_readonly_sql_engine(url: str) -> AsyncEngine:
    """Enforce read-only operation in PostgreSQL so operator queries cannot accidentally mutate
    live data.
    """
    return create_async_engine(
        url,
        connect_args={"server_settings": {**_SESSION, "default_transaction_read_only": "on"}},
    )


def bind_sql_clock(engine: AsyncEngine, clock: Callable[[], datetime]) -> None:
    """Set the subject's clock on its own transactions, including pooled connections."""
    engine.update_execution_options(semantic_clock=clock)

    @sa.event.listens_for(engine.sync_engine, "begin")
    def set_clock(conn: sa.Connection) -> None:
        conn.exec_driver_sql("SELECT set_config('nora.subject_clock', $1, true)",
                             (clock().isoformat(),))


def sql_clock(conn: AsyncConnection, fallback: Any) -> Any:
    """Use the composed clock for a write, preserving the production default."""
    sync_conn = conn.sync_connection
    if sync_conn is None:
        return fallback
    clock = sync_conn.get_execution_options().get("semantic_clock")
    return clock() if clock is not None else fallback
