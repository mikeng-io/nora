"""A test's result depends on the code, not on how busy the machine is, who else runs on it or
what the time is.

Six ways tests here went red on code that was right. Each is refused in a new test.
"""

from __future__ import annotations

import ast
import asyncio
import re
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from nora.memory.domain.query_engine import GraphReadBudget
from scripts.ci_shards import NAMED_TEST_FILES
from tests import hang_guard, limits
from tests.fakes import SkippedTime, limits_end_once
from tests.hang_guard import ends
from tests.ports import lease_port

ROOT = Path(__file__).resolve().parents[2]

_CLOCKS = {"monotonic", "perf_counter", "process_time", "time", "monotonic_ns", "perf_counter_ns"}

_PASSED = re.compile(r"(?:^|_)(?:elapsed|took)(?:_m?s|_seconds)?$|^(?:waited|duration)_ms$")


def _calls(node: ast.AST, names: set[str]) -> bool:
    return any(isinstance(n, ast.Call) and (
        getattr(n.func, "attr", None) or getattr(n.func, "id", "")).lstrip("_") in names
        for n in ast.walk(node))


def _length(node: ast.AST) -> bool:
    """A clock's reading less another moment; less a constant it is still a moment."""
    return (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub)
            and _calls(node, _CLOCKS) and not _constant(node.right))


def _constant(node: ast.AST) -> bool:
    return not any(isinstance(n, ast.Call) or (isinstance(n, ast.Name) and not n.id.isupper())
                   for n in ast.walk(node))


def _soon(now: ast.AST, limit: ast.AST) -> bool:
    """The clock itself against a moment and so many seconds. A named deadline only ends a hang."""
    return (isinstance(now, ast.Call) and _calls(now, _CLOCKS)
            and isinstance(limit, ast.BinOp) and isinstance(limit.op, ast.Add))


def _time_passed(side: ast.AST, passed: set[str]) -> bool:
    return any(
        _length(n)
        or (isinstance(n, ast.Name) and (n.id in passed or bool(_PASSED.search(n.id))))
        or (isinstance(n, ast.Attribute) and bool(_PASSED.search(n.attr)))
        for n in ast.walk(side))


def timed_limits(source: str) -> int:
    """Asserts that time which passed on a real clock stayed under a limit."""
    found = 0
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        passed = {
            target.id for node in ast.walk(function) if isinstance(node, ast.Assign)
            and _length(node.value)
            for target in node.targets if isinstance(target, ast.Name)}
        for node in ast.walk(function):
            if not isinstance(node, ast.Assert):
                continue
            for test in ast.walk(node.test):
                if not isinstance(test, ast.Compare):
                    continue
                sides = [test.left, *test.comparators]
                found += any(
                    (isinstance(op, ast.Lt | ast.LtE) and (
                        _time_passed(sides[at], passed) or _soon(sides[at], sides[at + 1])))
                    or (isinstance(op, ast.Gt | ast.GtE) and (
                        _time_passed(sides[at + 1], passed) or _soon(sides[at + 1], sides[at])))
                    for at, op in enumerate(test.ops))
    return found


_ANSWER = re.compile(r"\.json\(\)")
_TIME_KEY = re.compile(r"^(?:when|since|until|at)$|_at$")


def _told_time(node: ast.AST) -> bool:
    return (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str) and bool(_TIME_KEY.search(node.slice.value)))


