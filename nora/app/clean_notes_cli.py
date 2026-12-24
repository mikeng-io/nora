"""`nora memory clean-notes`: take the header off notes that begin with one their writer copied
from what she read. No model is asked. First a plan, which changes nothing, then its writes."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import nora.memory as memory
from nora.app.operator_plan import beside, note_written, write_private, written_lines
from nora.config import Config
from nora.infra.sql.engine import create_readonly_sql_engine, create_sql_engine


def add_parser(
    commands: Any, parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    async def run(args: argparse.Namespace) -> int:
        url = database_url(config(args))
        if args.find:
            return await find(url, args.find)
        return await apply(url, args.apply or args.undo, back=args.apply is None)

    clean = commands.add_parser(
        "clean-notes", parents=[parent],
        help="take a copied header, such as \"Do not share. Room ...\", off the start of notes: "
             "first --find, then --apply its plan",
    )
    step = clean.add_mutually_exclusive_group(required=True)
    step.add_argument(
        "--find", type=Path, metavar="PLAN",
        help="print counts, and write a new plan here with each note before and after; the memory "
             "is not changed",
    )
    step.add_argument("--apply", type=Path, metavar="PLAN", help="write the notes of this plan")
    step.add_argument("--undo", type=Path, metavar="PLAN", help="take back what --apply wrote")
    clean.set_defaults(func=run)


def _is_there(plan: Path) -> bool:
    if there := plan.exists():
        print(f"{plan} is there already; name a new plan")
    return there


def _planned(plan: Path) -> list[dict[str, Any]]:
    notes: list[dict[str, Any]] = json.loads(plan.read_text())["notes"]
    return notes


async def find(url: str, plan: Path) -> int:
    if _is_there(plan):
        return 1
    engine = create_readonly_sql_engine(url)
    try:
        notes = await memory.wire.SqlHeadedNotes(engine).headed()
    finally:
        await engine.dispose()
    write_private(plan, json.dumps({"made_at": datetime.now(UTC).isoformat(), "notes": [
        {"kind": one.kind, "unit": one.unit, "id": one.id, "had": dict(one.had),
         "cleaned": dict(one.cleaned)} for one in notes]}, indent=1, ensure_ascii=False))
    print("memory clean-notes (dry run: nothing written to the memory)")
    for kind, count in sorted(Counter(one.kind for one in notes).items()):
        print(f"  {count} {kind}(s) begin with a copied header")
    print(f"  {len(notes)} in all")
    print(f"look at {plan}, then re-run with --apply {plan}")
    return 0


async def apply(url: str, plan: Path, *, back: bool) -> int:
    """Write each note of the plan over what it was, or with `back` what it was over that. One
    that says something else by now is left as it is."""
    applied = beside(plan, "applied.json")
    done = {row["id"] for row in written_lines(applied)}
    planned = _planned(plan)
    counts: Counter[str] = Counter()
    engine = create_sql_engine(url)
    try:
        notes = memory.wire.SqlHeadedNotes(engine)
        for one in planned:
            if (one["id"] in done) is not back:
                continue
            was, words = (one["cleaned"], one["had"]) if back else (one["had"], one["cleaned"])
            if await notes.put(one["kind"], one["unit"], one["id"], was, words):
                counts["written"] += 1
                if not back:
                    note_written(applied, {"unit": one["unit"], "id": one["id"]})
            else:
                counts["changed since, left as it is"] += 1
    finally:
        await engine.dispose()
    print(f"memory clean-notes ({'UNDONE' if back else 'APPLIED'})")
    for outcome, count in sorted(counts.items()):
        print(f"  {count} {outcome}")
    return 0
