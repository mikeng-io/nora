"""Host entry point for a disposable evaluation computer."""

from __future__ import annotations

import argparse
import secrets
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from nora.domain.computer import EVAL_SCOPE_PREFIX, is_eval_computer_scope
from nora.subject.computer_manifest import ComputerManifest, computer_run_directory
from nora.subject.eval_evidence import EvidenceError
from nora.subject.sandbox import EvalLockHeldError, eval_host_lock

_WRAPPER = Path(__file__).resolve().parents[1] / "deploy/computer/nora-computer"


def new_eval_computer_scope() -> str:
    return EVAL_SCOPE_PREFIX + secrets.token_hex(12)


def computer_scope_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals computer-scope")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("up", help="provision and observe an eval computer")
    commands.add_parser("down", help="destroy an eval computer").add_argument("scope")
    args = parser.parse_args(argv)
    scope = new_eval_computer_scope() if args.action == "up" else args.scope
    if not is_eval_computer_scope(scope):
        parser.error("expected a reserved eval scope")
    verb = "eval-up" if args.action == "up" else "destroy"
    try:
        with eval_host_lock():
            if args.action == "up":
                ComputerManifest.create(scope)
            try:
                result = subprocess.run(  # noqa: S603 — fixed wrapper and validated scope
                    [str(_WRAPPER), "scope", verb, scope],
                    check=False, stdout=subprocess.DEVNULL,
                )
            except OSError:
                if args.action == "up":
                    ComputerManifest.discard(scope)
                raise
            if args.action == "down" and result.returncode == 0:
                ComputerManifest.discard(scope)
            elif args.action == "up" and result.returncode:
                reservation = computer_run_directory(scope).parents[1] / "eval-scope"
                if not reservation.exists() or reservation.read_text().strip() != scope:
                    ComputerManifest.discard(scope)
    except (OSError, EvalLockHeldError, EvidenceError):
        print("eval computer host operation is unavailable", file=sys.stderr)
        return 2
    if result.returncode:
        print(f"eval computer {args.action} failed for {scope}", file=sys.stderr)
    elif args.action == "up":
        print(scope)
    return result.returncode
