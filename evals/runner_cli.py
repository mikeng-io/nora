"""`python -m evals run`: select cases and refuse unless an approved run plan binds the run."""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Sequence
from pathlib import Path

from evals.approvals import ApprovalError, require_approval
from evals.case import load_suites, refuse_ambiguous_selector

_CORPORA = Path(__file__).with_name("corpora")


def _refuse(message: str) -> int:
    print(f"refusing to run: {message}", file=sys.stderr)
    return 2


def run_main(argv: Sequence[str]) -> int:
    """Validate the selector, then require a run plan an operator approved by its digest.

    There is no flag that skips the plan or its approval.
    """
    parser = argparse.ArgumentParser(prog="python -m evals run")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--case")
    selection.add_argument("--suite")
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args(argv)
    if args.suite is not None:
        try:
            refuse_ambiguous_selector(
                args.suite, {path.stem for path in _CORPORA.glob("*.yaml")}, load_suites())
        except ValueError as exc:
            parser.error(str(exc))
    if args.plan is None:
        return _refuse("a run plan and an operator approval of it are required")
    try:
        digest = hashlib.sha256(args.plan.read_bytes()).hexdigest()
        require_approval("plan", digest)
    except (OSError, ApprovalError) as exc:
        return _refuse(f"the run plan is not approved ({type(exc).__name__})")
    return _refuse("executing an approved run plan belongs to the run-plan stage")
