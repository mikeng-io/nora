"""`nora memory revise-claims`: the reviser, run by hand over every claim that lacks a part."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

import nora.memory as memory
from nora.agent.egress import scan_reply
from nora.app.composition_lesson_check import completion_client
from nora.app.composition_models import lane
from nora.config import Config
from nora.infra.sql.engine import create_readonly_sql_engine, create_sql_engine

#: It takes little thought, whatever the reflection itself is set to.
_EFFORT = "low"
_MAX_TOKENS = 6000


def add_parser(
    commands: Any, parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    async def run(args: argparse.Namespace) -> int:
        cfg = config(args)
        return await revise_claims(
            cfg, database_url(cfg), apply=args.apply, per_minute=args.per_minute,
            limit=args.limit)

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
        "--per-minute", type=_more_than_none(float), default=12.0,
        help="at most this many model calls a minute",
    )
    revise.add_argument(
        "--limit", type=_more_than_none(int), default=5_000, help="at most this many claims")
    revise.set_defaults(func=run)


def _more_than_none(number: type[int] | type[float]) -> Callable[[str], float]:
    def read(text: str) -> float:
        value = number(text)
        if value <= 0:
            raise argparse.ArgumentTypeError("a number above 0")
        return value

    return read


async def revise_claims(
    cfg: Config, url: str, *, apply: bool, per_minute: float, limit: int,
) -> int:
    """Print how many there are, or with `apply` ask the reflection's own model, slowly, and
    store the parts. 1 when a call failed."""
    def screen(text: str) -> str | None:
        return scan_reply(text, content_checks=cfg.content_checks.enabled)

    engine = create_sql_engine(url) if apply else create_readonly_sql_engine(url)
    asked, close = None, None
    try:
        if apply:
            wiring = lane(cfg)
            connection = wiring.model_client_for("dreamer")
            close = getattr(connection, "close", None)
            asked = completion_client(
                connection, model=wiring.route_model("dreamer", cfg.dreamer_model()),
                max_tokens=_MAX_TOKENS, temperature=wiring.tier.temperature,
                timeout_seconds=wiring.tier.timeout_seconds, effort=_EFFORT,
                agent_name="claim-reviser")
        report = await memory.wire.revise_claims(
            memory.wire.SqlClaimsToRevise(engine), asked, screen,
            per_minute=per_minute, limit=limit)
    finally:
        if close is not None:
            await close()
        await engine.dispose()
    for line in memory.wire.render_revision(report):
        print(line)
    return 1 if report.failed_calls else 0
