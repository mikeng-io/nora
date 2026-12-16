"""Prepare one case, then run disposable clones under independent process-wide guards."""

from __future__ import annotations

import asyncio
import multiprocessing
import os
import signal
from contextlib import AsyncExitStack, suppress
from copy import copy
from multiprocessing.connection import Connection
from multiprocessing.reduction import DupFd, ForkingPickler
from pathlib import Path
from types import MappingProxyType
from typing import Any

from opentelemetry import trace
from sqlalchemy.engine import make_url

from evals.backbone import _prefill_capture
from evals.case import Case
from evals.outcome import ERROR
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


def _worker(
    channel: Connection, lock: int, directory: Path, metadata: dict[str, Any],
    run_id: str, runner: Runner, case: Case, number: int,
) -> None:
    """A fresh interpreter owns tracing, network patches, Redis and the trial's event file."""
    with channel, os.fdopen(lock, "rb") as held:
        _prefill_capture()
        evidence = RunEvidence(
            run_id=run_id, lock_fd=held.fileno(), private_root=directory,
            metadata=metadata, secrets=read_eval_credentials(runner.spec.config)
            if runner.spec.config else (),
        )
        runner.budget = _TrialBudget(channel, runner.budget)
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


async def _serve(channel: Connection, budget: RunBudget) -> Trial:
    operations = {
        "would_admit": budget.would_admit, "admit": budget.admit,
        "reconcile": budget.reconcile, "release": budget.release,
        "charge_indeterminate": budget.charge_indeterminate, "invalidate": budget.invalidate,
    }
    while True:
        ready = asyncio.Event()
        loop = asyncio.get_running_loop()
        loop.add_reader(channel.fileno(), ready.set)
        try:
            await ready.wait()
        finally:
            loop.remove_reader(channel.fileno())
        message = channel.recv()
        if isinstance(message, Trial):
            return message
        method, kwargs = message
        try:
            result = operations[method](**kwargs)
        except RunBudgetError as exc:
            result = exc
        channel.send(result)


async def _spawn(runner: Runner, case: Case, number: int) -> Trial:
    evidence = current()
    assert evidence is not None
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    with parent, child:
        process = context.Process(target=_worker, args=(
            child, _LockDescriptor(evidence.lock_fd), evidence.path.parent, evidence.metadata,
            evidence.run_id, runner, case, number))
        process.start()
        child.close()
        server = asyncio.create_task(_serve(parent, runner.budget))
        try:
            result = await asyncio.shield(server)
            await asyncio.to_thread(process.join)
            if process.exitcode:
                raise EvidenceError("trial worker failed after capture")
            return result
        except (EOFError, OSError):
            raise EvidenceError("trial worker lost before settlement") from None
        finally:
            if process.is_alive():
                # Keep servicing final usage reconciliation while the subject unwinds.
                runner.budget.invalidate("trial worker interrupted")
                with suppress(ProcessLookupError):
                    os.kill(process.pid, signal.SIGINT)
                await asyncio.to_thread(process.join, 10)
                if process.is_alive():
                    process.kill()
                    await asyncio.to_thread(process.join)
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
        async with runner.open_subject(case, spec, bridge, start):
            pass
    finally:
        active_run_budget.reset(token)
    name = make_url(spec.database_url).database
    assert name is not None
    inherited = {SEED_WRITTEN, "index.restored", "trial.checkpoint", "trial.cut",
                 "trial.saved_database", "window.hidden_recorded_deliveries"}
    envelope = {"order", "event_id", "case_id", "run_id", "trace_id", "span_id", "time_ns"}
    records = tuple({k: v for k, v in row.items() if k not in envelope}
                    for row in evidence.since(cursor) if row["kind"] in inherited)
    return name, PreparedCase(start, bridge.handles, records)


async def run_case(runner: Runner, case: Case, numbers: list[int]) -> list[Trial]:
    """Only the parent creates databases. No trial ever connects to its template."""
    if len(numbers) == 1:
        return [await _one(runner, case, numbers[0])]

    async def refused(exc: Exception, number: int) -> Trial:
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
        stop = None

        async def draw(number: int) -> Trial:
            nonlocal stop
            async with slots, AsyncExitStack() as trial:
                async with clone_lock:
                    if stop is not None or runner.budget.spent:
                        return await _one(runner, case, number)
                    try:
                        url = await trial.enter_async_context(sandbox_database(
                            runner.source_url, template=name, disconnect_template=False,
                            name=templates.database_name(runner.source_url)))
                    except Exception as exc:  # noqa: BLE001 -- same refusal as a serial clone
                        return await refused(exc, number)
                worker = runner.for_clone(prepared, url)
                result = await _spawn(worker, case, number)
                if result.unmeasured and result.unmeasured.startswith("judge_unavailable:"):
                    stop = result.unmeasured
                    runner._judge_stops[runner._judge_scope] = stop
                return result

        try:
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(draw(number)) for number in numbers]
        except* Exception as errors:  # noqa: BLE001 -- no private worker details on stderr
            cause = type(errors.exceptions[0]).__name__
            raise EvidenceError(f"parallel trial failed ({cause})") from None
        return [task.result() for task in tasks]
