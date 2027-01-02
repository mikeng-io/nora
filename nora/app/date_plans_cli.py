"""`nora memory date-plans`: give the open plans that do not say it the day their words name, in two
steps, as `end_situations_cli` does with ends. A row that the operator adds with `places` gives a
plan its place as well, at the time the row says."""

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

    days = commands.add_parser(
        "date-plans", parents=[parent],
        help="give open plans the day their words name: first --find, then --apply its plan",
    )
    add_steps(days, examples=f"up to {EXAMPLES} examples", writes="days")
    days.add_argument("--limit", type=more_than_none(int), default=5_000,
                      help="at most this many plans")
    days.set_defaults(func=run)


async def find(cfg: Config, url: str, plan: Path, *, per_minute: float, limit: int) -> int:
    if (examples := new_files(plan)) is None:
        return 1
    now, zone = datetime.now(UTC), cfg.cognition.zone
    async with asking(cfg, url) as (engine, model):
        found, held = await memory.wire.find_days(
            memory.wire.SqlOpenSituations(engine), model, now, zone,
            per_minute=per_minute, limit=limit)
    texts = {(one.unit, one.id): one for one in held}
    write_private(plan, json.dumps({"made_at": now.isoformat(), "days": [{
        "unit": day.unit, "id": day.id, "valid_from": day.valid_from.isoformat(),
        "valid_to": day.valid_to.isoformat(), "part_of_day": day.part_of_day,
        # What it had, which --undo gives back.
        "had_end": had.isoformat() if (had := texts[(day.unit, day.id)].valid_to) else None,
    } for day in found.days]}, indent=1))
    write_private(examples, "\n\n".join(
        f"{day.valid_from.astimezone(zone):%Y-%m-%d} to "
        f"{day.valid_to.astimezone(zone):%Y-%m-%d %H:%M}"
        f"{', ' + day.part_of_day if day.part_of_day else ''}, recorded "
        f"{texts[(day.unit, day.id)].told_at.astimezone(zone):%Y-%m-%d}\n"
        f"{texts[(day.unit, day.id)].text}"
        for day in spread(found.days, EXAMPLES)) + "\n")
    tell(memory.wire.render_days(found), examples, plan)
    return 1 if found.failed_calls else 0


async def apply(
    url: str, policy: Policy, plan: Path, *, zone: ZoneInfo, back: bool,
) -> int:
    """Write each day of the plan as a revision of what is planned, or with `back` one as it was. A
    plan that changed since it was looked at is left as it is."""
    counts: Counter[str] = Counter()
    engine = create_sql_engine(url)
    situations = memory.wire.SqlOpenSituations(engine)
    try:
        written = await Written.read(engine, beside(plan, "applied.json"))
        for row in _planned(plan):
            unit, was = row["unit"], row["id"]
            if written.stands(was) is not back:
                continue
            when = ((_at(row.get("had_begun")), _at(row["had_end"]), row.get("had_part")) if back
                    else (_at(row["valid_from"]), _at(row["valid_to"]), row["part_of_day"]))
            said = await (
                situations.placed(unit, written.current(was), *when,
                                  () if back else memory.places_from_json(row["places"]))
                if "places" in row else situations.on_day(unit, written.current(was), *when))
            if said is None:
                counts["changed since, left as it is"] += 1
                continue
            written.note(unit, was, said[0], back=back)
            _, outcome = await write_change(engine, policy, unit, *said, zone=zone)
            counts[outcome] += 1
    finally:
        await engine.dispose()
    print(f"memory date-plans ({'UNDONE' if back else 'APPLIED'})")
    for outcome, count in sorted(counts.items()):
        print(f"  {count} {outcome}")
    return 1 if counts["unavailable"] else 0


def _planned(plan: Path) -> list[dict[str, Any]]:
    days: list[dict[str, Any]] = json.loads(plan.read_text())["days"]
    return days


def _at(time: str | None) -> datetime | None:
    return datetime.fromisoformat(time) if time else None
