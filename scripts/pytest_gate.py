"""Bound local pytest jobs and run timing contracts without competing workers."""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import IO, Any

import pytest

pytest_plugins = ["scripts.pytest_cost"]

# Two on a shared developer host; a dedicated CI runner raises it to its own vCPUs.
MAX_WORKERS = int(os.environ.get("NORA_TEST_MAX_WORKERS", "2"))
PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HOST_JOBS = 3
DEFAULT_WAIT_SECONDS = 300
LOCK_PATH = Path.home() / ".cache/nora/pytest.lock"
_GENERATION_ENV = "_NORA_PYTEST_GENERATION"
_REPLAY_ENV = "_NORA_PYTEST_REPLAY"
_TOKEN = re.compile(r"[0-9a-f]{32}-(all|[0-9]+)")
_LEASE = pytest.StashKey[Any]()
_ORDER = pytest.StashKey[int]()
_REPLAY = pytest.StashKey[Path]()
NAMED_TEST_FILES = frozenset({
    "tests/infra/test_graph_query_acceptance.py",
    "tests/infra/test_graph_query_cutover.py",
    "tests/infra/test_graph_query_wall_time.py",
})
TIMING_TESTS = (
    "tests/integration/test_latency.py",
    "tests/unit/test_engagement_pipeline.py",
    "tests/integration/test_bridge_queue_telemetry.py",
    "tests/infra/test_register_stored_rows.py",
    "tests/infra/test_graph_debrief.py",
    "tests/infra/test_debrief_obligation.py",
    "tests/integration/test_ambient_loop_positive_control.py",
    "tests/infra/test_proactive_pass.py",
    "tests/infra/test_wake_pass.py",
    "tests/integration/subject/test_autonomous_journey_sdk.py",
    "tests/integration/test_managed_circle_cost.py",
    "tests/infra/test_room_busy.py",
)


def _host_jobs() -> int:
    try:
        limit = int(os.environ.get("NORA_TEST_HOST_JOBS", DEFAULT_HOST_JOBS))
        if limit >= 1:
            return limit
    except ValueError:
        pass
    raise RuntimeError("NORA_TEST_HOST_JOBS must be an integer of at least 1")


def _host_wait() -> float:
    try:
        seconds = float(os.environ.get("NORA_TEST_WAIT_SECONDS", DEFAULT_WAIT_SECONDS))
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    except ValueError:
        pass
    raise RuntimeError("NORA_TEST_WAIT_SECONDS must be finite and nonnegative")


def _lock_file(path: Path) -> IO[str]:
    return os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+")


def _write_lock(stream: IO[str], value: str) -> None:
    stream.seek(0)
    stream.truncate()
    stream.write(value)
    stream.flush()


def _slot_file(path: Path, slot: int) -> Path:
    return path.with_name(f"{path.name}.{slot}")


def _all_slots(generation: str, limit: int) -> bool:
    return generation.endswith("-all") or limit == 1


def _admit(path: Path, held: ExitStack, limit: int, exclusive: bool) -> str:
    with _lock_file(path.with_suffix(".admission")) as admission:
        fcntl.flock(admission, fcntl.LOCK_EX | fcntl.LOCK_NB)
        guard = held.enter_context(_lock_file(path))
        marker = f"jobs:{limit}"
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as busy:
            fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
            active = guard.read()
            if not active.startswith("jobs:"):
                raise busy  # A checkout using the single-job protocol still owns the host.
            if active != marker:
                raise RuntimeError(
                    f"NORA_TEST_HOST_JOBS conflicts with the active host limit ({active[5:]})"
                ) from busy
        else:
            _write_lock(guard, marker)
            fcntl.flock(guard, fcntl.LOCK_SH)

        slots = []
        for index in range(limit):
            slot = held.enter_context(_lock_file(_slot_file(path, index)))
            try:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if exclusive:
                    raise
                slot.close()
                continue
            slots.append((index, slot))
            if not exclusive:
                break
        if not slots:
            raise BlockingIOError
        generation = f"{uuid.uuid4().hex}-{'all' if exclusive else slots[0][0]}"
        for _, slot in slots:
            _write_lock(slot, generation)
            # Serialize controller admission across the flock conversion gap.
            fcntl.flock(slot, fcntl.LOCK_SH)
        return generation


def _join(path: Path, held: ExitStack, generation: str, limit: int) -> None:
    stale = "Nora test lease changed; refusing a stale worker/job"
    match = _TOKEN.fullmatch(generation)
    if match is None:
        raise RuntimeError(stale)
    selector = match[1]
    if selector != "all" and int(selector) >= limit:
        raise RuntimeError(stale)
    guard = held.enter_context(_lock_file(path))
    try:
        fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if guard.read() != f"jobs:{limit}":
            raise RuntimeError(stale)
        for index in range(limit) if selector == "all" else (int(selector),):
            slot = held.enter_context(_lock_file(_slot_file(path, index)))
            try:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fcntl.flock(slot, fcntl.LOCK_SH | fcntl.LOCK_NB)
                if slot.read() == generation:
                    continue
            raise RuntimeError(stale)
    except BlockingIOError as exc:
        raise RuntimeError(stale) from exc


