"""`IsolatedServices` must unwind the process-global guard on every exit
path — including teardowns that cannot finish the shielded async close,
because the guard patches `subprocess.Popen`, `socket` and `os.environ`
for the whole process and a leaked install poisons every later case."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import multiprocessing
import multiprocessing.process
import multiprocessing.util
import os
import socket
import subprocess
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

import nora.subject.environment as environment_module
import nora.subject.journey as journey_module
from nora.subject.decoder_admission import OS_PROCESS_ENTRIES
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import JourneyDriver


@pytest.fixture(autouse=True)
def _collect_abandoned_tasks() -> Iterator[None]:
    """Collect closed-loop tasks here, so their ERROR log cannot land in a later test."""
    # A dead environment of an earlier test keeps its guard until somebody retires it.
    holder = getattr(socket.socket.connect, "_nora_eval_environment", None)
    if holder is not None and holder._released():
        holder._unwind_guard()
    yield
    gc.collect()


async def _open() -> IsolatedServices:
    environment = IsolatedServices(database_url="sqlite://", applications={})
    await environment.__aenter__()
    return environment


@pytest.mark.parametrize("exit_status", [None, 17])
async def test_bridge_start_reports_only_redis_exception_types_and_exit_status(
        exit_status, monkeypatch):
    async def exists(_stream):
        try:
            raise ValueError("generated context payload")
        except ValueError:
            raise RedisConnectionError("generated connection payload") from OSError(
                "generated cause payload")

    monkeypatch.setattr(journey_module, "_BRIDGE_START_SECONDS", 0)
    driver = JourneyDriver.__new__(JourneyDriver)
    driver.task = None
    driver.subject = SimpleNamespace(environment=SimpleNamespace(redis_exit_status=exit_status))
    driver.runtime = SimpleNamespace(redis=SimpleNamespace(exists=exists),
                                     readers=[SimpleNamespace(stream="generated")])
    with pytest.raises(EvidenceError, match="isolated Redis connection failed") as failure:
        await driver._wait_for_bridge()
    detail = str(failure.value)
    types = ("redis.exceptions.ConnectionError", "ValueError", "OSError")
    assert all(kind in detail for kind in types)
    assert "payload" not in detail
    assert ("exit status 17" in detail) == (exit_status == 17)


async def test_bridge_start_retries_a_transient_redis_connection_error():
    reads = iter([RedisConnectionError("generated transient failure"), 0, 1])

    async def exists(_stream):
        result = next(reads)
        if isinstance(result, RedisConnectionError):
            raise result
        return result

    driver = JourneyDriver.__new__(JourneyDriver)
    driver.task = None
    driver.subject = SimpleNamespace(environment=SimpleNamespace(redis_exit_status=None))
    driver.runtime = SimpleNamespace(redis=SimpleNamespace(exists=exists),
                                     readers=[SimpleNamespace(stream="generated")])
    await driver._wait_for_bridge()
    assert list(reads) == []


def test_a_teardown_without_a_running_loop_still_unwinds_the_guard() -> None:
    """Teardown driven after the function-scoped loop closed has no
    running loop for `asyncio.create_task`; the exit reports that failure
    and must still release the guard."""
    connect, popen_init = socket.socket.connect, subprocess.Popen.__init__
    environment = asyncio.run(_open())
    assert getattr(socket.socket.connect, "_nora_eval_guard", False)
    with pytest.raises(RuntimeError):
        environment.__aexit__(None, None, None).send(None)
    assert socket.socket.connect is connect
    assert subprocess.Popen.__init__ is popen_init


async def _uncancellable() -> None:
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.Event().wait()
    await asyncio.Event().wait()


def test_an_exit_abandoned_mid_close_still_unwinds_the_guard() -> None:
    """A loop torn down while the shielded `_close` is pending (held by a task that survives its
    cancellation sweep) orphans the `__aexit__` coroutine; collecting it must release the guard."""
    connect, popen_init = socket.socket.connect, subprocess.Popen.__init__

    async def suspend_mid_exit() -> tuple[IsolatedServices, Any, Any]:
        environment = await _open()
        held = asyncio.ensure_future(_uncancellable())
        exit_coroutine = environment.__aexit__(None, None, None)
        exit_coroutine.send(None)
        return environment, exit_coroutine, held

    loop = asyncio.new_event_loop()
    _environment, exit_coroutine, _held = loop.run_until_complete(suspend_mid_exit())
    assert getattr(socket.socket.connect, "_nora_eval_guard", False)
    loop.close()
    exit_coroutine.close()
    assert socket.socket.connect is connect
    assert subprocess.Popen.__init__ is popen_init


@pytest.mark.asyncio
async def test_a_close_that_never_finishes_still_releases_the_guard(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The case task's thread can abandon a suspended `__aexit__` (a stuck `_close`), and the guard
    is process-global, so the wait is bounded and the guard is released regardless."""
    connect, popen_init = socket.socket.connect, subprocess.Popen.__init__
    monkeypatch.setattr(environment_module, "_CLOSE_BUDGET", 0.1)
    environment = await _open()

    async def never(_owner: Any) -> None:
        await asyncio.Event().wait()

    environment._close = never  # type: ignore[method-assign]
    exit_task = asyncio.ensure_future(environment.__aexit__(None, None, None))
    await asyncio.sleep(0.3)
    assert not getattr(socket.socket.connect, "_nora_eval_guard", False)
    assert socket.socket.connect is connect
    assert subprocess.Popen.__init__ is popen_init
    with pytest.raises(TimeoutError):
        await exit_task


