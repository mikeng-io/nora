"""Own populated database templates for explicit local graph measurement."""

import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from nora.infra.sql.migrations_runner import run_migrations
from nora.subject.sandbox import sandbox_database
from tests.fixtures.graph_query_provenance import used_graph_template

_ROOT = Path(__file__).resolve().parents[2]
_CASE_INPUTS = (
    "deploy/postgres/image",
    "tests/fixtures/graph_query_shapes.py",
    "tests/integration/snapshot_rows.py",
)
_CACHE_URL = "NORA_GRAPH_QUERY_TEMPLATE_URL"
_CACHE_DATABASE = "nora_graph_query_fixtures"
_MARKER = "nora-graph-query-fixture"
_Foreground = dict[str, int | str]
_Populate = Callable[[str], Awaitable[_Foreground | None]]


@dataclass(frozen=True)
class GraphQueryTemplate:
    name: str
    digest: str
    cache_url: str = field(repr=False)
    load_seconds: float
    database_bytes: int
    foreground: _Foreground | None = None
    retained: bool = False

    def clone(self):
        used_graph_template(self.name, self.digest)
        return sandbox_database(self.cache_url, template=self.name,
                                name=f"gq_read_{uuid4().hex}", disconnect_template=False)

    def receipt(self):
        used_graph_template(self.name, self.digest)
        return {"template": self.name, "digest": self.digest, "load_seconds": self.load_seconds,
                "database_bytes": self.database_bytes}


def fixture_digest(shape: str, revision: str, recipe: str = "") -> str:
    digest = sha256(f"{_MARKER}\0{shape}\0{revision}\0{recipe}\0".encode())
    paths = tuple(_ROOT / location for location in _CASE_INPUTS)
    migrations = _ROOT / "nora/infra/sql/migrations/versions"
    for path in (*paths, *sorted(migrations.glob("*.py")), *sorted(migrations.glob("*.sql"))):
        digest.update(str(path.relative_to(_ROOT)).encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def persistent_fixture_url() -> str | None:
    raw = os.environ.get(_CACHE_URL)
    if not raw:
        return None
    url = make_url(raw)
    if url.host not in {"localhost", "127.0.0.1", "::1"} or url.database != _CACHE_DATABASE:
        raise ValueError(f"{_CACHE_URL} must name the dedicated local {_CACHE_DATABASE} database")
    return raw


async def retained_template(shape: str) -> GraphQueryTemplate | None:
    """Reuse a named earlier measurement input, verified against its database receipt."""
    manifest = os.environ.get("NORA_GRAPH_QUERY_RETAINED_TEMPLATES")
    if not manifest:
        return None
    entry = json.loads(await asyncio.to_thread(Path(manifest).read_text)).get(shape)
    if entry is None:
        return None
    source = persistent_fixture_url()
    assert source is not None
    name, digest = entry["template"], entry["digest"]
    assert name == f"gq_{shape.replace('-', '_')}_{digest[:20]}"
    admin = create_async_engine(source)
    try:
        async with admin.connect() as conn:
            info = json.loads(await conn.scalar(sa.text("""
                SELECT shobj_description(oid, 'pg_database')
                FROM pg_database WHERE datname = :name
            """), {"name": name}) or "{}")
        assert info.get("owner") == _MARKER and info.get("digest") == digest, shape
        used_graph_template(name, digest)
        return GraphQueryTemplate(name, digest, source, info["load_seconds"],
                                  info["database_bytes"], info.get("foreground"), retained=True)
    finally:
        await admin.dispose()


async def _retire_superseded(conn, prefix: str, name: str) -> None:
    quote = conn.dialect.identifier_preparer.quote_identifier
    templates = await conn.execute(sa.text("""
        SELECT datname, shobj_description(oid, 'pg_database') AS marker FROM pg_database
         WHERE left(datname, length(:prefix)) = :prefix AND datname <> :name
    """), {"prefix": prefix, "name": name})
    for old, raw in templates:
        if raw and json.loads(raw).get("owner") == _MARKER:
            await conn.exec_driver_sql(f"DROP DATABASE {quote(old)}")


async def populated_template(
    shape: str, revision: str, populate: _Populate, *,
    base: GraphQueryTemplate | None = None, recipe: str = "",
) -> GraphQueryTemplate:
    source = persistent_fixture_url()
    if source is None:
        raise ValueError(f"{_CACHE_URL} is required for persistent measurements")
    digest = fixture_digest(shape, revision, recipe)
    prefix = f"gq_{shape.replace('-', '_')}_"
    name = prefix + digest[:20]
    staging = f"gq_build_{uuid4().hex}"
    admin = create_async_engine(source, isolation_level="AUTOCOMMIT")
    quote = admin.dialect.identifier_preparer.quote_identifier
    sibling = make_url(source).set(database=staging).render_as_string(hide_password=False)
    try:
        async with admin.connect() as conn:
            entry = (await conn.execute(sa.text("""
                SELECT shobj_description(oid, 'pg_database') AS marker
                  FROM pg_database WHERE datname = :name
            """), {"name": name})).one_or_none()
            if entry is not None:
                info = json.loads(entry.marker or "{}")
                if info.get("owner") != _MARKER or info.get("digest") != digest:
                    raise RuntimeError("graph fixture template has no valid build receipt")
                await _retire_superseded(conn, prefix, name)
                return GraphQueryTemplate(name, digest, source, info["load_seconds"],
                                          info["database_bytes"], info.get("foreground"))
            template = f" TEMPLATE {quote(base.name)}" if base is not None else ""
            await conn.exec_driver_sql(f"CREATE DATABASE {quote(staging)}{template}")
            try:
                if base is None:
                    await asyncio.to_thread(run_migrations, sibling)
                start = perf_counter()
                foreground = await populate(sibling)
                if foreground is None and base is not None:
                    foreground = base.foreground
                elapsed = perf_counter() - start + (base.load_seconds if base else 0)
                size = await conn.scalar(
                    sa.text("SELECT pg_database_size(:name)"), {"name": staging},
                )
                info = {"owner": _MARKER, "digest": digest, "load_seconds": elapsed,
                        "database_bytes": size}
                if foreground is not None:
                    info["foreground"] = foreground
                marker = sa.literal(json.dumps(info)).compile(
                    dialect=admin.dialect, compile_kwargs={"literal_binds": True},
                )
                await conn.exec_driver_sql(f"COMMENT ON DATABASE {quote(staging)} IS {marker}")
                await conn.exec_driver_sql(
                    f"ALTER DATABASE {quote(staging)} RENAME TO {quote(name)}",
                )
            except BaseException:
                await conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {quote(staging)} WITH (FORCE)")
                raise
            await _retire_superseded(conn, prefix, name)
            return GraphQueryTemplate(name, digest, source, elapsed, size, foreground)
    finally:
        await admin.dispose()
