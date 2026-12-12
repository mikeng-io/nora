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


def create_sql_engine(
    url: str, *, session_settings: Mapping[str, str] | None = None,
) -> AsyncEngine:
    """The application's read/write engine. `url` is a full
    `postgresql+asyncpg://…` URL (from `DATABASE_URL`, DEC-8)."""
    return create_async_engine(
        url, connect_args={"server_settings": dict(session_settings)} if session_settings else {},
    )


def create_readonly_sql_engine(url: str) -> AsyncEngine:
    """An engine that CANNOT write, for the operator control plane.

    `nora groups` and `nora persons pending` are strictly read-only, and the
    honest way to say so is to make a write impossible rather than to promise one
    is never issued. Postgres enforces it: every connection opens with
    `default_transaction_read_only=on`, so any INSERT/UPDATE/DELETE raises
    `ReadOnlySqlTransaction` at the server, and NOT a caller keeping a promise.

    In the deployment this engine is additionally pointed at a `GRANT SELECT`-only
    role whose write privileges do not exist at all; that role is
    defence in depth on top of the session setting, and this engine works over
    either a read-only role's URL or the write role's — the read-only guarantee
    here does not depend on which.
    """
    return create_async_engine(
        url,
        connect_args={"server_settings": {"default_transaction_read_only": "on"}},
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