@contextmanager
def host_lease(
    path: Path, generation: str | None = None, *, exclusive: bool = False,
) -> Iterator[str]:
    """Reserve one slot or the whole host; live descendants keep shared locks."""
    limit = _host_jobs()
    wait = _host_wait()
    path.parent.mkdir(parents=True, exist_ok=True)
    if generation is not None:
        if exclusive and not _all_slots(generation, limit):
            raise RuntimeError("Timing contracts require an exclusive Nora test lease")
        with ExitStack() as held:
            _join(path, held, generation, limit)
            yield generation
        return

    deadline = time.monotonic() + wait
    waiting = False
    while not waiting or time.monotonic() < deadline:
        with ExitStack() as held:
            try:
                token = _admit(path, held, limit, exclusive)
            except BlockingIOError:
                pass
            else:
                yield token
                return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if not waiting:
            print("Nora test host waiting for test slots", file=sys.stderr, flush=True)
            waiting = True
        time.sleep(min(0.1, remaining))
    raise RuntimeError("Nora test host busy; timed out waiting for test slots")


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session: pytest.Session) -> None:
    config = session.config
    replay = os.environ.pop(_REPLAY_ENV, None)
    if replay:
        config.stash[_REPLAY] = Path(replay)
    if config.option.collectonly:
        os.environ.pop(_GENERATION_ENV, None)
        return  # Collection runs no fixtures; xdist also disables workers for it.
    worker = getattr(config, "workerinput", None)
    timing = False
    if worker is None:
        tx = getattr(config.option, "tx", []) or []
        if len(tx) > MAX_WORKERS or any(spec != "popen" for spec in tx):
            raise pytest.UsageError(f"Nora test jobs allow at most {MAX_WORKERS} local workers")
        ignored = [Path(path).resolve() for path in (config.option.ignore or [])]
        _, serial = partition(config.args)
        timing = any(
            not any(file == path or path in file.parents for path in ignored)
            for file in (Path(target.split("::", 1)[0]).resolve() for target in serial)
        )
        if tx and timing:
            raise pytest.UsageError(
                "Timing contracts require a serial phase; use python -m scripts.pytest_gate"
            )
        generation = os.environ.pop(_GENERATION_ENV, None)
    else:
        generation = worker["nora_test_generation"]
    lease = host_lease(LOCK_PATH, generation, exclusive=timing)
    try:
        token = lease.__enter__()
    except RuntimeError as exc:
        raise pytest.UsageError(str(exc)) from exc
    config.stash[_LEASE] = lease, token


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    node.workerinput["nora_test_generation"] = node.config.stash[_LEASE][1]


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


def pytest_unconfigure(config: pytest.Config) -> None:
    held = config.stash.get(_LEASE, None)
    if held is not None:
        held[0].__exit__(None, None, None)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    from scripts import pytest_cost

    held = session.config.stash.get(_LEASE, None)
    if held is not None:
        pytest_cost.finish(session.config, exitstatus, held[1])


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
        "--testmon", action="store_true",
        help="record the testmon dependency map (.testmondata) in both phases",
    )
    parser.add_argument("targets", nargs="*")
    args = parser.parse_args(argv)
    if args.replay is not None and (args.targets or args.testmon):
        parser.error("--replay requires its own selection without testmon")
    if args.fast_class is not None and (args.junit_dir is None or args.replay or args.testmon):
        parser.error("--fast-class requires JUnit output without replay or testmon")
    generation = os.environ.pop(_GENERATION_ENV, None)
    env = dict(os.environ)
    if args.replay is None:
        _, serial = partition(args.targets)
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
        _, serial = partition(files)
        env[_REPLAY_ENV] = str(args.replay.resolve())
        commands = [[sys.executable, "-m", "pytest", "-q", "-n", "0", *files]]
    try:
        with host_lease(LOCK_PATH, generation, exclusive=bool(serial)) as token:
            original = sys.orig_argv if argv is None else [sys.executable, "-m",
                                                           "scripts.pytest_gate", *argv]
            env[_GENERATION_ENV] = token
            env["NORA_PYTEST_GATE_ARGV"] = json.dumps(original)
            if args.testmon:
                commands = [[*command, "--testmon"] for command in commands]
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
                pytest_cost.attach_vm(
                    PROJECT_ROOT, token, before, exclusive=_all_slots(token, _host_jobs()),
                )
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
