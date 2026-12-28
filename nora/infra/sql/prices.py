"""What each model costs: what its maker lists, what was set here instead and by whom, and the one
way that is changed. Who may change it is asked before this."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.managed import (
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
)
from nora.domain.model_names import same_model
from nora.infra.list_prices import Price
from nora.infra.sql.managed_operations import record_once
from nora.infra.sql.schema_managed import MANAGED_ALIAS, MANAGED_OPERATION
from nora.infra.sql.schema_usage import MODEL_CALL, MODEL_PRICE

#: What a call is told and priced by: the model that answered, else the one asked for.
ANSWERED = sa.func.coalesce(MODEL_CALL.c.served_model, MODEL_CALL.c.model)
#: A price from then on is one for every call that was recorded.
EVER = datetime(1970, 1, 1, tzinfo=UTC)
SET, UNSET = "set_price", "unset_price"
#: From when a price counts: for every recorded call, from this moment, or from a time that is told.
#: The first takes the place of all that was set, the second of what was set for later.
When = Literal["ever", "now"] | datetime
Refused = Literal["stale_revision", "no_such_price"]

_P, _O = MODEL_PRICE.c, MANAGED_OPERATION.c
#: Who asked, as the person they are now.
_BY = sa.func.coalesce(MANAGED_ALIAS.c.person_id, _O.actor)


@dataclass(frozen=True, slots=True)
class HeldPrice:
    price: Price
    source: str
    valid_from: datetime


@dataclass(frozen=True, slots=True)
class OwnPrice:
    """`since` None is for every recorded call. Where nobody recorded who set it, both are None,
    and `by` alone where it was done at the host."""

    price: Price
    since: datetime | None
    by: str | None
    at: datetime | None


@dataclass(frozen=True, slots=True)
class ModelPrices:
    """The prices of one model under the name that answered. `own` are the latest first, and stand
    under `set_as`. `now` is what holds, and is one of them or `listed`."""

    model: str
    set_as: str
    own: tuple[OwnPrice, ...]
    listed: Price | None
    now: Price | None
    listed_holds: bool
    revision: str


@dataclass(frozen=True, slots=True)
class PriceOperation:
    """What became of one change of what is set under `set_as`. `revision` is what stands now, to
    whoever asks for a change that is refused because another one was seen."""

    kind: str
    model: str
    set_as: str
    refused: Refused | None
    at: datetime
    revision: str | None = None


class SqlPrices:
    """The `model_price` table. Every method raises when it cannot do what it says."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def prices(self) -> list[HeldPrice]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(MODEL_PRICE).order_by(
                _P.model, _P.source, _P.valid_from))).all()
        return [HeldPrice(price_of(row), row.source, row.valid_from) for row in rows]

    async def meets_a_call(self, model: str) -> bool:
        """Whether any recorded call goes by a name that a price of `model` is for."""
        async with self._engine.connect() as conn:
            names = (await conn.execute(sa.select(ANSWERED).distinct())).scalars().all()
        return any(same_model(name, {model}) for name in names)

    async def model_prices(self) -> list[ModelPrices]:
        """Those of each model that a unit's call was answered by, and of each that one was set for.
        What only private rooms used is in neither, or its first call would be told here."""
        # Every call that is held, which is of 400 days at most (`nora.infra.sql.usage.KEPT`).
        used = sa.select(ANSWERED).where(MODEL_CALL.c.unit_key.is_not(None)).distinct()
        async with self._engine.connect() as conn:
            await conn.execution_options(isolation_level="REPEATABLE READ")
            names = set((await conn.execute(used)).scalars())
            rows = (await conn.execute(sa.select(
                MODEL_PRICE, _BY.label("by"), _O.created_at.label("set_at"),
            ).select_from(MODEL_PRICE.outerjoin(
                MANAGED_OPERATION, _O.operation_id == _P.operation_id).outerjoin(
                MANAGED_ALIAS, MANAGED_ALIAS.c.former_person_id == _O.actor,
            )).order_by(_P.valid_from))).all()
            now = (await conn.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
        own: dict[str, list[Any]] = {}
        listed: dict[str, Price] = {}
        for row in rows:
            if row.source == "set":
                own.setdefault(row.model, []).append(row)
            else:
                listed[row.model] = price_of(row)
        names |= own.keys() - {same_model(name, own.keys()) for name in names}
        return [_told(name, own, listed, now) for name in sorted(names)]

    async def change_price(
        self, model: str, price: Price | None, *, since: When = "now", seen: str | None = None,
        operation_id: str, actor: str | None, exactly: bool = False,
    ) -> PriceOperation:
        """Set what a model costs, or with None take back all that was set for it, once for each
        operation. Its id with another effect raises `OperationConflictError`. `seen` is the
        revision the asker saw, None where that is not asked."""
        asked = {"model": model, "price": None if price is None else _told_rates(price),
                 "since": None if price is None else
                 since.isoformat() if isinstance(since, datetime) else since, "seen": seen}
        kind = UNSET if price is None else SET
        async with self._engine.begin() as conn:
            # One change at a time; readers go on.
            await conn.execute(sa.text("LOCK TABLE model_price IN SHARE ROW EXCLUSIVE MODE"))
            names = (await conn.execute(sa.select(_P.model).where(
                _P.source == "set").distinct())).scalars().all()
            # A second name for one model would take the first one's price from its past calls.
            target = model if exactly else same_model(model, names) or model
            rows = (await conn.execute(sa.select(MODEL_PRICE).where(
                _P.source == "set", _P.model == target).order_by(_P.valid_from))).all()
            if (done := await _operation(conn, operation_id)) is not None:
                if done.kind != kind or done.snapshot.get("asked") != asked:
                    raise OperationConflictError("a change of a price had another effect")
                return _answered(done, rows)
            # Read once the lock is held: a change that was waited for is before it.
            now = (await conn.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
            refused: Refused | None = (
                "stale_revision" if seen is not None and seen != _revision(rows)
                else "no_such_price" if price is None and not rows else None)
            begins = {"ever": EVER, "now": now}[since] if isinstance(since, str) else since
            snapshot: dict[str, Any] = {"asked": asked, "set_as": target}
            if refused is None:
                snapshot["changes"] = {target: {
                    "from": next((_told_price(row) for row in reversed(rows)
                                  if row.valid_from <= now), None),
                    "to": None if price is None else
                    {**_told_rates(price), "since": _since(begins)},
                    # What was set for later goes too, unless this has a time of its own.
                    "later": [] if isinstance(since, datetime) and price is not None else
                    [_told_price(row) for row in rows if row.valid_from > now]}}
            await record_once(conn, OperationRecord(
                operation_id, kind, OperationJournalState.COMPLETE, MappingProxyType({}),
                outcome="complete" if refused is None else "rejected", detail=refused or "",
                actor=actor, snapshot=MappingProxyType(snapshot)))
            if refused is None:
                await _store(conn, target, price, since, begins, operation_id)
            done = await _operation(conn, operation_id)
        return _answered(done, rows)

    async def price_operation(self, operation_id: str) -> PriceOperation | None:
        async with self._engine.connect() as conn:
            done = await _operation(conn, operation_id)
        return None if done is None else _became(done)


async def _store(
    conn: AsyncConnection, target: str, price: Price | None, since: When, begins: datetime,
    operation_id: str,
) -> None:
    ours = sa.and_(_P.source == "set", _P.model == target)
    if price is None or since == "ever":
        await conn.execute(sa.delete(MODEL_PRICE).where(ours))
    elif since == "now":
        await conn.execute(sa.delete(MODEL_PRICE).where(ours, _P.valid_from >= begins))
    if price is not None:
        columns = {**price_columns(price), "model": target, "operation_id": operation_id}
        await conn.execute(pg_insert(MODEL_PRICE).values(
            source="set", valid_from=begins, **columns,
        ).on_conflict_do_update(
            index_elements=[_P.model, _P.source, _P.valid_from], set_=columns))


async def _operation(conn: AsyncConnection, operation_id: str) -> Any:
    return (await conn.execute(sa.select(
        _O.kind, _O.snapshot, _O.detail, _O.created_at,
    ).where(_O.operation_id == operation_id, _O.kind.in_((SET, UNSET))))).one_or_none()


def _became(done: Any) -> PriceOperation:
    return PriceOperation(done.kind, done.snapshot["asked"]["model"], done.snapshot["set_as"],
                          done.detail or None, done.created_at)


def _answered(done: Any, rows: Collection[Any]) -> PriceOperation:
    became = _became(done)
    return replace(became, revision=_revision(rows)
                   if became.refused == "stale_revision" else None)


def _told(
    name: str, own: Mapping[str, Sequence[Any]], listed: Mapping[str, Price], now: datetime,
) -> ModelPrices:
    set_as = same_model(name, own.keys()) or name
    rows = own.get(set_as, ())
    makers = listed.get(same_model(name, listed.keys()) or "")
    ours = next((price_of(row) for row in reversed(rows) if row.valid_from <= now), None)
    return ModelPrices(
        name, set_as, tuple(OwnPrice(
            price_of(row), None if row.valid_from <= EVER else row.valid_from, row.by, row.set_at,
        ) for row in reversed(rows)),
        makers, ours or makers, ours is None and makers is not None, _revision(rows))


def _revision(rows: Collection[Any]) -> str:
    """Another one once anything that is set for the model changed."""
    told = [[row.model, _told_price(row), row.operation_id] for row in rows]
    return hashlib.sha256(json.dumps(told).encode()).hexdigest()[:32]


def _since(begins: datetime) -> str | None:
    return None if begins <= EVER else begins.astimezone(UTC).isoformat()


def _told_price(row: Any) -> dict[str, str | None]:
    return {**_told_rates(price_of(row)), "since": _since(row.valid_from)}


def _told_rates(price: Price) -> dict[str, str]:
    return {"currency": price.currency, "input": plain(price.input),
            "cached": plain(price.cached), "output": plain(price.output)}


def plain(amount: Decimal) -> str:
    """A number as people write it."""
    return format(amount.normalize(), "f")


def price_columns(price: Price) -> dict[str, Any]:
    return {"model": price.model, "currency": price.currency, "input_per_million": price.input,
            "cached_per_million": price.cached, "output_per_million": price.output}


def price_of(row: Any) -> Price:
    return Price(row.model, row.currency, row.input_per_million, row.cached_per_million,
                 row.output_per_million)
