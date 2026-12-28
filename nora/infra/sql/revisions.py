"""Record loaded instructions, configuration and code because host files and deployed images
cannot reconstruct historical state after replacement.
"""

from __future__ import annotations

import hashlib
import json
import socket
import tomllib
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.resource_registry import Conversation
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.schema import (
    CONFIG_REVISION,
    DEPLOY_REVISION,
    DOCTRINE_REVISION,
    REVISION_BLOB,
)

__all__ = ["SqlRevisionStore", "content_sha256", "tree_sha256"]

#: About 32 MB. The whole table (3.7 GB) took 8 to 11 s of disk each hour and after each start.
HISTORY_SAMPLE_PAGES = 4096


def content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def tree_sha256(files: Mapping[str, str]) -> str:
    """One digest for a set of files: over the sorted `path -> sha256` map,
    so the same tree hashes the same whatever order it was read in."""
    return content_sha256(json.dumps(dict(sorted(files.items())), separators=(",", ":")))


def _units_named(content: str) -> frozenset[str] | None:
    """The units a policy file names, or None where it cannot be read."""
    try:
        policy = tomllib.loads(content)
        rooms = {str(room.get("unit", Conversation.unit)) for room in policy.get(
            "conversations", ())}
        return frozenset(rooms - {""} | set(policy.get("units", {})))
    except (ValueError, AttributeError, TypeError):
        return None


def _newest(file: str) -> sa.Select[Any]:
    c = CONFIG_REVISION.c
    return sa.select(c.content_sha256, c.loaded_at).where(c.file == file).order_by(
        c.loaded_at.desc(), c.id.desc()).limit(1)


