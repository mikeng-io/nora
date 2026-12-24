"""`nora memory end-situations`: give old situations that are over their end, in two steps.

The first asks the reflection's model what each tells of and writes a plan, which changes nothing.
The second applies a plan somebody looked at, or takes one back."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncEngine

import nora.memory as memory
from nora.app.composition_lesson_check import reviser_client
from nora.app.composition_models import lane
from nora.app.operator_plan import beside, note_written, write_change, write_private, written_lines
from nora.app.revise_cli import more_than_none
from nora.config import Config
from nora.infra.sql.engine import create_readonly_sql_engine, create_sql_engine
from nora.memory import SituationEnd
from nora.policy import Policy, load_policy

EXAMPLES = 20


def add_parser(
    commands: Any, parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    async def run(args: argparse.Namespace) -> int:
        cfg = config(args)
        url = database_url(cfg)
        if args.find:
            return await find(cfg, url, args.find, per_minute=args.per_minute, limit=args.limit)
        policy = load_policy(cfg.policy_file)
        return await apply(url, policy, args.apply or args.undo, back=args.apply is None)

    ends = commands.add_parser(
        "end-situations", parents=[parent],
        help="give old situations that are over their end: first --find, then --apply its plan",
    )
    step = ends.add_mutually_exclusive_group(required=True)
    step.add_argument(
        "--find", type=Path, metavar="PLAN",
        help="ask the reflection's model, print counts, and write a new plan here with up to "
             f"{EXAMPLES} examples beside it; the memory is not changed",
    )
    step.add_argument("--apply", type=Path, metavar="PLAN", help="write the ends of this plan")
    step.add_argument("--undo", type=Path, metavar="PLAN", help="take back what --apply wrote")
    ends.add_argument("--per-minute", type=more_than_none(float), default=12.0,
                      help="at most this many model calls a minute")
    ends.add_argument("--limit", type=more_than_none(int), default=5_000,
                      help="at most this many situations")
    ends.set_defaults(func=run)


async def find(cfg: Config, url: str, plan: Path, *, per_minute: float, limit: int) -> int:
    examples = beside(plan, "examples.txt")
    for path in (plan, examples):
        if path.exists():
            print(f"{path} is there already; name a new plan")
            return 1
    now, zone = datetime.now(UTC), ZoneInfo(cfg.cognition.timezone)
    wiring, engine = lane(cfg), create_readonly_sql_engine(url)
    connection = wiring.model_client_for("dreamer")
    try:
        found, held = await memory.wire.find_ends(
            memory.wire.SqlOpenSituations(engine),
            reviser_client(
                cfg, connection, model=wiring.route_model("dreamer", cfg.dreamer_model()),
                temperature=wiring.tier.temperature, timeout_seconds=wiring.tier.timeout_seconds),
            now, zone, per_minute=per_minute, limit=limit)
    finally:
        if (close := getattr(connection, "close", None)) is not None:
            await close()
        await engine.dispose()
    texts = {(one.unit, one.id): one for one in held}
    write_private(plan, json.dumps({"made_at": now.isoformat(), "ends": [
        {"unit": end.unit, "id": end.id, "valid_to": end.valid_to.isoformat(), "why": end.why}
        for end in found.ends]}, indent=1))
    write_private(examples, "\n\n".join(
        f"{end.why}, ends {end.valid_to.astimezone(zone):%Y-%m-%d %H:%M}, recorded "
        f"{texts[(end.unit, end.id)].told_at.astimezone(zone):%Y-%m-%d}\n"
        f"{texts[(end.unit, end.id)].text}"
        for end in _spread(found.ends, EXAMPLES)) + "\n")
    for line in memory.wire.render_ends(found):
        print(line)
    print(f"look at {examples}, then re-run with --apply {plan}")
    return 1 if found.failed_calls else 0


def _spread(found: Sequence[SituationEnd], most: int) -> list[SituationEnd]:
    """Up to `most` of them from the whole length, not only the oldest."""
    step = max(1.0, len(found) / most)
    return [found[int(n * step)] for n in range(min(most, len(found)))]


async def apply(url: str, policy: Policy, plan: Path, *, back: bool) -> int:
    """Write each end of the plan as a revision of its situation, or with `back` one that has no
    end again. A situation that changed since it was looked at is left as it is."""
    applied = beside(plan, "applied.json")
    done = {row["was"] for row in written_lines(applied)}
    todo: list[tuple[str, str, datetime | None]] = [
        (row["unit"], row["id"], None) for row in written_lines(applied)
    ] if back else [
        (row["unit"], row["id"], datetime.fromisoformat(row["valid_to"]))
        for row in _planned(plan) if row["id"] not in done]
    counts: Counter[str] = Counter()
    engine = create_sql_engine(url)
    try:
        for unit, claim_id, valid_to in todo:
            new, outcome = await _date(engine, policy, unit, claim_id, valid_to)
            counts[outcome] += 1
            if new is not None and not back:
                note_written(applied, {"unit": unit, "id": new, "was": claim_id})
    finally:
        await engine.dispose()
    print(f"memory end-situations ({'UNDONE' if back else 'APPLIED'})")
    for outcome, count in sorted(counts.items()):
        print(f"  {count} {outcome}")
    return 1 if counts["unavailable"] else 0


def _planned(plan: Path) -> list[dict[str, str]]:
    ends: list[dict[str, str]] = json.loads(plan.read_text())["ends"]
    return ends


async def _date(
    engine: AsyncEngine, policy: Policy, unit: str, claim_id: str, valid_to: datetime | None,
) -> tuple[str | None, str]:
    said = await memory.wire.SqlOpenSituations(engine).dated(unit, claim_id, valid_to)
    if said is None:
        return None, "changed since, left as it is"
    revision, shown = said
    return await write_change(engine, policy, unit, revision, shown)
