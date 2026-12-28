"""Cap pytest workers and local run size; run timing contracts without competing workers."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import uuid
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

pytest_plugins = ["scripts.pytest_cost", "scripts.pytest_order", "scripts.pytest_running"]

# Two by default; a dedicated CI runner raises it to its own vCPUs.
MAX_WORKERS = int(os.environ.get("NORA_TEST_MAX_WORKERS", "2"))
#: A wider run belongs to hosted CI, which selects and shards it.
MAX_LOCAL_TESTS = 200
LARGE_RUN_ENV = "NORA_TEST_LARGE_RUN"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
_REPLAY_ENV = "_NORA_PYTEST_REPLAY"
_ORDER = pytest.StashKey[int]()
_REPLAY = pytest.StashKey[Path]()
_LOST = pytest.StashKey[bool]()
TIMING_TESTS = (
    "tests/integration/test_latency.py",
    "tests/unit/test_engagement_pipeline.py",
    "tests/integration/test_bridge_queue_telemetry.py",
    "tests/infra/test_register_stored_rows.py",
    "tests/infra/test_proactive_pass.py",
    "tests/infra/test_wake_pass.py",
    "tests/integration/subject/test_autonomous_journey_sdk.py",
    "tests/integration/test_managed_circle_cost.py",
    "tests/infra/test_room_busy.py",
    "tests/test_main.py",
)


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session: pytest.Session) -> None:
    config = session.config
    replay = os.environ.pop(_REPLAY_ENV, None)
    if replay:
        config.stash[_REPLAY] = Path(replay)
    if config.option.collectonly or hasattr(config, "workerinput"):
        return
    tx = getattr(config.option, "tx", []) or []
    if len(tx) > MAX_WORKERS or any(spec != "popen" for spec in tx):
        raise pytest.UsageError(f"Nora test jobs allow at most {MAX_WORKERS} local workers")
    if tx:
        ignored = [Path(path).resolve() for path in (config.option.ignore or [])]
        _, serial = partition(config.args)
        if any(
            not any(file == path or path in file.parents for path in ignored)
            for file in (Path(target.split("::", 1)[0]).resolve() for target in serial)
        ):
            raise pytest.UsageError(
                "Timing contracts require a serial phase; use python -m scripts.pytest_gate"
            )


def _refuse_a_large_local_run(count: int) -> None:
    if count > MAX_LOCAL_TESTS and not (os.environ.get("CI") or os.environ.get(LARGE_RUN_ENV)):
        raise pytest.UsageError(
            f"{count} tests selected; a local run stops at {MAX_LOCAL_TESTS}. Name the tests "
            "you touched and let the pull request's Affected run take the rest, or set "
            f"{LARGE_RUN_ENV}=1 when this run has to be local."
        )


def pytest_collection_finish(session: pytest.Session) -> None:
    config = session.config
    if not config.option.collectonly and not hasattr(config, "workerinput"):
        _refuse_a_large_local_run(len(session.items))


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_node_collection_finished(ids: Sequence[str]) -> None:
    _refuse_a_large_local_run(len(ids))


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any, error: object | None) -> None:
    if error:
        node.config.stash[_LOST] = True


@pytest.hookimpl(optionalhook=True)
def pytest_handlecrashitem(report: pytest.TestReport) -> None:
    print(f"\n{report.longrepr}", flush=True)  # What ends the run later can hide the summary.


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session: pytest.Session) -> None:
    # One lost before it was given a test fails none, and those it would have run are left out.
    if session.config.stash.get(_LOST, False) and session.exitstatus in (0, 5):
        session.exitstatus = pytest.ExitCode.INTERNAL_ERROR


@pytest.hookimpl(tryfirst=True, wrapper=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item],
) -> Iterator[None]:
    yield
    replay = config.stash.get(_REPLAY, None)
    if replay is None:
        return
    by_target: dict[str, list[pytest.Item]] = {}
    for item in items:
        by_target.setdefault(item.nodeid, []).append(item)
        by_target.setdefault(item.nodeid.partition("::")[0], []).append(item)
    targets = replay.read_text().splitlines()
    missing = [target for target in targets if target not in by_target]
    if missing:
        raise pytest.UsageError(f"Named selection did not collect {missing!r}")
    items[:] = list(dict.fromkeys(item for target in targets for item in by_target[target]))


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_protocol(item: pytest.Item) -> None:
    # The worker adds these before its reports (including setup failures) cross xdist.
    if not item.config.option.xmlpath:
        return
    worker = getattr(item.config, "workerinput", {}).get("workerid", "serial")
    order = item.config.stash.get(_ORDER, 0) + 1
    item.config.stash[_ORDER] = order
    item.user_properties.extend([
        ("nora_node", item.nodeid),
        ("nora_worker", worker),
        ("nora_worker_order", str(order)),
    ])


def partition(
    targets: Sequence[str], *, project: Path | None = None,
) -> tuple[list[str], list[str]]:
    """Keep selectors intact, moving only the selected timing files/nodes to serial."""
    serial: list[str] = []
    parallel: list[str] = []
    root = project or PROJECT_ROOT
    cwd = project or Path.cwd()
    timing = {(root / path).resolve(): path for path in TIMING_TESTS}
    for target in targets:
        path = (cwd / target.split("::", 1)[0]).resolve()
        if path in timing:
            serial.append(target)
        else:
            parallel.append(target)
            if path.is_dir():
                serial.extend(
                    str(file) for file in timing if path in file.parents and file.is_file()
                )
    if not targets:
        serial.extend(str(file) for file in timing)
    return parallel, list(dict.fromkeys(serial))


def phases(targets: Sequence[str], workers: int) -> list[list[str]]:
    parallel, serial = partition(targets)
    commands = []
    if parallel or not targets:
        commands.append([
            sys.executable, "-m", "pytest", "-q", "-n", str(workers), "--dist", "loadfile",
            # A replacement is given the test that ended the first, and can wait for ever.
            "--max-worker-restart=0",
            *(f"--ignore={PROJECT_ROOT / path}" for path in TIMING_TESTS),
            *(parallel or [str(PROJECT_ROOT / "tests")]),
        ])
    if serial:
        commands.append([sys.executable, "-m", "pytest", "-q", *serial])
    return commands


def _run(command: list[str], env: dict[str, str], *, group: bool = False) -> int:
    with subprocess.Popen(  # noqa: S603 — fixed local command argv
        command, env=env, start_new_session=group,
    ) as process:
        def send(sig: int) -> None:
            try:
                if group:
                    os.killpg(process.pid, sig)
                else:
                    process.send_signal(sig)
            except ProcessLookupError:
                pass

        try:
            return process.wait()
        except KeyboardInterrupt:
            send(signal.SIGINT)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                send(signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    send(signal.SIGKILL)
                    process.wait()
            return 130


def main(argv: Sequence[str] | None = None) -> int:
    from scripts import pytest_cost

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, choices=range(MAX_WORKERS + 1), default=MAX_WORKERS)
    parser.add_argument("--junit-dir", type=Path)
    parser.add_argument(
        "--fast-class", type=Path, help="filter by exact IDs from a fast-class record",
    )
    parser.add_argument("--fixture-usage", type=Path)
    parser.add_argument(
        "--replay", type=Path, help="run a target manifest in order, in one process",
    )
    parser.add_argument(
        "--listed-skips", action="store_true",
        help="fail a skip whose reason scripts.listed_skips does not name",
    )
    parser.add_argument(
        "--testmon", action="store_true",
        help="record the testmon dependency map (.testmondata) in both phases",
    )
    parser.add_argument("targets", nargs="*")
    args = parser.parse_args(argv)
    if args.replay is not None and (args.targets or args.testmon):
        parser.error("--replay requires its own selection without testmon")
    if args.fast_class is not None and (args.junit_dir is None or args.replay or args.testmon):
        parser.error("--fast-class requires JUnit output without replay or testmon")
    env = dict(os.environ)
    if args.replay is None:
        commands = phases(args.targets, args.workers)
    else:
        try:
            files = list(dict.fromkeys(
                target.partition("::")[0] for target in args.replay.read_text().splitlines()
            ))
        except OSError as exc:
            parser.error(f"--replay: {exc}")
        if not files or "" in files:
            parser.error("--replay requires nonempty targets")
        env[_REPLAY_ENV] = str(args.replay.resolve())
        commands = [[sys.executable, "-m", "pytest", "-q", "-n", "0", *files]]
    try:
        original = sys.orig_argv if argv is None else [sys.executable, "-m",
                                                       "scripts.pytest_gate", *argv]
        run_id = uuid.uuid4().hex
        env[pytest_cost.RUN_ID_ENV] = run_id
        env["NORA_PYTEST_GATE_ARGV"] = json.dumps(original)
        if args.testmon:
            commands = [[*command, "-p", "scripts.testmon_monitor", "--testmon"]
                        for command in commands]
        if args.listed_skips:
            commands = [[*command, "-p", "scripts.listed_skips"] for command in commands]
        if args.fast_class is not None:
            for command in commands:
                command.extend(["-p", "scripts.ci_fast_tests",
                                f"--fast-class-record={args.fast_class.resolve()}"])
        if args.fixture_usage is not None:
            for command in commands:
                command.extend([
                    "-p", "scripts.fixture_record",
                    f"--fixture-usage-output={args.fixture_usage.resolve()}",
                ])
        before = pytest_cost.vm_snapshot()
        failed = False
        try:
            for phase, command in enumerate(commands):
                if args.junit_dir is not None:
                    command.extend([
                        "-o", "junit_family=xunit1",
                        f"--junitxml={args.junit_dir / f'phase-{phase}.xml'}",
                    ])
                print("test phase:", " ".join(command[3:]), flush=True)
                rc = _run(command, env)
                if rc == pytest.ExitCode.TESTS_FAILED:
                    failed = True
                elif rc != 0 and not (rc == 5 and len(commands) > 1 and command is commands[0]):
                    if rc == 5 and failed:
                        return int(pytest.ExitCode.TESTS_FAILED)
                    return rc if rc > 0 else 128 - rc
        finally:
            pytest_cost.attach_vm(PROJECT_ROOT, run_id, before)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
