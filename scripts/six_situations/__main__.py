"""Three situations in which nobody asks Nora anything, and three questions weeks later.

`build` writes the stories, `dry` shows what the model would be given and asks no model, `live`
asks one. `README.md` beside this file says how to start each.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nora.domain.run_budget import RunBudget, active_run_budget
from nora.subject.eval_evidence import EvidenceError, RunEvidence
from nora.subject.sandbox import eval_live_slot

from .parts import PARTS
from .report import sheet, tables
from .story import Story, stories
from .turn import Condition, ask, tracer_provider
from .world import Place, build_world, exists

#: What all runs of the experiment may ask for together, and what one run may.
MOST_REQUESTS = 36
MOST_OF_A_WAKE, MOST_OF_AN_ANSWER = 9, 3
#: How far `--max-of-a-reflection` may raise the first of them.
MOST_EVER_OF_A_WAKE = 12
#: A reflection may write long; this only stops one that does not end.
MOST_OUTPUT_TOKENS = 150_000


def _database(place: Place, story: Story, *more: str) -> str:
    """A name of its own for each `--workdir`: several build on one server."""
    mine = hashlib.sha256(str(place.workdir).encode()).hexdigest()[:4]
    return re.sub(r"\W", "_", "_".join(("six", story.id, *more, mine)))


def _kept(place: Place, story: str, after: str = "") -> Path:
    name = "_after_".join(filter(None, (story, after)))
    return place.workdir / f"six_{name.replace('-', '_')}.json"


def _conditions(story: Story) -> tuple[Condition, ...]:
    return ("now", "given") if story.question else ("wake",)


async def build(place: Place, chosen: list[Story], after: str) -> None:
    for story in chosen:
        started, base = time.monotonic(), None
        if story.continues:
            base = await _world(place, story.continues) if not after else json.loads((
                place.workdir / after / f"{story.continues}-wake.report.json"
            ).read_text(encoding="utf-8")).get("kept")
            if base is None:
                raise SystemExit(f"the run {after} did not keep its world: run it with --keep")
        database = _database(place, story, *((after,) if base and after else ()))
        world = await build_world(place, story, database, base)
        _kept(place, story.id, after if base else "").write_text(
            json.dumps({"database": database, **world}, indent=1), encoding="utf-8")
        print(f"{story.id}: {world['counts']} up to {world['at']}, "
              f"in {time.monotonic() - started:.0f} s", flush=True)


async def _world(place: Place, story: str, after: str = "") -> dict[str, Any]:
    kept = _kept(place, story, after)
    world = json.loads(kept.read_text(encoding="utf-8")) if kept.exists() else None
    if world is None or not await exists(place, world["database"]):
        raise SystemExit(f"{story} is not built: run `build` first, with the same --workdir")
    return world


@dataclass
class Runs:
    """The runs one after another, each with a budget of its own out of one for all."""

    place: Place
    out: Path
    evidence: RunEvidence
    live: bool
    left: int
    of_a_wake: int = MOST_OF_A_WAKE
    left_out: tuple[str, ...] = ()
    keeps: bool = False
    after: str = ""
    retells: bool = True

    async def one(self, story: Story, condition: Condition) -> bool:
        """Whether another run may follow: not after a refusal or a fault of the model's side."""
        cap = min(self.left, self.of_a_wake if condition == "wake" else MOST_OF_AN_ANSWER)
        if cap < 1:
            print(f"{story.id} {condition}: not run, no request is left", flush=True)
            return False
        budget = RunBudget(max_requests=cap, max_output_tokens=MOST_OUTPUT_TOKENS)
        token = active_run_budget.set(budget)
        try:
            world = await _world(self.place, story.id, self.after if story.continues else "")
            kept_as = _database(self.place, story, "after", self.out.name) if (
                self.keeps and condition == "wake") else ""
            report = await ask(self.place, story, condition, world, self.evidence, self.out,
                               live=self.live, left_out=self.left_out, kept_as=kept_as,
                               retells=self.retells)
        finally:
            active_run_budget.reset(token)
            if self.live:
                self.left -= budget.requests
        print(f"{story.id} {condition}: {report['outcome']}, {budget.requests} requests, "
              f"{budget.input_tokens} tokens in, {budget.output_tokens} out, "
              f"{report['seconds']} s", flush=True)
        # Its own cap ends one run; anything else that closed the budget ends them all.
        if budget.spent is not None and not budget.spent.startswith("run budget: model requests"):
            print(f"stopped: {budget.spent}", flush=True)
            return False
        return True


