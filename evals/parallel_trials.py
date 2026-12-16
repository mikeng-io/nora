"""Prepare one case, then run disposable clones under independent process-wide guards."""

from __future__ import annotations

import asyncio
import multiprocessing
import os
import signal
import time
from contextlib import AsyncExitStack, suppress
from copy import copy
from dataclasses import replace
from multiprocessing.connection import Connection
from multiprocessing.reduction import DupFd, ForkingPickler
from pathlib import Path
from types import MappingProxyType
from typing import Any

from opentelemetry import trace
from sqlalchemy.engine import make_url

from evals.backbone import _prefill_capture
from evals.case import Case
from evals.outcome import ERROR, UNKNOWN
from evals.projection import SEED_WRITTEN
from evals.runner import Runner, Trial
from evals.runner_sdk import run_experiment
from evals.trial_setup import PreparedCase
from nora.domain.run_budget import RunBudget, RunBudgetError, active_run_budget
from nora.subject.eval_evidence import EvidenceError, RunEvidence, current
from nora.subject.obtain import read_eval_credentials
from nora.subject.sandbox import sandbox_database
from nora.subject.sandbox_registration import RegisteredTemplates


class _LockDescriptor(int):
    """Duplicate only during spawn, so even an interrupted start leaves no queued descriptor."""

    def __reduce__(self) -> Any:
        return _detach, (DupFd(int(self)),)


def _detach(handle: Any) -> int:
    return handle.detach()


class _JudgeStoppedError(RunBudgetError):
    """Refuse the racing request without exhausting the run budget."""


class _TrialBudget(RunBudget):
    """The parent serializes all mutations. Only outstanding reservations are trial-local."""

    def __init__(self, channel: Connection, budget: RunBudget) -> None:
        super().__init__(max_requests=budget.max_requests, max_input_tokens=budget.max_input_tokens,
                         max_output_tokens=budget.max_output_tokens, deadline=budget.deadline,
                         output_reserve=budget.output_reserve)
        self.channel = channel

    def _call(self, method: str, **kwargs: Any) -> Any:
        self.channel.send((method, kwargs))
        result = self.channel.recv()
        if isinstance(result, RunBudgetError):
            if not isinstance(result, _JudgeStoppedError):
                self.invalidate(str(result))
            raise result
        return result

    def _fail(self, reason: str) -> RunBudgetError:
        self._call("invalidate", reason=reason)
        return super()._fail(reason)

    def would_admit(self) -> None:
        self._call("would_admit")

    def admit(self, *, input_bytes: int, declared_output_tokens: int) -> int:
        reserved = self._call("admit", input_bytes=input_bytes,
                              declared_output_tokens=declared_output_tokens)
        self._reserved_out += reserved
        return reserved

    def reconcile(self, *, input_tokens: int, output_tokens: int) -> None:
        self._call("reconcile", input_tokens=input_tokens, output_tokens=output_tokens)

    def charge_indeterminate(self, reservation: int) -> None:
        self._call("charge_indeterminate", reservation=reservation)

    def release(self, reservation: int) -> None:
        self._call("release", reservation=reservation)
        super().release(reservation)


async def _one(runner: Runner, case: Case, number: int) -> Trial:
    evidence = current()
    assert evidence is not None
    with evidence.trial():
        _, (trial,) = await run_experiment(runner, [(case, number)])
        return trial


async def _run_clone(
    runner: Runner, budget: _TrialBudget, stop: Connection, case: Case,
) -> Trial:
    """Interrupt a sibling even when it is waiting between model calls."""
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(runner._restore(case))

    def interrupt() -> None:
        loop.remove_reader(stop.fileno())
        task.cancel()

    loop.add_reader(stop.fileno(), interrupt)
    try:
        try:
            result = await task
        except (asyncio.CancelledError, _JudgeStoppedError):
            if not stop.poll():
                raise
            return Trial(UNKNOWN, unmeasured=stop.recv())
        return Trial(UNKNOWN, unmeasured=stop.recv()) if stop.poll() else result
    finally:
        loop.remove_reader(stop.fileno())
        # Settle cleanup before the SDK and evidence writer record the verdict.
        if not budget._call("drop"):
            raise EvidenceError("trial database drop failed")


