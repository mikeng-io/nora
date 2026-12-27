"""The logins an install gives each process, on a test's own database."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from sqlalchemy.engine import make_url

from nora.infra.sql.engine import listen_dsn
from nora.infra.sql.process_logins import make_process_logins


@contextmanager
def own_logins(url: str) -> Iterator[dict[str, str]]:
    """Each process's address, made as the host makes it; the logins go with the test."""
    made = make_process_logins(url)
    try:
        yield made
    finally:
        with psycopg.connect(listen_dsn(url), autocommit=True) as conn:
            for address in made.values():
                login = make_url(address).username
                conn.execute(f"DROP OWNED BY {login}")
                conn.execute(f"DROP ROLE {login}")
