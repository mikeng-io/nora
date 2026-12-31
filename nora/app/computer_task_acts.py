"""Dispatch computer jobs by their SQL identity."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from nora.domain.computer_tasks import ComputerTask
from nora.domain.lineage import room_key
from nora.infra.sql.item_registration import RegistrationScope
from nora.memory import Act, ActAuthority, ActEnvelope, ActInvocation, Outcome, declare_act

log = logging.getLogger("nora.computer.queue")

_EXECUTOR = "computer.dispatch"
_T = TypeVar("_T")


class ComputerTaskActs:
    def __init__(
        self, envelope: ActEnvelope | None = None,
        scope: RegistrationScope | None = None,
    ) -> None:
        self._envelope = envelope
        self._scope = scope

    def _declare(self, task: ComputerTask, *, from_pass: bool) -> Act:
        room = task.origin.get("conversation_id")
        platform = task.origin.get("platform")
        unit = self._scope.room_unit(platform, room) if self._scope and room and platform else None
        origin = room_key(platform, room) if room and platform else None
        return declare_act(
            _EXECUTOR, f"computer-job:{task.id}", event=str(task.id), key=str(task.id),
            authority=ActAuthority(unit, task.origin.get("requester_person_id"), room=origin),
            from_pass=from_pass,
        )

    async def start(
        self, task: ComputerTask, claim: Callable[[], Awaitable[_T]],
    ) -> _T | None:
        async def dispatch(_key: str | None) -> ActInvocation[_T]:
            return ActInvocation(await claim(), Outcome("uncertain"))

        if self._envelope is None:
            return (await dispatch(str(task.id))).value
        invoked = await self._envelope.invoke(self._declare(task, from_pass=True), dispatch)
        return invoked.value if invoked is not None else None

    async def observe_job(self, job_id: str, job: ComputerTask | None) -> None:
        if self._envelope is None:
            return
        try:
            act = await self._envelope.by_key(_EXECUTOR, job_id)
            if act is not None:
                status = job.status if job is not None else ""
                if status == "done":
                    outcome = Outcome("done", job.result if job is not None else None)
                elif status in {"failed", "cancelled"}:
                    outcome = Outcome("failed", {"reason": status})
                else:
                    outcome = Outcome("uncertain")
                await self._envelope.record_act_outcome(act, outcome)
        except Exception:
            log.exception("computer act outcome could not be recorded (job=%s)", job_id)