def _worker(
    channel: Connection, stop: Connection, lock: int, directory: Path, metadata: dict[str, Any],
    run_id: str, runner: Runner, case: Case, number: int,
) -> None:
    """A fresh interpreter owns tracing, network patches, Redis and the trial's event file."""
    os.setsid()  # A forced shutdown must also reach this worker's Redis.
    with channel, stop, os.fdopen(lock, "rb") as held:
        _prefill_capture()
        evidence = RunEvidence(
            run_id=run_id, lock_fd=held.fileno(), private_root=directory,
            metadata=metadata, secrets=read_eval_credentials(runner.spec.config)
            if runner.spec.config else (),
        )
        budget = _TrialBudget(channel, runner.budget)
        runner.budget = budget
        runner._run_clone = lambda scenario: _run_clone(runner, budget, stop, scenario)
        runner._on_outage = lambda reason: budget._call("outage", reason=reason)
        trial = None
        try:
            with evidence.capture(trace.get_tracer_provider()):
                trial = asyncio.run(_one(runner, case, number))
        except EvidenceError as exc:
            if str(exc) != "model_error" or trial is None or trial.verdict != ERROR:
                raise
        # TrialProjection keeps its citation index read-only, including after transport.
        ForkingPickler.register(MappingProxyType, lambda value: (_read_only, (dict(value),)))
        channel.send(trial)


def _read_only(values: dict[str, Any]) -> MappingProxyType:
    return MappingProxyType(values)


async def _serve(
    channel: Connection, runner: Runner, trial: AsyncExitStack,
    siblings: dict[int, Connection], number: int,
) -> Trial:
    budget = runner.budget
    operations = {
        "would_admit": budget.would_admit, "admit": budget.admit,
        "reconcile": budget.reconcile, "release": budget.release,
        "charge_indeterminate": budget.charge_indeterminate, "invalidate": budget.invalidate,
    }
    pending: list[int] = []
    loop = asyncio.get_running_loop()
    ready = asyncio.Event()
    try:
        while True:
            loop.add_reader(channel.fileno(), ready.set)
            await ready.wait()
            loop.remove_reader(channel.fileno())
            ready.clear()
            message = channel.recv()
            if isinstance(message, Trial):
                return message
            method, kwargs = message
            if method == "outage":
                if runner._judge_scope not in runner._judge_stops:
                    runner._judge_stops[runner._judge_scope] = kwargs["reason"]
                    for other, sender in siblings.items():
                        if other != number:
                            with suppress(OSError):
                                sender.send(kwargs["reason"])
                channel.send(None)
                continue
            if method == "drop":
                try:
                    await trial.aclose()
                except Exception:  # noqa: BLE001 -- the worker records this trial's ERROR
                    channel.send(False)
                else:
                    channel.send(True)
                continue
            if method in {"admit", "would_admit"} and runner._judge_scope in runner._judge_stops:
                channel.send(_JudgeStoppedError(runner._judge_stops[runner._judge_scope]))
                continue
            try:
                result = operations[method](**kwargs)
                if method == "admit":
                    pending.append(result)
                elif method == "release":
                    pending.remove(kwargs["reservation"])
            except RunBudgetError as exc:
                result = exc
            channel.send(result)
    finally:
        loop.remove_reader(channel.fileno())
        for reservation in pending:
            budget.charge_indeterminate(reservation)
            budget.release(reservation)


