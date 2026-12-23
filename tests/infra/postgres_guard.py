"""Refuse a statement on the shared test server that could see or touch another run.

It reads what both drivers send from this process, so Nora's own queries are judged like a
test's. It catches a mistake, not an evasion, and a child process is not covered.
"""

from __future__ import annotations

import itertools
import re
from typing import Any

import asyncpg  # type: ignore[import-untyped]  # asyncpg ships no type stubs
import psycopg
from psycopg import sql

_VIEW = re.compile(r"\bpg_(?:locks|stat_activity|database|stat_database)\b", re.IGNORECASE)
#: One backend, one database, or the database this connection is in.
_SCOPED = re.compile(
    r"""\bcurrent_database\(\)
    | \b(?:datname|dbname)\s*(?:=|~|LIKE)\s*(?:ANY\s*\(\s*)?(?:%s|:\w+|\$\d+|%\(|CAST\()
    | \b(?:pid|oid)\s*=\s*(?:ANY\s*\(\s*)?(?:%s|:\w+|\$\d+|%\(|CAST\(|pg_backend_pid\(\))
    | (?:%s|:\w+|\$\d+|%\()(?:::\w+)?\s*=\s*ANY\s*\(\s*pg_blocking_pids\(
    | \bdatname\s*=\s*'[^']*[0-9a-f]{8}[^']*'
    """, re.IGNORECASE | re.VERBOSE)
_COMMENT = re.compile(r"/\*.*?\*/|--[^\n]*", re.DOTALL)
_WHOLE_SERVER = re.compile(
    r"\bALTER\s+SYSTEM\b|\bpg_reload_conf\b|\bpg_stat_(?:wal|checkpointer|bgwriter|io)\b"
    r"|\bpg_stat_reset", re.IGNORECASE)
#: Databases and roles are the server's, so a name another run could pick collides.
_NAMED = re.compile(
    r"^\s*(?:CREATE|DROP|ALTER)\s+(?:DATABASE|ROLE|USER)\s+(?:IF\s+EXISTS\s+)?(\"[^\"]+\"|\S+)",
    re.IGNORECASE)
_UNIQUE = re.compile(r"[0-9a-f]{8}")
#: The server's own upkeep and the cost receipt look at every run on purpose.
UPKEEP = "nora-test-"


def refusal(statement: str) -> str | None:
    """Why `statement` may not run on the shared server, or None."""
    statement = _COMMENT.sub(" ", statement)
    if found := _WHOLE_SERVER.search(statement):
        return f"{found[0]} is about the whole server"
    if (named := _NAMED.match(statement)) and not _UNIQUE.search(named[1]):
        return f"{named[1]} is a name another run could use"
    if (view := _VIEW.search(statement)) and not _SCOPED.search(statement):
        return f"{view[0]} is read for every run on the server"
    return None


class SharedServerGuard:
    """Judges this process's statements to `port`; `refused` is what a test must answer for."""

    def __init__(self, port: int) -> None:
        self._port = port
        self._patched: list[tuple[type, str, Any]] = []
        self.refused: list[str] = []

    def _judge(self, statement: str) -> None:
        if (reason := refusal(statement)) is not None:
            message = (
                f"{reason}, and other test runs share it: name current_database() or one "
                "backend, or mark the module `own_postgres` (tests/README.md, Test "
                f"PostgreSQL): {' '.join(statement.split())[:300]}"
            )
            self.refused.append(message)
            raise RuntimeError(message)

    def _patch(self, owner: type, name: str, replacement: Any) -> None:
        self._patched.append((owner, name, owner.__dict__[name]))
        setattr(owner, name, replacement)

    def install(self) -> None:
        guard = self

        def psycopg_text(cursor: Any, query: Any) -> str | None:
            info = cursor.connection.info
            name = info.parameter_status("application_name") or ""
            if info.port != guard._port or name.startswith(UPKEEP):
                return None
            if isinstance(query, sql.Composable):
                return query.as_string(cursor)
            return query.decode() if isinstance(query, bytes) else str(query)

        cursors = (psycopg.Cursor, psycopg.AsyncCursor,
                   psycopg.ServerCursor, psycopg.AsyncServerCursor)
        for cursor_type, name in itertools.product(
            cursors, ("execute", "executemany", "stream", "copy")
        ):
            original = cursor_type.__dict__.get(name)
            if original is None:
                continue  # inherited from one that is patched

            def run(self: Any, query: Any, *args: Any, _original: Any = original,
                    **kwargs: Any) -> Any:
                if (text := psycopg_text(self, query)) is not None:
                    guard._judge(text)
                return _original(self, query, *args, **kwargs)

            self._patch(cursor_type, name, run)
        for name in ("execute", "_execute", "prepare", "executemany", "cursor",
                     "copy_from_query"):
            original = asyncpg.Connection.__dict__[name]

            def send(self: Any, query: str, *args: Any, _original: Any = original,
                     **kwargs: Any) -> Any:
                if self._addr[1] == guard._port:
                    guard._judge(query)
                return _original(self, query, *args, **kwargs)

            self._patch(asyncpg.Connection, name, send)

    def remove(self) -> None:
        while self._patched:
            owner, name, original = self._patched.pop()
            setattr(owner, name, original)

    def take(self) -> list[str]:
        refused, self.refused = self.refused, []
        return refused
