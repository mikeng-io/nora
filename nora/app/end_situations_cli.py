"""`nora memory end-situations`: give old situations that are over their end, in two steps.

The first asks the reflection's model what each tells of and writes a plan, which changes nothing.
The second applies a plan somebody looked at, or takes one back."""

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
from nora.app.operator_asking import add_steps, asking, new_files, tell
from nora.app.operator_plan import Written, beside, spread, write_change, write_private
from nora.app.revise_cli import more_than_none
from nora.config import Config
from nora.infra.sql.engine import create_sql_engine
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
        return await apply(url, policy, args.apply or args.undo, zone=cfg.cognition.zone,
                           back=args.apply is None)

    ends = commands.add_parser(
        "end-situations", parents=[parent],
        help="give old situations that are over their end: first --find, then --apply its plan",
    )
    add_steps(ends, examples=f"up to {EXAMPLES} examples", writes="ends")
    ends.add_argument("--limit", type=more_than_none(int), default=5_000,
                      help="at most this many situations")
    ends.set_defaults(func=run)


async def find(cfg: Config, url: str, plan: Path, *, per_minute: float, limit: int) -> int:
    if (examples := new_files(plan)) is None:
        return 1
    now, zone = datetime.now(UTC), cfg.cognition.zone
    async with asking(cfg, url) as (engine, model):
        found, held = await memory.wire.find_ends(
            memory.wire.SqlOpenSituations(engine), model, now, zone,
            per_minute=per_minute, limit=limit)
    texts = {(one.unit, one.id): one for one in held}
    write_private(plan, json.dumps({"made_at": now.isoformat(), "ends": [
        {"unit": end.unit, "id": end.id, "valid_to": end.valid_to.isoformat(), "why": end.why}
        for end in found.ends]}, indent=1))
    write_private(examples, "\n\n".join(
        f"{end.why}, ends {end.valid_to.astimezone(zone):%Y-%m-%d %H:%M}, recorded "
        f"{texts[(end.unit, end.id)].told_at.astimezone(zone):%Y-%m-%d}\n"
        f"{texts[(end.unit, end.id)].text}"
        for end in spread(found.ends, EXAMPLES)) + "\n")
    tell(memory.wire.render_ends(found), examples, plan)
    return 1 if found.failed_calls else 0


async def apply(
    url: str, policy: Policy, plan: Path, *, zone: ZoneInfo, back: bool,
) -> int:
    """Write each end of the plan as a revision of its situation, or with `back` one that has no
    end again. A situation that changed since it was looked at is left as it is."""
    counts: Counter[str] = Counter()
    engine = create_sql_engine(url)
    situations = memory.wire.SqlOpenSituations(engine)
    try:
        written = await Written.read(engine, beside(plan, "applied.json"))
        for row in _planned(plan):
            unit, was = row["unit"], row["id"]
            if written.stands(was) is not back:
                continue
            said = await situations.dated(
                unit, written.current(was),
                None if back else datetime.fromisoformat(row["valid_to"]))
            if said is None:
                counts["changed since, left as it is"] += 1
                continue
            written.note(unit, was, said[0], back=back)
            _, outcome = await write_change(engine, policy, unit, *said, zone=zone)
            counts[outcome] += 1
    finally:
        await engine.dispose()
    print(f"memory end-situations ({'UNDONE' if back else 'APPLIED'})")
    for outcome, count in sorted(counts.items()):
        print(f"  {count} {outcome}")
    return 1 if counts["unavailable"] else 0


def _planned(plan: Path) -> list[dict[str, str]]:
    ends: list[dict[str, str]] = json.loads(plan.read_text())["ends"]
    return ends

