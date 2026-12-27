"""What is told of the settings: what is set and by whom, what runs, what was changed, and which
version of her doctrine runs."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.prices import SET, UNSET
from nora.infra.sql.schema import DEPLOY_REVISION, DOCTRINE_REVISION, REVISION_BLOB
from nora.infra.sql.schema_managed import MANAGED_ALIAS, MANAGED_OPERATION, SETTING
from nora.infra.sql.settings import Stored, Value, stored_settings

#: What a change of the configuration is of.
ChangeOf = Literal["setting", "price"]
Layer = Literal["character", "law", "practice"]
#: Each kind of doctrine file by the layer it belongs to.
_LAYERS: Mapping[str, Layer] = {
    "identity": "character", "constraint": "law", "conduct": "practice", "instrument": "practice"}
_ID_LENGTH = 32
_KIND = re.compile(r"^kind:\s*([a-z]+)\s*$", re.MULTILINE)
_O = MANAGED_OPERATION.c
#: Who asked, as the person they are now.
_BY = sa.func.coalesce(MANAGED_ALIAS.c.person_id, _O.actor)
_ASKED = MANAGED_OPERATION.outerjoin(
    MANAGED_ALIAS, MANAGED_ALIAS.c.former_person_id == _O.actor)
#: What each kind of operation that changes the configuration changes. Its snapshot holds under
#: `changes`, by the id of each thing it changed, what that was and what it is.
_CHANGES: Mapping[str, ChangeOf] = {
    "change_settings": "setting", "import_settings": "setting", SET: "price", UNSET: "price"}


@dataclass(frozen=True)
class Set:
    """Who set what is set, and when. `by` is None where it was done at the host."""

    by: str | None
    at: datetime


@dataclass(frozen=True)
class ConfigurationChange:
    """One thing that one operation changed. None is not set, and a price is told as its parts."""

    operation_id: str
    of: ChangeOf
    name: str
    before: Value | Mapping[str, str | None] | None
    after: Value | Mapping[str, str | None] | None
    by: str | None
    at: datetime


@dataclass(frozen=True)
class DoctrineLayer:
    """`version` names what the layer's files said, and is another once any of them changed."""

    name: Layer
    version: str
    since: datetime


def change_id(one: ConfigurationChange) -> str:
    """What one is told by: the operation's own id names who asked for it."""
    return hashlib.sha256(f"{one.operation_id}\n{one.name}".encode()).hexdigest()[:_ID_LENGTH]


def _change_id(operation_id: Any, name: Any) -> sa.ColumnElement[str]:
    """`change_id`, as the database reckons it."""
    text = sa.func.convert_to(sa.func.concat(operation_id, "\n", name), "UTF8")
    return sa.func.left(sa.func.encode(sa.func.sha256(text), "hex"), _ID_LENGTH)


class SqlSettingReads:
    """Every read raises when the database cannot be read."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def settings_now(self) -> tuple[Stored, Mapping[str, Set]]:
        """What is set, and who set each."""
        async with self._engine.connect() as conn:
            await conn.execution_options(isolation_level="REPEATABLE READ")
            stored = await stored_settings(conn)
            rows = await conn.execute(
                sa.select(SETTING.c.name, _BY.label("by"), _O.created_at)
                .select_from(_ASKED.join(SETTING, SETTING.c.operation_id == _O.operation_id)))
            return stored, {row.name: Set(row.by, row.created_at) for row in rows}

    async def settings_at_start(self) -> Stored | None:
        """What Nora started with last; None where that start did not say."""
        d = DEPLOY_REVISION.c
        async with self._engine.connect() as conn:
            found: Stored | None = await conn.scalar(sa.select(d.settings).order_by(
                d.started_at.desc(), d.id.desc()).limit(1))
        return found

    async def configuration_changes(
        self, *, limit: int, before: tuple[datetime, str, str] | None = None,
        only: str | None = None,
    ) -> tuple[ConfigurationChange, ...]:
        """The latest changes, those after the one `before` names, or the one whose id is `only`."""
        changed = sa.func.jsonb_each(_O.snapshot["changes"]).table_valued(
            sa.column("key", sa.Text), sa.column("value", pg.JSONB)).lateral("changed")
        place = sa.tuple_(_O.created_at, _O.operation_id, changed.c.key)
        query = sa.select(
            _O.operation_id, _O.kind, changed.c.key, changed.c.value, _BY.label("by"),
            _O.created_at,
        ).select_from(_ASKED.join(changed, sa.true())).where(_O.kind.in_(_CHANGES)).order_by(
            _O.created_at.desc(), _O.operation_id.desc(), changed.c.key.desc()).limit(limit)
        if only is not None:
            query = query.where(_change_id(_O.operation_id, changed.c.key) == only)
        if before is not None:
            query = query.where(place < sa.tuple_(*(sa.literal(part) for part in before)))
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        return tuple(ConfigurationChange(
            row.operation_id, _CHANGES[row.kind], row.key, row.value["from"], row.value["to"],
            row.by, row.created_at) for row in rows)

    async def doctrine_layers(self) -> tuple[DoctrineLayer, ...]:
        """The layers of the doctrine Nora loaded last; empty where no load was recorded."""
        d, b = DOCTRINE_REVISION.c, REVISION_BLOB.c
        async with self._engine.connect() as conn:
            loaded = (await conn.execute(
                sa.select(d.files, d.loaded_at).where(d.corpus == "doctrine")
                .order_by(d.loaded_at.desc(), d.id.desc()).limit(1))).one_or_none()
            if loaded is None:
                return ()
            files: Mapping[str, str] = loaded.files
            texts = {row.sha256: row.content for row in await conn.execute(
                sa.select(b.sha256, b.content).where(b.sha256.in_(files.values())))}
        held: dict[Layer, list[str]] = {"character": [], "law": [], "practice": []}
        for path, digest in sorted(files.items()):
            kind = _KIND.search(texts.get(digest, ""))
            if kind is not None and (layer := _LAYERS.get(kind[1])) is not None:
                held[layer].append(f"{path} {digest}")
        return tuple(
            DoctrineLayer(layer, hashlib.sha256("\n".join(lines).encode()).hexdigest()[:12],
                          loaded.loaded_at)
            for layer, lines in held.items() if lines)
