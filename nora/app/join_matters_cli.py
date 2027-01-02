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
from nora.app.operator_asking import add_steps, asking, new_files, tell
from nora.app.operator_plan import beside, note_written, write_change, write_private, written_lines
from nora.config import Config
from nora.infra.sql.engine import create_sql_engine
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
        return await apply(url, policy, args.apply or args.undo, zone=cfg.cognition.zone,
                           back=args.apply is None)

    join = commands.add_parser(
        "join-matters", parents=[parent],
        help="hang open matters that are one under one of them: first --find, then --apply its "
             "plan; run it after revise-claims, which says which situations are matters",
    )
    add_steps(join, examples="every group by name", writes="links")
    join.set_defaults(func=run)


async def find(cfg: Config, url: str, plan: Path, *, per_minute: float) -> int:
    if (examples := new_files(plan)) is None:
        return 1
    now, zone = datetime.now(UTC), cfg.cognition.zone
    async with asking(cfg, url) as (engine, model):
        found = await memory.wire.find_joins(
            memory.wire.SqlMattersToJoin(engine, zone=cfg.cognition.zone), model, now, zone,
            per_minute=per_minute)
    write_private(plan, json.dumps({"made_at": now.isoformat(), "joins": [
        {"unit": group.unit, "part": part.id, "main": group.main.id}
        for group in found.groups for part in group.parts]}, indent=1))
    write_private(examples, "\n\n".join(
        "\n".join([group.main.name, *(f"  - {part.name}" for part in group.parts)])
        for group in found.groups) + "\n")
    tell(memory.wire.render_joins(found), examples, plan)
    return 1 if found.failed_calls else 0


async def apply(
    url: str, policy: Policy, plan: Path, *, zone: ZoneInfo, back: bool,
) -> int:
    """Hang each part of the plan under its matter, or with `back` take those links away again.
    A matter that changed since it was looked at is left as it is."""
    applied = beside(plan, "applied.json")
    done = written_lines(applied)
    counts: Counter[str] = Counter()
    engine = create_sql_engine(url)
    matters = memory.wire.SqlMattersToJoin(engine, zone=zone)
    try:
        hung = {link: now for unit in {row["unit"] for row in done} for link, now in (
            await matters.still_hung(unit, {row["id"] for row in done})).items()}
        if back:
            for unit, link in dict.fromkeys(
                (row["unit"], link) for row in done for link in hung.get(row["id"], ())
            ):
                _, outcome = await write_change(
                    engine, policy, unit, memory.wire.unhang(unit, link), (link,), zone=zone)
                counts[outcome] += 1
        else:
            parts = {row["part"] for row in done if row["id"] in hung}
            for row in _planned(plan):
                if row["part"] in parts:
                    continue
                unit, part, main = row["unit"], row["part"], row["main"]
                link = memory.wire.hang(unit, part, main)
                note_written(applied, {"unit": unit, "id": link.id, "part": part})
                _, outcome = await write_change(
                    engine, policy, unit, link, (part, main), zone=zone)
                counts[outcome] += 1
    finally:
        await engine.dispose()
    print(f"memory join-matters ({'UNDONE' if back else 'APPLIED'})")
    for outcome, count in sorted(counts.items()):
        print(f"  {count} {outcome}")
    return 1 if counts["unavailable"] else 0


def _planned(plan: Path) -> list[dict[str, str]]:
    joins: list[dict[str, str]] = json.loads(plan.read_text())["joins"]
    return joins
