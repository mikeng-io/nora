"""`nora memory revise-claims`: the reviser, run by hand over every claim that lacks a part."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any

import nora.memory as memory
from nora.agent.egress import scan_reply
from nora.app.composition_lesson_check import reviser_client
from nora.app.composition_models import lane
from nora.app.usage import operator_usage
from nora.config import Config
from nora.domain.time_text import HER_ZONE
from nora.infra.sql.engine import create_readonly_sql_engine, create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.written_language import SqlWrittenLanguage


def add_parser(
    commands: Any, parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    async def run(args: argparse.Namespace) -> int:
        cfg = config(args)
        return await revise_claims(
            cfg, database_url(cfg), apply=args.apply, per_minute=args.per_minute,
            limit=args.limit, parallel=args.parallel)

    revise = commands.add_parser(
        "revise-claims", parents=[parent],
        help="give claims the title, summary and attribute they lack (a dry run that prints counts "
             "unless --apply); run again to go on",
    )
    revise.add_argument(
        "--apply", action="store_true",
        help="ask the reflection's model and write; without it nothing is asked or changed",
    )
    revise.add_argument(
        "--per-minute", type=more_than_none(float), default=12.0,
        help="at most this many model calls a minute",
    )
    revise.add_argument(
        "--parallel", type=int, choices=range(1, 5), default=1,
        help="so many calls may be under way at once",
    )
    revise.add_argument(
        "--limit", type=more_than_none(int), default=5_000, help="at most this many claims")
    revise.set_defaults(func=run)


def more_than_none(number: type[int] | type[float]) -> Callable[[str], float]:
    def read(text: str) -> float:
        value = number(text)
        if value <= 0:
            raise argparse.ArgumentTypeError("a number above 0")
        return value

    return read


def _told(report: memory.RevisionReport) -> None:
    if report.calls % 10 == 0:
        print(f"  {report.filled + report.left} of {report.found} looked at", flush=True)


async def revise_claims(
    cfg: Config, url: str, *, apply: bool, per_minute: float, limit: int, parallel: int = 1,
) -> int:
    """Print how many there are, or with `apply` ask the reflection's own model, slowly, and
    store the parts. 1 when a call failed."""
    def screen(text: str) -> str | None:
        return scan_reply(text, content_checks=cfg.content_checks.enabled)

    engine = serve_every_unit(
        create_sql_engine(url) if apply else create_readonly_sql_engine(url))
    written = SqlWrittenLanguage(engine, cfg.doctrine.language_hint)
    asked, close = None, None
    try:
        if apply:
            wiring = lane(cfg)
            connection = wiring.model_client_for("dreamer")
            close = getattr(connection, "close", None)
            asked = reviser_client(
                cfg, connection, model=wiring.route_model("dreamer", cfg.dreamer_model()),
                temperature=wiring.tier.temperature,
                timeout_seconds=wiring.tier.timeout_seconds)
        async with operator_usage(url) if apply else nullcontext():
            report = await memory.wire.revise_claims(
                memory.wire.SqlClaimsToRevise(engine), asked, screen,
                language=lambda unit, room: written(unit, room, now=datetime.now(UTC)),
                zone=HER_ZONE, per_minute=per_minute, limit=limit, parallel=parallel,
                progress=_told)
    finally:
        if close is not None:
            await close()
        await engine.dispose()
    for line in memory.wire.render_revision(report):
        print(line)
    return 1 if report.failed_calls else 0
