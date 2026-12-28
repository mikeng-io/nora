"""The `setting` table: one typed value for each declared setting that is set."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.engine import create_sync_engine
from nora.infra.sql.schema import DEPLOY_REVISION
from nora.infra.sql.schema_managed import SETTING

Value = str | int | float | bool
#: What is stored, by name. A name that is not in it is not set.
Stored = Mapping[str, Value]

_READ = sa.select(
    SETTING.c.name, SETTING.c.text_value, SETTING.c.number_value, SETTING.c.flag_value)


def _values(rows: Iterable[Any]) -> dict[str, Value]:
    found: dict[str, Value] = {}
    for name, text, number, flag in rows:
        if flag is not None:
            found[name] = flag
        elif number is not None:
            whole = number.is_finite() and number == number.to_integral_value()
            found[name] = int(number) if whole else float(number)
        else:
            found[name] = text
    return found


def read_settings(url: str) -> dict[str, Value]:
    """Every stored setting, on a connection of its own, for a process that has no engine yet. A
    database without the table never held one: the first start of a new installation finds none."""
    engine = create_sync_engine(url)
    try:
        with engine.connect() as conn:
            if conn.scalar(sa.select(sa.func.to_regclass(SETTING.name))) is None:
                return {}
            return _values(conn.execute(_READ))
    finally:
        engine.dispose()


def had_model(url: str) -> bool:
    """Whether any start on record had a model, or did not say: then one that finds none has lost
    it. Asked as `read_settings` is."""
    engine = create_sync_engine(url)
    started, settings = sa.exists().select_from(DEPLOY_REVISION), DEPLOY_REVISION.c.settings
    try:
        with engine.connect() as conn:
            if conn.scalar(sa.select(sa.func.to_regclass(DEPLOY_REVISION.name))) is None:
                return False
            if conn.scalar(sa.select(sa.func.to_regclass(SETTING.name))) is not None:
                started = started.where(sa.or_(
                    settings.is_(None), settings["llm.model"].astext != ""))
            return bool(conn.scalar(sa.select(started)))
    finally:
        engine.dispose()


async def stored_settings(conn: AsyncConnection) -> dict[str, Value]:
    """Every stored setting, one whose name is not declared too."""
    return _values(await conn.execute(_READ))


async def is_switched_on(engine: AsyncEngine, name: str) -> bool:
    """Whether a setting that is off by default is stored as on."""
    async with engine.connect() as conn:
        return await conn.scalar(
            sa.select(SETTING.c.flag_value).where(SETTING.c.name == name)) is True


async def lock_settings(conn: AsyncConnection) -> None:
    """Hold off every other writer to the end of the transaction; readers go on. Two settings
    changed at once could each be right alone and wrong together."""
    await conn.execute(sa.text("LOCK TABLE setting IN SHARE ROW EXCLUSIVE MODE"))


async def put_setting(
    conn: AsyncConnection, name: str, value: Value | None, *, operation_id: str,
) -> None:
    """Store one value as it was checked; None sets it back by removing the row."""
    if value is None:
        await conn.execute(sa.delete(SETTING).where(SETTING.c.name == name))
        return
    row = {
        "text_value": value if isinstance(value, str) else None,
        "number_value": None if isinstance(value, str | bool) else Decimal(repr(value)),
        "flag_value": value if isinstance(value, bool) else None,
        "operation_id": operation_id,
    }
    await conn.execute(pg_insert(SETTING).values(name=name, **row).on_conflict_do_update(
        index_elements=[SETTING.c.name], set_=row))
