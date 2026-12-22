"""The record lookup behind `intake` operations is bounded: a database that never answers
is `unavailable`, on the read-back and on a send."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID, uuid4

from nora.domain.api import OperationOutcome, ReadOutcome
from nora.memory import MemoryOperationRecord
from nora.memory.app.intake import ClaimOperations
from nora.testing import FakeMemoryOperations


class _Stuck(FakeMemoryOperations):
    async def operation(
        self, *, actor: str, operation_id: UUID,
    ) -> MemoryOperationRecord | None:
        await asyncio.Event().wait()
        return None


class _Claims:
    async def can_act(self, **_asked: Any) -> bool:
        raise AssertionError("no claim is asked for without the record")


async def _access(_actor: str) -> Any:
    raise AssertionError("no authority is asked without the record")


def _operations(store: _Stuck) -> ClaimOperations:
    return ClaimOperations(
        store=store, claims=_Claims(), viewer_access=_access, read_timeout=0.01,
    )


async def test_a_record_read_that_never_answers_is_unavailable() -> None:
    async with asyncio.timeout(5):
        read = await _operations(_Stuck()).get_operation("alice", operation_id=str(uuid4()))
    assert read.outcome is ReadOutcome.UNAVAILABLE and read.payload is None


async def test_a_send_whose_record_read_never_answers_applies_nothing() -> None:
    store = _Stuck()
    async with asyncio.timeout(5):
        answer = await _operations(store).apply(
            actor="alice", operation_id=uuid4(), kind="forget", unit="unit-1",
            subject="claim-1",
        )
    assert answer.outcome is OperationOutcome.UNAVAILABLE
    assert store.records == {} and store.effects == []
