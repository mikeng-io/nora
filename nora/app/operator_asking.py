"""The first step of a change made in two: the reflection's model is asked about what the memory
holds, and what it finds is put down as a plan for somebody to look at."""

from __future__ import annotations

import argparse
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.composition_lesson_check import reviser_client
from nora.app.composition_models import lane
from nora.app.operator_plan import beside
from nora.app.revise_cli import more_than_none
from nora.app.usage import operator_usage
from nora.config import Config
from nora.infra.sql.engine import create_readonly_sql_engine


def add_steps(parser: argparse.ArgumentParser, *, examples: str, writes: str) -> None:
    """--find, --apply and --undo, and how fast the model is asked."""
    step = parser.add_mutually_exclusive_group(required=True)
    step.add_argument(
        "--find", type=Path, metavar="PLAN",
        help="ask the reflection's model, print counts, and write a new plan here with "
             f"{examples} beside it; the memory is not changed",
    )
    step.add_argument("--apply", type=Path, metavar="PLAN", help=f"write the {writes} of this plan")
    step.add_argument("--undo", type=Path, metavar="PLAN", help="take back what --apply wrote")
    parser.add_argument("--per-minute", type=more_than_none(float), default=12.0,
                        help="at most this many model calls a minute")


def new_files(plan: Path) -> Path | None:
    """Where the examples of a new plan go; None, with a word about it, when one is there."""
    examples = beside(plan, "examples.txt")
    for path in (plan, examples):
        if path.exists():
            print(f"{path} is there already; name a new plan")
            return None
    return examples


@asynccontextmanager
async def asking(cfg: Config, url: str) -> AsyncIterator[tuple[AsyncEngine, Any]]:
    """The memory, to be read only, and the reflection's model, whose calls are recorded."""
    wiring, engine = lane(cfg), create_readonly_sql_engine(url)
    connection = wiring.model_client_for("dreamer")
    try:
        async with operator_usage(url):
            yield engine, reviser_client(
                cfg, connection, model=wiring.route_model("dreamer", cfg.dreamer_model()),
                temperature=wiring.tier.temperature,
                timeout_seconds=wiring.tier.timeout_seconds)
    finally:
        if (close := getattr(connection, "close", None)) is not None:
            await close()
        await engine.dispose()


def tell(lines: Iterable[str], examples: Path, plan: Path) -> None:
    for line in lines:
        print(line)
    print(f"look at {examples}, then re-run with --apply {plan}")
