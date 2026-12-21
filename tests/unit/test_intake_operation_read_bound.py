"""The record lookup behind `intake` operations is bounded: a database that never answers
is `unavailable`, on the read-back and on a send."""

from __future__ import annotations

import asyncio
from collections.abc import Collection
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


async def _sight(
    *, unit: str, viewer: str, viewer_rooms: Collection[tuple[str, str]],
    claim_id: str | None = None, with_hidden: bool = False,
) -> tuple[dict[str, Any], ...]:
    raise AssertionError("no claim is asked for without the record")


async def _access(_actor: str) -> Any:
    raise AssertionError("no authority is asked without the record")


def _operations(store: _Stuck) -> ClaimOperations:
    return ClaimOperations(store=store, sight=_sight, viewer_access=_access, read_timeout=0.01)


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