def times_as_text(source: str, *, answers: bool) -> Iterator[int]:
    """Lines that cut a told time after its seconds, or order two as text. A whole second has no
    fraction, so its text is shorter and sorts after a later one. In `answers` of the API every
    told time is text; elsewhere it may be a row's."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            end = node.slice.upper
            whole = isinstance(end, ast.Constant) and end.value in range(20)  # to the seconds
            if _told_time(node.value) and not whole:
                yield node.lineno
        elif answers and isinstance(node, ast.Compare):
            sides = [node.left, *node.comparators]
            if any(isinstance(op, ast.Lt | ast.LtE | ast.Gt | ast.GtE)
                   and _told_time(sides[at]) and _told_time(sides[at + 1])
                   for at, op in enumerate(node.ops)):
                yield node.lineno


def ports_given_away(source: str) -> Iterator[int]:
    """Lines where a socket finds a free port and is closed before the port is used."""
    for block in ast.walk(ast.parse(source)):
        if not isinstance(block, ast.With):
            continue
        for item in block.items:
            if not isinstance(item.optional_vars, ast.Name) or "SOCK_DGRAM" in ast.dump(item):
                continue
            name, used = item.optional_vars.id, {}
            for node in ast.walk(block):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == name):
                    used[node.func.attr] = node
            if "listen" in used or not {"bind", "getsockname"} <= set(used):
                continue
            address = used["bind"].args[0]
            if isinstance(address, ast.Tuple) and ast.unparse(address.elts[1]) == "0":
                yield block.lineno


def borrows_a_port(source: str) -> bool:
    """aiohttp's helper closes the port that it found as well. So do the two fixtures of
    pytest-asyncio, which the root conftest replaces."""
    return bool(re.search(r"\bunused_port\b", source))


def writes_one_at_a_time(source: str) -> bool:
    """An Ory service on SQLite, which is what `memory` is too: of two who write at once it may
    refuse one, or spend their passkey and keep nothing."""
    return bool(re.search(r"\bdsn\b\W{1,8}(?:sqlite3?|memory)\b", source, re.IGNORECASE))


def checks_inside_act(source: str) -> int:
    """React drops the work it has queued when what runs inside `act` throws, so a check that
    fails there once can leave the page waiting for ever."""
    return len(re.findall(r"waitFor\(\s*(?:async\s*)?\(\)\s*=>\s*act\(", source))


def leaves_a_page_up(source: str) -> bool:
    """A page nobody takes down goes on asking, and draws the answer when its window is gone."""
    return "createRoot(" in source and "unmount()" not in source


def _python_tests() -> Iterator[tuple[str, str]]:
    for path in sorted((ROOT / "tests").rglob("*.py")):
        yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")


def test_no_test_measures_the_machine() -> None:
    assert timed_limits(
        "def test_a():\n    began = time.monotonic()\n    took = time.monotonic() - began\n"
        "    assert took < 5\n    assert loop.time() - began < 5\n") == 2
    assert timed_limits("def test_a():\n    assert 5 > done.waited_ms and 1 <= took < 3\n") == 2
    assert timed_limits("def test_a():\n    assert took >= 1\n") == 0
    assert timed_limits(  # A bound that only ends a hang names a deadline.
        "def test_a():\n    while waiting():\n        assert time.monotonic() < deadline\n") == 0
    assert timed_limits(  # A moment, not a length.
        "def test_a():\n    since = time.time() - HOUR\n    assert since < seen\n") == 0
    assert timed_limits("def test_a():\n    assert time.monotonic() < began + 5\n") == 1
    now = [path for path, source in _python_tests()
           if path not in NAMED_TEST_FILES and timed_limits(source)]
    assert not now, (
        "a slow enough machine turns these red. Take `tests.fakes.SkippedTime` for a wait, "
        f"`ends` for what may never end, or run a measurement by name: {now}")


def test_no_test_reads_a_time_as_text() -> None:
    cut, order = 'assert a["until"][:23] == b["when"][:23]', 'assert a["sent_at"] > b["sent_at"]'
    assert len(list(times_as_text(cut, answers=False))) == 2
    assert list(times_as_text('a["at"][:None]', answers=False)) == [1]
    assert len(list(times_as_text(order, answers=True))) == 1
    assert not list(times_as_text(order, answers=False))
    assert not list(times_as_text('assert a["since"][11:16] == "03:00"', answers=True))
    assert not list(times_as_text('assert a["items"][:2] == b and a["at"] == c', answers=True))
    found = [f"{path}:{line}" for path, source in _python_tests()
             for line in times_as_text(source, answers=(
                 path.startswith("tests/web/") or bool(_ANSWER.search(source))))]
    assert not found, f"compare `datetime.fromisoformat` of both: {found}"


def test_no_test_gives_away_the_port_it_found() -> None:
    probe = ("with socket.socket() as s:\n    s.bind(('127.0.0.1', 0))\n"
             "    port = s.getsockname()[1]\n")
    assert list(ports_given_away(probe)) == [1]
    assert not list(ports_given_away(probe + "    s.listen()\n"))
    given = [f"{path}:{line}" for path, source in _python_tests()
             for line in ports_given_away(source)]
    assert borrows_a_port("from aiohttp.test_utils import unused_port")
    given += [path for path, source in _python_tests()
              if path != Path(__file__).relative_to(ROOT).as_posix() and borrows_a_port(source)]
    assert not given, f"use tests.ports.lease_port: {given}"


def test_no_tests_ory_writes_one_at_a_time() -> None:
    assert writes_one_at_a_time('run("-e", "DSN=memory")')
    assert writes_one_at_a_time('{"DSN": "sqlite:///data/kratos.db"}')
    assert writes_one_at_a_time('environment["DSN"] = "sqlite3:///data/kratos.db"')
    assert not writes_one_at_a_time('run("-e", f"DSN=postgres://{user}@{server}")')
    found = [path for path, source in _python_tests() if writes_one_at_a_time(source)
             and path != Path(__file__).relative_to(ROOT).as_posix()]
    assert not found, f"start it with tests/integration/managed_ory.py, on PostgreSQL: {found}"


def test_no_web_test_checks_inside_act() -> None:
    assert checks_inside_act("vi.waitFor(() => act(async () => is()))") == 1
    assert checks_inside_act("vi.waitFor(async () => { await act(async () => {}); is(); })") == 0
    inside = [path.relative_to(ROOT).as_posix()
              for path in (ROOT / "portal/src").rglob("*.test.ts*")
              if checks_inside_act(path.read_text(encoding="utf-8"))]
    assert not inside, f"`await act(async () => {{}})` first, then check: {inside}"


def test_no_web_test_leaves_its_page_up() -> None:
    assert leaves_a_page_up("createRoot(box).render(page)")
    assert not leaves_a_page_up("root = createRoot(box); root.unmount()")
    up = [path.relative_to(ROOT).as_posix() for path in (ROOT / "portal/src").rglob("*est*.ts*")
          if leaves_a_page_up(path.read_text(encoding="utf-8"))]
    assert not up, f"unmount the root when the test is over: {up}"


def test_a_leased_port_is_nobody_elses() -> None:
    mine = {lease_port(), lease_port()}
    other = int(subprocess.run(
        [sys.executable, "-c", "from tests.ports import lease_port; print(lease_port())"],
        cwd=ROOT, capture_output=True, text=True, check=True).stdout)
    assert len(mine | {other}) == 3
    assert max(*mine, other) < 32_768, "the kernel and Docker give out ports from here on"


def test_what_hangs_is_broken_off_and_says_where_it_waits(request: pytest.FixtureRequest) -> None:
    assert request.config.pluginmanager.is_registered(hang_guard)

    async def hangs() -> None:
        asyncio.current_task().set_name("the one that hangs")
        await asyncio.Event().wait()

    with ends(100):
        with pytest.raises(pytest.fail.Exception) as told, ends(1):
            asyncio.run(hangs())
        assert 90 < signal.alarm(0) <= 100, "the guard around it goes on"
    assert "the one that hangs: " in str(told.value) and "locks.py" in str(told.value)


async def test_skipped_time_is_exact_and_refuses_an_open_socket() -> None:
    with SkippedTime() as time_:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), 3600)
        await asyncio.sleep(0.25)
        assert time_.passed == 3600.25
    for seconds in (0.05, 0.1, 0.3, 0.7, 1.1):
        with SkippedTime() as time_:
            for _ in range(20):
                began = time_.t
                await asyncio.sleep(seconds)
                assert time_.t - began >= seconds
    server = await asyncio.start_server(lambda *_: None, "127.0.0.1", 0)
    try:
        with SkippedTime() as time_, pytest.raises(AssertionError, match="a socket is open"):
            time_.select(1)
    finally:
        server.close()


async def test_what_a_limit_means_in_a_test() -> None:
    hers, ours, library = (f"{ROOT}/{path}/a.py" for path in ("nora", "tests", ".venv/lib"))

    def lasts(limit: float | None, asked_in: str, *, test: str = "test_a", passed: bool = False):
        return limits.meant(limit, asked_in, test, passed=passed)

    assert [lasts(limit, hers) for limit in (None, 0, 1, 5, 15, 16)] == [None, 0, 1, 60, 180, 16]
    assert [lasts(5, where) for where in (ours, library)] == [5, 5]
    assert [lasts(1, where, passed=True) for where in (hers, ours, library)] == [
        limits.PASSED, limits.PASSED, 1]
    assert lasts(1, hers, test=limits.MEASURED[0], passed=True) == 1
    with SkippedTime():  # a test that moves the time itself
        assert (lasts(5, hers), lasts(1, hers, passed=True)) == (5, 1)
    assert GraphReadBudget(1, 1, 1, 1, 1, 4).seconds == 48


@pytest.mark.parametrize("how", ["timeout", "wait_for"])
async def test_a_limit_ends_once_the_test_says_so(
    monkeypatch: pytest.MonkeyPatch, how: str,
) -> None:
    module, there = SimpleNamespace(asyncio=asyncio), asyncio.Event()
    asked = limits_end_once(monkeypatch, module, there)

    async def waits() -> None:
        if how == "wait_for":
            await module.asyncio.wait_for(asyncio.Event().wait(), 0.001)
        async with module.asyncio.timeout(0.001):
            await asyncio.Event().wait()

    waiting = asyncio.ensure_future(waits())
    done, _ = await asyncio.wait({waiting}, timeout=0.05)
    assert not done and asked == [0.001]
    there.set()
    with pytest.raises(TimeoutError):
        await waiting
