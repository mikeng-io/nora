"""A job is told of by what its worker has looked into by now, whatever its row says yet: the real
worker, desk and block, with the people of docs/design/principles.md. The job of Games begins open
there; then its worker reads what Ben played, which is closed to Dora, who is a guest."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from nora.agent.clearance import Readers
from nora.domain.compute import ComputeJob, ComputeJobState
from nora.domain.lineage import PLAY, ROW, Lineage, LineageEntry, message
from nora.domain.open_jobs import job_is_open, seen_now
from nora.domain.subagent import SubagentBrief
from nora.engagement.subagents_context import SubagentsContextReader
from nora.memory import note_looked_up
from nora.obs.metrics import Metrics
from tests.unit.test_before_sending import BEN, DORA, GAMES, G
from tests.unit.test_subagent_worker import _request, _Rig, _Script, _until_done
from tests.unit.test_tools_ask_clearance import NOW, Tools, _job, _of

PLAYED = Lineage.of({ROW: (LineageEntry(PLAY, BEN),)})
CHECKPOINT = ("tool", "checkpoint_update", {
    "done": ["asked"], "doing": ["comparing"], "next": [], "decisions": []})


class _Reads(_Script):
    """At its first step the worker has read what Ben played; it then works until `finish`."""

    def __init__(self, *before: Any) -> None:
        super().__init__([*before, ("text", "Found it.")])
        self.has_read, self.goes_on, self.finish = (asyncio.Event() for _ in range(3))

    async def stream(self, *args: Any, **kwargs: Any) -> Any:
        if self.turn == 0:
            self.asked.set()
            await self.goes_on.wait()
            note_looked_up(PLAYED)
        if self.turn == len(self._script) - 1:
            self.has_read.set()
            await self.finish.wait()
        async for event in super().stream(*args, **kwargs):
            yield event


async def _told(world: Tools, job: ComputeJob) -> set[str]:
    """Which of the list, the read and the block tell of the job in Games."""
    found = set()
    if "the job" in str(await world.ask(GAMES, "subagent_list")):
        found.add("list")
    if "the job" in str(await world.ask(GAMES, "subagent_read", id=str(job.id))):
        found.add("read")
    reader = SubagentsContextReader(jobs=world.jobs, clock=lambda: NOW, metrics=Metrics())
    reader.attach(world.worker)
    _, clearance = await Readers(world.access, world.lineage()).clearance_for(
        "signal", GAMES, (await (await world.looked()).scope()).live())
    if await reader.read(platform="signal", conversation_id=GAMES, person_id=None,
                         clearance=clearance) is not None:
        found.add("block")
    return found


EVERYWHERE = {"list", "read", "block"}


@pytest.mark.parametrize("checkpoint", ["not yet written", "could not be written"])
async def test_what_the_worker_reads_closes_its_job_at_once(tmp_path, monkeypatch, checkpoint):
    world, script = Tools(), _Reads(*([CHECKPOINT] if "could" in checkpoint else ()))
    backend = world.worker = _Rig(tmp_path).backend(script)
    backend._store = world.jobs
    its = Lineage.of({ROW: (message(G),)})
    request = replace(_request(SubagentBrief(
        objective="the job", title="the job", sources=its.to_json())),
        platform="signal", conversation_id=GAMES)
    backend_id = await backend.launch(request=request)
    job = _job(GAMES, its, name="the job", backend_job_id=backend_id, result_report=None,
               state=ComputeJobState.PENDING, completed_at=None)
    await world.jobs.create(job)

    async def fails(*_: Any) -> bool:
        raise OSError("down")
    monkeypatch.setattr(world.jobs, "set_checkpoint", fails)

    await script.asked.wait()
    world.joins(DORA, GAMES)
    assert await _told(world, job) == EVERYWHERE  # It begins open to her too.
    script.goes_on.set()
    await asyncio.wait_for(script.has_read.wait(), 10)
    assert (backend.status(backend_id).checkpoint is not None) is ("could" in checkpoint)
    assert (await world.jobs.get(job.id)).checkpoint is None
    assert await _told(world, job) == set()
    world.leaves(DORA, GAMES)
    assert await _told(world, job) == EVERYWHERE

    script.finish.set()
    await _until_done(backend, backend_id)
    world.joins(DORA, GAMES)
    # The worker has ended, and its row does not say so yet.
    assert (await world.jobs.get(job.id)).state is ComputeJobState.PENDING
    assert await _told(world, job) == set()
    world.leaves(DORA, GAMES)
    assert await _told(world, job) == EVERYWHERE


async def test_a_job_whose_worker_cannot_say_it_stays_in_its_room() -> None:
    class _Silent:
        def status(self, _job_id: str) -> Any:
            raise OSError("down")

    world = Tools()
    running = _job(GAMES, _of(message(G)), state=ComputeJobState.PENDING, completed_at=None,
                   result_report=None)
    for place, shown in ((GAMES, True), (BEN, False)):
        platform = "signal" if place == GAMES else "portal"
        live = (await (await world.looked(place, platform)).scope()).live()
        _, clearance = await Readers(world.access, world.lineage()).clearance_for(
            platform, place, live)
        for worker in (None, _Silent()):
            assert job_is_open(seen_now(running, worker), clearance) is shown
        ended = replace(running, state=ComputeJobState.CANCELLED)
        assert job_is_open(seen_now(ended, None), clearance) is True
