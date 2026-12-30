"""Acknowledgement application, verdict formatting, report emission, and trailer helpers."""

from __future__ import annotations

import os
import re
import sys

from pii import git_ops as _git_ops
from pii.git_ops import Report, trailer_acks
from pii.normalise import ACK_TRAILER, ALLOWLIST_PATH, ERROR, FAIL, PASS, Finding

# --------------------------------------------------------------------------
# Acks and output


def apply_acks(findings: list[Finding], acks: set[str]) -> set[str]:
    used = set()
    for f in findings:
        if f.ackable and f.fid and f.fid in acks and not f.state:
            f.state = "ACKED"
            used.add(f.fid)
    return used


def verdict(rep: Report) -> int:
    live = [f for f in rep.findings if not f.state]
    if any(f.status == "ERROR" for f in live):
        return ERROR
    if live:
        return FAIL
    return PASS


def emit(rep: Report, label: str, elapsed: float) -> int:
    for n in rep.notices:
        print(n, file=sys.stderr)
    code = verdict(rep)
    word = {PASS: "PASS", FAIL: "FAIL", ERROR: "ERROR"}[code]
    if rep.findings:
        for f in sorted(rep.findings, key=lambda f: (f.path, f.line, f.rule)):
            print(f.render(), file=sys.stderr)
    print(
        f"pii {label}: {word} — {rep.scanned} blob(s)/message(s), "
        f"{sum(1 for f in rep.findings if not f.state)} open finding(s), {elapsed:.2f}s",
        file=sys.stderr,
    )
    if code != PASS:
        live = [f for f in rep.findings if not f.state]
        denied = any(f.rule.startswith("denylist:") for f in live)
        errors = any(f.status == "ERROR" for f in live)
        print(
            "  Values are masked. A denylist hit is a real value: remove it; it cannot be\n"
            "  acknowledged. An ERROR means the hook could not look: fix what it names.",
            file=sys.stderr,
        )
        if not denied and not errors and label in ("staged", "message"):
            print(
                "  A shape finding is cleared by a human who has LOOKED at the value, by id:\n"
                "      NORA_PII_ACK=<id>[,<id>] git commit ...\n"
                f"  (recorded as a `{ACK_TRAILER}: <id> (human)` trailer). Never acknowledge a\n"
                "  value you have not checked; a coding agent asks its human.",
                file=sys.stderr,
            )
        print(
            f"  Declarations: {ALLOWLIST_PATH}, honoured once PUSHED, never in the change they\n"
            "  cover. See .githooks/README.md.",
            file=sys.stderr,
        )
    return code


def _gitdir() -> str:
    return _git_ops.git("rev-parse", "--git-dir").decode().strip()


def _record_used_acks(rep: Report) -> None:
    with open(os.path.join(_gitdir(), "nora-pii-acks"), "w") as fh:
        for f in sorted((f for f in rep.findings if f.state == "ACKED"), key=lambda f: f.fid):
            fh.write(f"{f.fid}\t{f.note}\n")


def _write_ack_trailers(msg_path: str, rep: Report) -> None:
    """Record every acknowledgement trailer used by this commit in the message file."""
    used = {f.fid for f in rep.findings if f.state == "ACKED"}
    side = os.path.join(_gitdir(), "nora-pii-acks")
    if os.path.exists(side):
        with open(side, encoding="utf-8") as fh:
            for line in fh:
                fid = line.split("\t", 1)[0].strip()
                if re.fullmatch(r"[0-9a-f]{12}", fid):
                    used.add(fid)
        os.remove(side)
    if not used:
        return
    with open(msg_path, encoding="utf-8", errors="surrogateescape") as fh:
        have = trailer_acks(fh.read())
    args = []
    for fid in sorted(used - have):
        args += ["--trailer", f"{ACK_TRAILER}: {fid} (human)"]
    if args:
        _git_ops.git("interpret-trailers", "--in-place", *args, msg_path)


def write_inventory(rep: Report, out: str, rev: str) -> None:
    """Counts and paths only — never a value."""
    by_rule: dict[str, int] = {}
    by_file: dict[str, dict[str, int]] = {}
    for f in rep.findings:
        by_rule[f.rule] = by_rule.get(f.rule, 0) + 1
        by_file.setdefault(f.path, {})
        by_file[f.path][f.rule] = by_file[f.path].get(f.rule, 0) + 1
    with open(out, "w") as fh:
        fh.write(f"# pii residue inventory of {rev} — counts and paths only, never values\n")
        fh.write(f"# files with findings: {len(by_file)}; findings: {len(rep.findings)}\n\n")
        fh.write("## per rule\n")
        for r, n in sorted(by_rule.items(), key=lambda x: -x[1]):
            fh.write(f"{r}\t{n}\n")
        fh.write("\n## per file (total, then per rule)\n")
        for p, rules in sorted(by_file.items(), key=lambda x: -sum(x[1].values())):
            fh.write(
                f"{sum(rules.values())}\t{p}\t"
                + ", ".join(f"{r}={n}" for r, n in sorted(rules.items()))
                + "\n"
            )