async def _spawn(
    runner: Runner, case: Case, number: int, trial: AsyncExitStack, siblings: dict[int, Connection],
) -> Trial:
    evidence = current()
    assert evidence is not None
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    stop, sender = context.Pipe(duplex=False)
    with parent, child, stop, sender:
        process = context.Process(target=_worker, args=(
            child, stop, _LockDescriptor(evidence.lock_fd), evidence.path.parent, evidence.metadata,
            evidence.run_id, runner, case, number))
        process.start()
        child.close()
        stop.close()
        siblings[number] = sender
        server = asyncio.create_task(_serve(parent, runner, trial, siblings, number))
        try:
            result = await asyncio.shield(server)
            await asyncio.to_thread(process.join)
            if process.exitcode:
                raise EvidenceError("trial worker failed after capture")
            return result
        except (EOFError, OSError):
            raise EvidenceError("trial worker lost before settlement") from None
        finally:
            del siblings[number]
            if process.is_alive():
                # Keep servicing final usage reconciliation while the subject unwinds.
                with suppress(ProcessLookupError):
                    os.kill(process.pid, signal.SIGINT)
                await asyncio.to_thread(process.join, 10)
                if process.is_alive():
                    process.kill()
                    await asyncio.to_thread(process.join)
            if process.exitcode:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            server.cancel()
            await asyncio.gather(server, return_exceptions=True)
            process.close()


async def prepare_case(
    runner: Runner, case: Case, stack: AsyncExitStack,
) -> tuple[str, PreparedCase]:
    """Follow the single-trial path through seed and index, closing every template session."""
    evidence = current()
    assert evidence is not None
    cursor = evidence.cursor()
    token = active_run_budget.set(runner.budget)
    try:
        spec, bridge, _, start, _ = await runner.setup(case, stack)
        async with runner.open_subject(case, spec, bridge, start) as (_, clock, *_):
            clock_start = clock()
    finally:
        active_run_budget.reset(token)
    name = make_url(spec.database_url).database
    assert name is not None
    inherited = {SEED_WRITTEN, "index.restored", "trial.checkpoint", "trial.cut",
                 "trial.saved_database", "window.hidden_recorded_deliveries"}
    envelope = {"order", "event_id", "case_id", "run_id", "trace_id", "span_id", "time_ns"}
    records = tuple({k: v for k, v in row.items() if k not in envelope}
                    for row in evidence.since(cursor) if row["kind"] in inherited)
    return name, PreparedCase(start, clock_start, bridge.handles, records)


async def run_case(runner: Runner, case: Case, numbers: list[int]) -> list[Trial]:
    """Only the parent creates databases. No trial ever connects to its template."""
    if len(numbers) <= 1 or runner._judge_scope in runner._judge_stops:
        return [await _one(runner, case, number) for number in numbers]

    async def refused(exc: Exception, number: int) -> Trial:
        # The preparation error belongs to this draw. Judge stops belong to the whole case.
        failed = copy(runner)
        failed._preparation_error = exc
        return await _one(failed, case, number)

    async with AsyncExitStack() as stack:
        try:
            runner.budget.would_admit()
            name, prepared = await prepare_case(runner, case, stack)
        except Exception as exc:  # noqa: BLE001 -- retain the normal per-trial error boundary
            return [await refused(exc, number) for number in numbers]

        templates = RegisteredTemplates(stack)
        clone_lock = asyncio.Lock()
        # A reserved external computer is a single mutable session.
        slots = asyncio.Semaphore(1 if "computer" in case.requires else runner.concurrency)
        siblings: dict[int, Connection] = {}

        async def draw(number: int) -> Trial:
            try:
                async with slots, AsyncExitStack() as trial:
                    async with clone_lock:
                        if runner._judge_scope in runner._judge_stops or runner.budget.spent:
                            return await _one(runner, case, number)
                        started = time.monotonic()
                        url = await trial.enter_async_context(sandbox_database(
                            runner.source_url, template=name, disconnect_template=False,
                            name=templates.database_name(runner.source_url)))
                        elapsed = time.monotonic() - started
                        if runner._judge_scope in runner._judge_stops:
                            return await _one(runner, case, number)
                    worker = runner.for_clone(replace(prepared, clone_seconds=elapsed), url)
                    return await _spawn(worker, case, number, trial, siblings)
            except Exception as exc:  # noqa: BLE001 -- a lost worker fails only its trial
                return await refused(exc, number)

        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(draw(number)) for number in numbers]
        return [task.result() for task in tasks]
