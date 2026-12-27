"""A test's result depends on the code, not on how busy the machine is or who else runs on it.

Three ways tests here went red on code that was right. Each is refused in a new test.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

from tests.ports import lease_port

ROOT = Path(__file__).resolve().parents[2]

_CLOCKS = {"monotonic", "perf_counter", "process_time", "time", "monotonic_ns", "perf_counter_ns"}

# Each compares time that passed with a limit, so a slow enough machine turns it red. Only shrinks:
# hold the time still (`tests.fakes.HeldLoopTime`), or wait for the event itself.
_TIMED: dict[str, int] = {
    "tests/architecture/test_ci_release_eligibility.py": 1,
    "tests/infra/computer/test_computerd.py": 3,
    "tests/infra/test_graph_query_cutover.py": 1,
    "tests/infra/test_graph_query_cutover_order.py": 1,
    "tests/infra/test_graph_read_tools.py": 1,
    "tests/infra/test_migration_lock.py": 1,
    "tests/infra/test_people_in_reach.py": 1,
    "tests/infra/test_register_stored_rows.py": 1,
    "tests/infra/test_small_copies.py": 2,
    "tests/infra/test_wake_unreadable.py": 3,
    "tests/infra/test_work_queue.py": 1,
    "tests/integration/subject/test_eval_journey_graph.py": 1,
    "tests/integration/subject/test_eval_saved_database.py": 1,
    "tests/integration/test_access_changes_ory.py": 2,
    "tests/integration/test_bridges_stop_when_asked.py": 1,
    "tests/integration/test_public_door_process_ory.py": 1,
    "tests/integration/test_public_door_traces_ory.py": 1,
    "tests/integration/test_traces_from_a_function.py": 2,
    "tests/test_tag_debounce.py": 1,
    "tests/test_vision.py": 1,
    "tests/unit/test_bridge_identity_startup_wait.py": 1,
    "tests/unit/test_canonical_judge.py": 1,
    "tests/unit/test_computer_block.py": 1,
    "tests/unit/test_computer_leases.py": 1,
    "tests/unit/test_document_checker.py": 1,
    "tests/unit/test_document_schema.py": 2,
    "tests/unit/test_engagement_pipeline.py": 1,
    "tests/unit/test_eval_locks.py": 1,
    "tests/unit/test_external_files_parse_worker.py": 1,
    "tests/unit/test_external_files_text_bounds.py": 1,
    "tests/unit/test_instagram_read_readings.py": 3,
    "tests/unit/test_media_comprehender.py": 1,
    "tests/unit/test_pii_scan.py": 1,
    "tests/unit/test_social_actions.py": 1,
    "tests/unit/test_subagent_tools.py": 2,
    "tests/unit/test_subagents_block.py": 1,
    "tests/unit/test_summons_reads_the_post.py": 2,
}


_PASSED = re.compile(r"(?:^|_)(?:elapsed|took|waited|duration)(?:_m?s|_seconds)?$")


def _calls(node: ast.AST, names: set[str]) -> bool:
    return any(isinstance(n, ast.Call) and (
        getattr(n.func, "attr", None) or getattr(n.func, "id", "")).lstrip("_") in names
        for n in ast.walk(node))


def _time_passed(side: ast.AST, passed: set[str]) -> bool:
    return any(
        (isinstance(n, ast.BinOp) and isinstance(n.op, ast.Sub) and _calls(n, _CLOCKS))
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
            and isinstance(node.value, ast.BinOp) and isinstance(node.value.op, ast.Sub)
            and _calls(node.value, _CLOCKS)
            for target in node.targets if isinstance(target, ast.Name)}
        for node in ast.walk(function):
            if not isinstance(node, ast.Assert):
                continue
            for test in ast.walk(node.test):
                if not isinstance(test, ast.Compare):
                    continue
                sides = [test.left, *test.comparators]
                found += any(
                    (isinstance(op, ast.Lt | ast.LtE) and _time_passed(sides[at], passed))
                    or (isinstance(op, ast.Gt | ast.GtE) and _time_passed(sides[at + 1], passed))
                    for at, op in enumerate(test.ops))
    return found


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


def checks_inside_act(source: str) -> int:
    """React drops the work it has queued when what runs inside `act` throws, so a check that
    fails there once can leave the page waiting for ever."""
    return len(re.findall(r"waitFor\(\s*(?:async\s*)?\(\)\s*=>\s*act\(", source))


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
    now = {path: n for path, source in _python_tests() if (n := timed_limits(source))}
    assert now == _TIMED, "see _TIMED: a new limit goes away, a removed one leaves the list"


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


def test_no_web_test_checks_inside_act() -> None:
    assert checks_inside_act("vi.waitFor(() => act(async () => is()))") == 1
    assert checks_inside_act("vi.waitFor(async () => { await act(async () => {}); is(); })") == 0
    inside = [path.relative_to(ROOT).as_posix()
              for path in (ROOT / "portal/src").rglob("*.test.ts*")
              if checks_inside_act(path.read_text(encoding="utf-8"))]
    assert not inside, f"`await act(async () => {{}})` first, then check: {inside}"


def test_a_leased_port_is_nobody_elses() -> None:
    mine = {lease_port(), lease_port()}
    other = int(subprocess.run(
        [sys.executable, "-c", "from tests.ports import lease_port; print(lease_port())"],
        cwd=ROOT, capture_output=True, text=True, check=True).stdout)
    assert len(mine | {other}) == 3
    assert max(*mine, other) < 32_768, "the kernel and Docker give out ports from here on"