def test_a_guard_abandoned_on_a_dead_loop_goes_inert() -> None:
    """A teardown abandoned mid-suspension leaves the flag installed, but a
    dead owner loop cannot protect anything: the next case must still
    enter, and the zombie's closures must pass through, not refuse."""
    connect, popen_init = socket.socket.connect, subprocess.Popen.__init__

    async def suspend_mid_exit() -> tuple[IsolatedServices, Any, Any]:
        environment = await _open()
        held = asyncio.ensure_future(_uncancellable())
        exit_coroutine = environment.__aexit__(None, None, None)
        exit_coroutine.send(None)
        return environment, exit_coroutine, held

    loop = asyncio.new_event_loop()
    environment, exit_coroutine, _held = loop.run_until_complete(suspend_mid_exit())
    assert getattr(socket.socket.connect, "_nora_eval_guard", False)
    loop.close()
    try:
        async def enter_and_exit() -> None:
            later = await _open()
            await later.__aexit__(None, None, None)

        asyncio.run(enter_and_exit())
        sock = socket.socket()
        sock.settimeout(1)
        try:
            sock.connect(("127.0.0.1", 1))
        except PermissionError:
            pytest.fail("the dead owner's guard refused")
        except OSError:
            pass
    finally:
        exit_coroutine.close()
        environment._unwind_guard()
    assert socket.socket.connect is connect
    assert subprocess.Popen.__init__ is popen_init
    sock.close()


def test_a_dead_owner_finalized_under_a_live_successor_cannot_strip_it() -> None:
    """Entry retires the dead owner's patch stack, so a predecessor's exit finalized while a
    successor is live is a no-op: it cannot restore the originals under the live guard, and the
    successor's exit restores the real surfaces, not the zombie's wrappers."""
    connect = socket.socket.connect

    async def suspend_mid_exit() -> tuple[IsolatedServices, Any, Any]:
        environment = await _open()
        held = asyncio.ensure_future(_uncancellable())
        exit_coroutine = environment.__aexit__(None, None, None)
        exit_coroutine.send(None)
        return environment, exit_coroutine, held

    loop = asyncio.new_event_loop()
    _dead, exit_coroutine, _held = loop.run_until_complete(suspend_mid_exit())
    loop.close()

    async def live_successor() -> None:
        environment = await _open()
        try:
            # The dead predecessor's exit finalizes UNDER the live guard.
            exit_coroutine.close()
            assert getattr(socket.socket.connect,
                           "_nora_eval_environment", None) is environment
            sock = socket.socket()
            with pytest.raises(PermissionError):
                sock.connect(("10.255.255.1", 1))
            sock.close()
        finally:
            await environment.__aexit__(None, None, None)

    try:
        asyncio.run(live_successor())
    finally:
        _dead._unwind_guard()
    assert socket.socket.connect is connect


