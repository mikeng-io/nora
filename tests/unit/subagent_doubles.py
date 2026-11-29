"""A subagent worker double whose launched jobs stay running."""

from __future__ import annotations

from types import SimpleNamespace

from nora.domain.ports import JobResult, JobStatus
from nora.testing import FakeComputeBackend


class RunningWorker(FakeComputeBackend):
    """A compute backend whose launched jobs report as still running."""

    async def poll(self, *, job_id: str) -> JobResult:
        return JobResult(status=JobStatus.RUNNING)

    def status(self, job_id: str) -> SimpleNamespace | None:
        if not any(job["job_id"] == job_id for job in self.launched):
            return None
        return SimpleNamespace(job_id=job_id, running=True, started_at=None, rounds=0,
                               last_tool=None, trace_id=None)
