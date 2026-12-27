"""`nora price`: the prices that the usage read tells costs by. The makers' list prices come with
each release; what is set here wins over them, and nothing at all is a price too."""

from __future__ import annotations

import argparse
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from nora.config import Config
from nora.infra.list_prices import Price
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.prices import PriceOperation, SqlPrices, When


def add_price_subcommand(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    def on_the_record(
        work: Callable[[SqlPrices, argparse.Namespace], Awaitable[int]],
    ) -> Callable[[argparse.Namespace], Awaitable[int]]:
        async def run(args: argparse.Namespace) -> int:
            engine = create_sql_engine(database_url(config(args)))
            try:
                return await work(SqlPrices(engine), args)
            finally:
                await engine.dispose()
        return run

    verbs = commands.add_parser(
        "price", help="the prices that costs are told by (operator only)",
        description="A model that a later release no longer lists keeps its last list price; set "
        "one to override it.",
    ).add_subparsers(dest="price_command", required=True)
    shown = verbs.add_parser("list", parents=[parent], help="tell every price held")
    shown.add_argument("text", nargs="?", default="", help="only models with this in their name")
    shown.set_defaults(func=on_the_record(_list))

    price = verbs.add_parser(
        "set", parents=[parent],
        help="say what a model costs, by the name that `usage` tells it under; the same time "
             "again corrects it",
    )
    price.add_argument("model")
    price.add_argument("--currency", type=_currency, required=True, help="such as USD")
    price.add_argument("--input", type=_amount, required=True, help="for a million input tokens")
    price.add_argument("--output", type=_amount, required=True, help="for a million output tokens")
    price.add_argument("--cached", type=_amount, help="for a million input tokens read from a "
                       "cache; as the other input when left out")
    price.add_argument("--from", dest="valid_from", type=_moment, required=True,
                       help="since when, such as 2026-01-01T00:00:00+08:00")
    price.set_defaults(func=on_the_record(_set))

    gone = verbs.add_parser(
        "unset", parents=[parent],
        help="take back all that was set for a model, for past calls as well")
    gone.add_argument("model")
    gone.set_defaults(func=on_the_record(_unset))


async def _list(record: SqlPrices, args: argparse.Namespace) -> int:
    for held in await record.prices():
        if args.text.lower() in held.price.model.lower():
            _tell(held.price, held.source, held.valid_from)
    return 0


async def _set(record: SqlPrices, args: argparse.Namespace) -> int:
    price = Price(args.model, args.currency, args.input,
                  args.input if args.cached is None else args.cached, args.output)
    await _change(record, args.model, price, args.valid_from)
    _tell(price, "set", args.valid_from)
    if not await record.meets_a_call(args.model):
        print("No recorded call goes by this name yet, so no cost is told by it.")
    return 0


async def _unset(record: SqlPrices, args: argparse.Namespace) -> int:
    done = await _change(record, args.model, None)
    print(f"{args.model}: {'nothing was set' if done.refused else 'taken back'}")
    return 1 if done.refused else 0


async def _change(
    record: SqlPrices, model: str, price: Price | None, since: When = "now",
) -> PriceOperation:
    """By the operator at the host, whom Nora may not know, and of the very name that is given."""
    return await record.change_price(
        model, price, since=since, operation_id=f"price:{uuid4()}", actor=None, exactly=True)


def _tell(price: Price, source: str, since: datetime) -> None:
    print(f"{price.model}: {source}, {price.currency} {price.input} in, {price.cached} cached, "
          f"{price.output} out for a million tokens from {since.isoformat()}")


def _currency(text: str) -> str:
    if len(text) != 3 or not text.isascii() or not text.isalpha():
        raise argparse.ArgumentTypeError("a currency has three letters")
    return text.upper()


def _amount(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = Decimal(-1)
    if not value.is_finite() or value < 0:
        raise argparse.ArgumentTypeError("a number that is not below 0")
    return value


def _moment(text: str) -> datetime:
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a date and time as in 2026-01-01T00:00:00Z") from None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