async def _run(runs: Runs, chosen: list[Story]) -> None:
    for story in chosen:
        for condition in _conditions(story):
            if not await runs.one(story, condition):
                return


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m scripts.six_situations",
                                     description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("do", choices=("build", "dry", "live", "table", "sheet"))
    parser.add_argument("--workdir", type=Path, required=True, help="kept between the steps")
    parser.add_argument("--only", nargs="*", default=(), help="stories by name; all of them")
    parser.add_argument("--config", type=Path, help="the config.toml `evals subject-config` made")
    parser.add_argument("--max-requests", type=int, default=0, help="for live: the cap for all")
    parser.add_argument("--max-of-a-reflection", type=int, default=MOST_OF_A_WAKE,
                        choices=range(1, MOST_EVER_OF_A_WAKE + 1), metavar="N",
                        help=f"for live: up to {MOST_EVER_OF_A_WAKE}")
    parser.add_argument("--situations", type=Path,
                        help="another file of situations, in place of this one and the questions")
    parser.add_argument("--prompt", type=Path,
                        help="for dry and live: another passes/wake.md, or a whole directory")
    parser.add_argument("--without", nargs="*", default=(), choices=PARTS,
                        help="parts of an event's story to leave out, where Nora has one")
    parser.add_argument("--no-retelling", action="store_true",
                        help="refuse a new note that only says what a talk or an evening tells")
    parser.add_argument("--keep", action="store_true",
                        help="keep each reflection's world as Nora left it")
    parser.add_argument("--after", default="", metavar="RUN",
                        help="the second moments go on from the world that this run kept")
    parser.add_argument("--run", default="", help="what the results are kept under")
    return parser.parse_args()


def main() -> None:
    args = _arguments()
    args.workdir.mkdir(parents=True, exist_ok=True)
    out = args.workdir / (args.run or ("live" if args.do in ("live", "sheet") else "dry"))
    chosen = stories(tuple(args.only), args.situations)
    if args.do in ("table", "sheet"):
        print(tables(out) if args.do == "table" else sheet(out, chosen))
        return
    try:
        place = Place(os.environ["SIX_SITUATIONS_POSTGRES"], os.environ["SIX_SITUATIONS_EMBEDDER"],
                      args.workdir.resolve(), args.config, args.prompt)
    except KeyError as missing:
        raise SystemExit(f"set {missing}") from None
    if args.do == "build":
        asyncio.run(build(place, chosen, args.after))
        return
    live = args.do == "live"
    if live and not 0 < args.max_requests <= MOST_REQUESTS:
        raise SystemExit(f"say --max-requests, from 1 to {MOST_REQUESTS}")
    if out.exists():
        raise SystemExit(f"{out} holds a run already: name this one with --run")
    private = args.workdir / "evidence"
    private.mkdir(mode=0o700, exist_ok=True)
    with eval_live_slot() as lock:
        evidence = RunEvidence(run_id=f"six-situations-{out.name}", lock_fd=lock,
                               metadata={"mode": args.do}, private_root=private)
        runs = Runs(place, out, evidence, live, args.max_requests if live else MOST_REQUESTS,
                    args.max_of_a_reflection, tuple(args.without), args.keep,
                    args.after, not args.no_retelling)
        try:
            with evidence.capture(tracer_provider()):
                asyncio.run(_run(runs, chosen))
        except EvidenceError as incomplete:
            print(f"the record of this run is incomplete: {incomplete}", flush=True)
    print(tables(out))


if __name__ == "__main__":
    main()
