"""Relabel a stopped, already migrated eval copy without running graph DDL.

Use PostgreSQL 18 client tools and libpq connection settings, for example
`uv run python -m scripts.restamp_graph_eval nora_e6_eval`. Stop writers first.
"""

import argparse
import hashlib
import os
import re
import subprocess

import psycopg

from nora.infra.sql.migrations_runner import MIGRATION_LOCK_KEY

_OLD = "0228_presence_link_index"
_NEW = "0165_cognitive_graph_cutover"
# Ordered pg_dump of the cutover, pinned independently of future migrations.
# Preparation puts lineage_room before embedding_prefix. Direct upgrade reverses them.
_SCHEMAS = {
    "9f9a633d73dc003ae70c41404a242f85972518a6f5fa8edebd21cec9085e40b9",
    "f5cd8e2846e5f983121a9f4ba6c29df619e9acf2e535f7b50f7e2ca72cf88c47",
}


def schema_digest(dump: str) -> str:
    lines = (line for line in dump.splitlines() if not line.startswith(
        ("-- Dumped from database version ", "-- Dumped by pg_dump version ",
         "\\restrict ", "\\unrestrict "),
    ))
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def restamp(database: str) -> None:
    if (not re.fullmatch(r"[a-zA-Z0-9_-]+", database) or database == "nora"
            or "5435" in os.environ.get("PGPORT", "").split(",")):
        raise ValueError("refusing production or invalid database target")
    with psycopg.connect(dbname=database) as conn:
        if conn.info.dbname != database or conn.info.port == 5435:
            raise ValueError("refusing unexpected database target")
        conn.execute("SET LOCAL lock_timeout = '5s'")
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_KEY,))
        conn.execute("LOCK TABLE public.alembic_version IN SHARE ROW EXCLUSIVE MODE")
        if conn.execute("SELECT version_num FROM public.alembic_version").fetchall() != [(_OLD,)]:
            raise ValueError(f"expected exactly one revision, {_OLD}")
        snapshot, = next(conn.execute("SELECT pg_export_snapshot()"))
        result = subprocess.run(  # noqa: S603 -- fixed command with an explicit database name
            ["pg_dump", "--schema-only", "--no-owner", "--no-privileges", "--no-password",  # noqa: S607
             "--snapshot", snapshot, "--dbname", database],
            check=True, capture_output=True, text=True,
        )
        if schema_digest(result.stdout) not in _SCHEMAS:
            raise ValueError("schema differs from the graph cutover")
        changed = conn.execute(
            "UPDATE public.alembic_version SET version_num = %s WHERE version_num = %s",
            (_NEW, _OLD),
        )
        if changed.rowcount != 1:
            raise ValueError("revision changed during verification")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    restamp(parser.parse_args().database)
    print(f"Verified graph schema and stamped {_NEW}")
