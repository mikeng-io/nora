"""`nora price`: what a model costs from when, for the cost that the usage read tells."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from nora.config import Config
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.usage import SqlUsage


def add_price_subcommand(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    async def run(args: argparse.Namespace) -> int:
        engine = create_sql_engine(database_url(config(args)))
        try:
            record = SqlUsage(engine)
            await record.set_price(
                args.model, valid_from=args.valid_from, currency=args.currency,
                input_per_million=args.input, output_per_million=args.output,
                cached_per_million=args.input if args.cached is None else args.cached)
        finally:
            await engine.dispose()
        print(f"{args.model}: {args.currency} {args.input} in, {args.output} out for a million "
              f"tokens from {args.valid_from.isoformat()}")
        return 0

    price = commands.add_parser(
        "price", parents=[parent],
        help="say what a model costs, by the name it is asked under; the same time again "
             "corrects it (operator only)",
    )
    price.add_argument("model")
    price.add_argument("--currency", type=_currency, required=True, help="such as USD")
    price.add_argument("--input", type=_amount, required=True, help="for a million input tokens")
    price.add_argument("--output", type=_amount, required=True, help="for a million output tokens")
    price.add_argument("--cached", type=_amount, help="for a million input tokens read from a "
                       "cache; as the other input when left out")
    price.add_argument("--from", dest="valid_from", type=_moment, required=True,
                       help="since when, such as 2026-01-01T00:00:00+08:00")
    price.set_defaults(func=run)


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
