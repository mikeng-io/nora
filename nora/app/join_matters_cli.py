"""`nora memory join-matters`: hang open matters that are one under one of them, in two steps.

The first asks the reflection's model which are one matter and writes a plan, which changes
nothing. The second applies a plan somebody looked at, or takes one back."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import nora.memory as memory
from nora.app.composition_lesson_check import reviser_client
from nora.app.composition_models import lane
from nora.app.operator_plan import beside, note_written, write_change, write_private, written_lines
from nora.app.revise_cli import more_than_none
from nora.config import Config
from nora.infra.sql.engine import create_readonly_sql_engine, create_sql_engine
from nora.policy import Policy, load_policy


def add_parser(
    commands: Any, parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    async def run(args: argparse.Namespace) -> int:
        cfg = config(args)
        url = database_url(cfg)
        if args.find:
            return await find(cfg, url, args.find, per_minute=args.per_minute)
        policy = load_policy(cfg.policy_file)
        return await apply(url, policy, args.apply or args.undo, back=args.apply is None)

    join = commands.add_parser(
        "join-matters", parents=[parent],
        help="hang open matters that are one under one of them: first --find, then --apply its "
             "plan; run it after revise-claims, which says which situations are matters",
    )
    step = join.add_mutually_exclusive_group(required=True)
    step.add_argument(
        "--find", type=Path, metavar="PLAN",
        help="ask the reflection's model, print counts, and write a new plan here with every "
             "group by name beside it; the memory is not changed",
    )
    step.add_argument("--apply", type=Path, metavar="PLAN", help="write the links of this plan")
    step.add_argument("--undo", type=Path, metavar="PLAN", help="take back what --apply wrote")
    join.add_argument("--per-minute", type=more_than_none(float), default=12.0,
                      help="at most this many model calls a minute")
    join.set_defaults(func=run)


async def find(cfg: Config, url: str, plan: Path, *, per_minute: float) -> int:
    examples = beside(plan, "examples.txt")
    for path in (plan, examples):
        if path.exists():
            print(f"{path} is there already; name a new plan")
            return 1
    now, zone = datetime.now(UTC), ZoneInfo(cfg.cognition.timezone)
    wiring, engine = lane(cfg), create_readonly_sql_engine(url)
    connection = wiring.model_client_for("dreamer")
    try:
        found = await memory.wire.find_joins(
            memory.wire.SqlMattersToJoin(engine),
            reviser_client(
                cfg, connection, model=wiring.route_model("dreamer", cfg.dreamer_model()),
                temperature=wiring.tier.temperature, timeout_seconds=wiring.tier.timeout_seconds),
            now, zone, per_minute=per_minute)
    finally:
        if (close := getattr(connection, "close", None)) is not None:
            await close()
        await engine.dispose()
    write_private(plan, json.dumps({"made_at": now.isoformat(), "joins": [
        {"unit": group.unit, "part": part.id, "main": group.main.id}
        for group in found.groups for part in group.parts]}, indent=1))
    write_private(examples, "\n\n".join(
        "\n".join([group.main.name, *(f"  - {part.name}" for part in group.parts)])
        for group in found.groups) + "\n")
    for line in memory.wire.render_joins(found):
        print(line)
    print(f"look at {examples}, then re-run with --apply {plan}")
    return 1 if found.failed_calls else 0


async def apply(url: str, policy: Policy, plan: Path, *, back: bool) -> int:
    """Hang each part of the plan under its matter, or with `back` take those links away again.
    A matter that changed since it was looked at is left as it is."""
    applied = beside(plan, "applied.json")
    done = written_lines(applied)
    counts: Counter[str] = Counter()
    engine = create_sql_engine(url)
    try:
        if back:
            for row in done:
                _, outcome = await write_change(
                    engine, policy, row["unit"], memory.wire.unhang(row["unit"], row["id"]),
                    (row["id"],))
                counts[outcome] += 1
        else:
            parts = {row["part"] for row in done}
            for row in _planned(plan):
                if row["part"] in parts:
                    continue
                unit, part, main = row["unit"], row["part"], row["main"]
                new, outcome = await write_change(
                    engine, policy, unit, memory.wire.hang(unit, part, main), (part, main))
                counts[outcome] += 1
                if new is not None:
                    note_written(applied, {"unit": unit, "id": new, "part": part})
    finally:
        await engine.dispose()
    print(f"memory join-matters ({'UNDONE' if back else 'APPLIED'})")
    for outcome, count in sorted(counts.items()):
        print(f"  {count} {outcome}")
    return 1 if counts["unavailable"] else 0


def _planned(plan: Path) -> list[dict[str, str]]:
    joins: list[dict[str, str]] = json.loads(plan.read_text())["joins"]
    return joins
