"""`python -m evals reflection-score rows`: export a finished replay's rows for the scorer.

Reads the sandbox clone through the graph reader, never the source, and writes
`reflection-rows.jsonl` into the private run directory (0600, never inside a checkout).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

from evals.approvals import ApprovalError, require_approval
from evals.plan import Plan, config_option, source_option
from evals.reflection_replay import RECEIPT, PrivateRun, ReflectionReceipt
from evals.reflection_score import ROWS
from nora.app.cli import CliError, _config
from nora.app.composition_wake_history import row_reader
from nora.subject.reflection_rows import RowsUnavailableError, export_rows
from nora.subject.reflection_sandbox import require_disposable_clone

Reader = Any


def rows_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m evals reflection-score rows")
    parser.add_argument("plan", type=Path)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--clone-url", required=True, help="the replay's disposable sandbox")
    source_option(parser)
    config_option(parser)
    return parser


async def export(args: argparse.Namespace, reader: Reader, approvals_path: Path | None) -> int:
    data = args.plan.read_bytes()
    require_approval("plan", hashlib.sha256(data).hexdigest(), path=approvals_path)
    plan = Plan.read(data)
    if plan.reflection is None:
        raise ValueError("not a reflection plan")
    run = PrivateRun(args.run_dir)
    stored = run.read(RECEIPT)
    receipt = None if stored is None else ReflectionReceipt.read(stored)
    if receipt is None or receipt.plan_digest != hashlib.sha256(plan.canonical()).hexdigest():
        raise ValueError("the run directory holds no receipt for this plan")
    async with reader(args) as (engine, graph, lineage):
        async with engine.connect() as conn:
            await require_disposable_clone(
                conn, source_database=make_url(args.source_url).database or "")
        lines = await export_rows(
            engine, plan.reflection.unit, graph, lineage, at=datetime.now(UTC),
            shown={wake.pass_id: wake.shown for wake in receipt.wakes})
    run.write(ROWS, "".join(json.dumps(line, sort_keys=True) + "\n" for line in lines).encode())
    print(f"rows: {len(lines) - 1} lines in {run.path / ROWS}")
    return 0


def live_reader(args: argparse.Namespace) -> AbstractAsyncContextManager[Any]:
    return row_reader(_config(argparse.Namespace(config=args.config)), args.clone_url)


def reflection_rows_main(
    argv: Sequence[str], *, reader: Reader = live_reader, approvals_path: Path | None = None,
) -> int:
    args = rows_parser().parse_args(argv)
    try:
        return asyncio.run(export(args, reader, approvals_path))
    except (OSError, KeyError):
        message = "required inputs are malformed or unavailable"
    except (ValueError, ApprovalError, CliError, RowsUnavailableError) as exc:
        message = str(exc)
    print(f"export refused: {message}", file=sys.stderr)
    return 2
