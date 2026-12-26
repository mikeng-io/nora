"""On a hosted machine a test may only be skipped for a reason named here; any other skip fails.

A tool that is missing there would otherwise take its tests along without a word. Install it in
`scripts/ci-backend-services.sh`, or add the reason with what makes it right.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

LISTED = (
    # Has a job of its own, or a server that only its measurement starts.
    "requires the explicit released Ory Docker acceptance lane",
    "requires AGE 1.8.0/PG18 container",
    "the `go` job runs it",
    "the `whatsapp-bridge` job runs it",
    # Compares the host's own file, which is never in the repository.
    "no config.toml in this checkout",
    # One contract, two stores: the property belongs to the other one.
    "sql-only transfer measurement",
    "row decoding is a property of the SQL store only",
    "no fake record_query",
    "PostgreSQL transaction-start clock property",
    # One contract, three computers: the fake runs nothing, and the one rented on AWS lacks some
    # parts, which a test of its own holds it to.
    "it has no terminal that lasts, and says so in a test of its own",
    "the fake runs nothing",
    "it runs no command that could make a link",
    # Needs a computer rented on a real AWS account, which costs money and a sign-in.
    "NORA_TEST_CODE_INTERPRETER is unset",
)


def _refuse(report: pytest.TestReport | pytest.CollectReport) -> None:
    if not report.skipped or hasattr(report, "wasxfail"):
        return
    reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
    reason = reason.removeprefix("Skipped: ")
    if not reason.startswith(LISTED):
        report.outcome = "failed"
        report.longrepr = f"Skipped on a hosted machine: {reason}. See scripts/listed_skips.py."


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport() -> Iterator[None]:
    report = yield
    _refuse(report)
    return report


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_make_collect_report() -> Iterator[None]:
    report = yield
    _refuse(report)
    return report