def _entries() -> list[str]:
    return [name for name in OS_PROCESS_ENTRIES if hasattr(os, name)]


async def test_every_os_process_entry_is_denied_recorded_and_never_runs(monkeypatch) -> None:
    """The families are exercised through recording stand-ins installed before the
    guard, so a guard that misses one fails the assertion instead of forking or
    replacing the test process."""
    ran: list[str] = []
    entries = _entries()
    assert OS_PROCESS_ENTRIES == (
        "system", "posix_spawn", "posix_spawnp", "fork", "forkpty",
        "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe",
        "execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe",
    )
    for name in entries:
        monkeypatch.setattr(os, name, lambda *a, _name=name, **k: ran.append(_name))
    async with IsolatedServices(database_url="sqlite://", applications={}) as environment:
        for name in entries:
            with pytest.raises(PermissionError):
                getattr(os, name)("/bin/true", ["/bin/true"], {})
        denied = [row["operation"] for row in environment.denied]
    assert ran == []
    assert denied == [f"os.{name}" for name in entries]
    # Positive control: the guard restored the originals, which run again.
    for name in entries:
        getattr(os, name)("/bin/true")
    assert ran == entries


def _start_real_processes(markers: tuple[Path, Path, Path]) -> None:
    system_marker, spawn_marker, vector_marker = markers
    with pytest.raises(PermissionError):
        os.system(f"touch {system_marker}")  # noqa: S605
    with pytest.raises(PermissionError):
        os.posix_spawn("/usr/bin/touch", ["touch", str(spawn_marker)], dict(os.environ))
    with pytest.raises(PermissionError):
        os.spawnv(os.P_WAIT, "/usr/bin/touch", ["touch", str(vector_marker)])  # noqa: S606


async def test_a_real_os_level_process_start_is_denied_and_never_creates_its_marker(
        tmp_path) -> None:
    markers = (tmp_path / "system", tmp_path / "spawn", tmp_path / "vector")
    async with IsolatedServices(database_url="sqlite://", applications={}) as environment:
        _start_real_processes(markers)
        denied = [row["operation"] for row in environment.denied]
    assert denied == ["os.system", "os.posix_spawn", "os.spawnv"]
    assert not any(marker.exists() for marker in markers)
    # Positive control: released, the real entries run again.
    assert _run_system(f"touch {markers[0]}") == 0
    assert markers[0].exists()


def _run_system(command: str) -> int:
    return os.system(command)  # noqa: S605


def _touch(marker: str) -> None:
    Path(marker).touch()


@pytest.mark.parametrize("method", ["spawn", "forkserver"])
async def test_a_multiprocessing_start_is_denied_and_never_runs(tmp_path, method) -> None:
    """Spawn and forkserver start interpreters through `_posixsubprocess`, not `Popen`
    or a wrapped `os` entry, so only the multiprocessing refusal stops them."""
    if method not in multiprocessing.get_all_start_methods():
        pytest.skip(f"{method} is not available here")
    start = multiprocessing.process.BaseProcess.start
    spawn_funnel = multiprocessing.util.spawnv_passfds
    marker = tmp_path / method
    async with IsolatedServices(database_url="sqlite://", applications={}) as environment:
        process = multiprocessing.get_context(method).Process(target=_touch, args=(str(marker),))
        with pytest.raises(PermissionError):
            process.start()
        with pytest.raises(PermissionError):
            multiprocessing.util.spawnv_passfds(
                os.fsencode("/usr/bin/touch"), ["touch", str(marker)], ())
        denied = [row["operation"] for row in environment.denied]
    assert denied == ["multiprocessing.Process.start", "multiprocessing.util.spawnv_passfds"]
    assert not marker.exists()
    # Positive control: the guard restored the originals on exit.
    assert multiprocessing.process.BaseProcess.start is start
    assert multiprocessing.util.spawnv_passfds is spawn_funnel
    # The same direct call, released, really starts the process.
    control = tmp_path / f"{method}-control"
    _spawn_and_reap(control)
    assert control.exists()


def _spawn_and_reap(marker: Path) -> None:
    pid = multiprocessing.util.spawnv_passfds(
        os.fsencode("/usr/bin/touch"), ["touch", str(marker)], ())
    os.waitpid(pid, 0)