class SqlRevisionStore:
    """Writes `revision_blob`, `doctrine_revision`, `config_revision` and
    `deploy_revision`. Written by `nora.app.revisions.RevisionRecorder`;
    read by `nora.infra.sql.snapshot_at`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        #: `units_since` as it was at the loads counted here.
        self._since: tuple[tuple[Any, ...], dict[str, datetime]] | None = None

    @property
    def process_engine(self) -> AsyncEngine:
        """The process's own, for what `__main__` starts beside this."""
        return self._engine

    async def record_instructions(
        self, *, corpus: str, files: Mapping[str, str], loaded_at: datetime,
        assembled_sha256: str | None, hostname: str,
    ) -> str:
        """One load of `corpus` (`doctrine` or `dreamer`): `files` maps each
        path relative to the corpus directory to its text. Returns the
        tree's digest."""
        digests = {path: content_sha256(text) for path, text in files.items()}
        tree = tree_sha256(digests)
        async with self._engine.begin() as conn:
            await self._blobs(conn, {digests[p]: t for p, t in files.items()})
            await conn.execute(sa.insert(DOCTRINE_REVISION).values(
                corpus=corpus, content_sha256=tree, assembled_sha256=assembled_sha256,
                files=digests, loaded_at=sql_clock(conn, loaded_at), hostname=hostname,
            ))
        return tree

    async def record_config(
        self, *, file: str, path: str, content: str, loaded_at: datetime, hostname: str,
        changed: bool = False,
    ) -> str:
        """One config file as a process loaded it. Returns its digest. With `changed`, only one
        that differs from the file's newest row is written, and never as older than that."""
        digest = content_sha256(content)
        if changed and await self.config_stands(file=file, content=content):
            return digest
        async with self._engine.begin() as conn:
            if changed:
                # Two processes that see one change write one row.
                await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
                    sa.func.hashtextextended(f"config_revision:{file}", 0))))
                last = (await conn.execute(_newest(file))).first()
                if last is not None:
                    if last.content_sha256 == digest:
                        return digest
                    loaded_at = max(loaded_at, last.loaded_at)
            await self._blobs(conn, {digest: content})
            await conn.execute(sa.insert(CONFIG_REVISION).values(
                file=file, path=path, content_sha256=digest, loaded_at=sql_clock(conn, loaded_at),
                hostname=hostname,
            ))
        return digest

    async def config_stands(self, *, file: str, content: str) -> bool:
        """Whether `content` is what the file's newest row holds."""
        async with self._engine.connect() as conn:
            last = (await conn.execute(_newest(file))).first()
        return last is not None and last.content_sha256 == content_sha256(content)

    async def recorded_contents(self, file: str) -> list[str]:
        """Every content `file` was ever loaded with."""
        c, b = CONFIG_REVISION.c, REVISION_BLOB.c
        async with self._engine.connect() as conn:
            return list((await conn.scalars(sa.select(b.content).where(b.sha256.in_(
                sa.select(c.content_sha256).where(c.file == file))))).all())

    async def units_since(self) -> dict[str, datetime]:
        """Since when each unit is on again that an earlier `policy.toml` had and a later one did
        not name, or that came anew: the load that named it after the last one that did not."""
        c, b = CONFIG_REVISION.c, REVISION_BLOB.c
        loads = sa.select(c.content_sha256, c.loaded_at).where(
            c.file == "policy.toml").order_by(c.loaded_at, c.id)
        async with self._engine.connect() as conn:
            stand = tuple((await conn.execute(sa.select(
                sa.func.count(), sa.func.max(c.id)).where(c.file == "policy.toml"))).one())
            if self._since is not None and self._since[0] == stand:
                return self._since[1]
            rows = (await conn.execute(loads)).all()
            named = {row.sha256: _units_named(row.content) for row in await conn.execute(
                sa.select(b.sha256, b.content).where(
                    b.sha256.in_({row.content_sha256 for row in rows})))}
        since: dict[str, datetime] = {}
        before: frozenset[str] | None = None
        for row in rows:
            units = named.get(row.content_sha256)
            if units is None:
                continue  # Not to be read, which says nothing of any unit.
            if before is not None:
                since.update(dict.fromkeys(units - before, row.loaded_at))
            before = units
        self._since = stand, since
        return since

    async def record_reload(self, file: str, path: Path, content: str) -> None:
        """A policy/identity reload about to go live (`ReloadFiles.record_with`),
        dated now; a failure raises and the reload is refused."""
        await self.record_config(file=file, path=str(path), content=content,
                                 loaded_at=datetime.now(UTC), hostname=socket.gethostname())

    async def record_deploy(
        self, *, started_at: datetime, manifest_status: str, version: str | None,
        git_sha: str | None, built_at: str | None, image_id: str | None, hostname: str,
        settings: Mapping[str, Any] | None = None,
    ) -> None:
        """One process start, the code it ran and the declared settings it ran with."""
        async with self._engine.begin() as conn:
            await conn.execute(sa.insert(DEPLOY_REVISION).values(
                started_at=sql_clock(conn, started_at), manifest_status=manifest_status,
                version=version,
                git_sha=git_sha, built_at=built_at, image_id=image_id, hostname=hostname,
                settings=None if settings is None else dict(settings),
            ))

    async def history_sizes(
        self, *, sample_pages: int = HISTORY_SAMPLE_PAGES,
    ) -> dict[str, tuple[int, int]]:
        """Report version counts and bytes per table so history growth remains attributable.
        Exact up to `sample_pages`; beyond, projected from about that many pages."""
        async with self._engine.connect() as conn:
            pages = (await conn.execute(sa.text(
                "SELECT pg_relation_size('row_history') / current_setting('block_size')::int"
            ))).scalar_one()
            share = min(1.0, sample_pages / max(pages, 1))
            rows = (await conn.execute(sa.text(
                "SELECT table_name, count(*), coalesce(sum(pg_column_size(h.*)), 0) "
                "FROM row_history h TABLESAMPLE SYSTEM (:percent) GROUP BY table_name"
            ), {"percent": share * 100})).all()
        return {str(r[0]): (round(r[1] / share), round(int(r[2]) / share)) for r in rows}

    @staticmethod
    async def _blobs(conn: AsyncConnection, blobs: Mapping[str, str]) -> None:
        if not blobs:
            return
        await conn.execute(
            pg_insert(REVISION_BLOB)
            .values([{"sha256": sha, "content": text} for sha, text in blobs.items()])
            .on_conflict_do_nothing(index_elements=[REVISION_BLOB.c.sha256])
        )
