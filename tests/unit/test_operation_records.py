"""The record of operations of a process without a database: an identity is on the disk before its
effect begins, so neither a repeat nor a restart does it again."""

from __future__ import annotations

import asyncio
import functools
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel

from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    OperationOutcome,
    OperationRequest,
    ReadOutcome,
    ReadRequest,
    ServiceRegistration,
)
from nora.domain.operation_records import Ended
from nora.infra.operation_records import FileOperationRecords

O = OperationOutcome  # noqa: E741


class Like(BaseModel):
    id: str
    kind: str = "engage"
    subject: str = "post/1"


def _caller(name: str = "nora") -> Caller:
    return Caller(kind=CallerKind.SERVICE, service=ServiceRegistration(
        name=name, contracts=frozenset({ContractName.SOURCES})))


def _ask(identity: str, *, subject: str = "post/1", who: str = "nora") -> OperationRequest:
    return OperationRequest(caller=_caller(who), payload=Like(id=identity, subject=subject))


def _records(path: Path, **more: Any) -> FileOperationRecords:
    return FileOperationRecords(
        path / "operations", source="test", **{"keep": timedelta(days=1), **more})


class Outside:
    """What an effect reaches: it counts, and may refuse, break or wait."""

    def __init__(self, ended: Ended | None = None, *, breaks: bool = False) -> None:
        self.done, self._ended, self._breaks = 0, ended or Ended(O.COMPLETE), breaks
        self.reached, self.go_on = asyncio.Event(), asyncio.Event()
        self.go_on.set()

    async def __call__(self, _request: OperationRequest) -> Ended:
        self.done += 1
        self.reached.set()
        await self.go_on.wait()
        if self._breaks:
            raise ConnectionResetError("the answer was lost")
        return self._ended


async def _standing(records: FileOperationRecords, identity: str, who: str = "nora") -> Any:
    read = await records.get(ReadRequest(caller=_caller(who), item_id=identity))
    return None if read.outcome is ReadOutcome.NOTHING_FOUND else read.payload


async def test_a_repeat_answers_as_the_first_did_also_after_a_restart(tmp_path: Path) -> None:
    outside, identity = Outside(Ended(O.REJECTED, "halted", {"until": "later"})), str(uuid4())
    first = await _records(tmp_path).submit(_ask(identity), effect=outside)

    again = await _records(tmp_path).submit(_ask(identity), effect=outside)

    assert (first.outcome, first.payload) == (again.outcome, again.payload)
    assert first.payload["reason"] == "halted" and first.payload["until"] == "later"
    assert await _standing(_records(tmp_path), identity) == first.payload
    assert outside.done == 1


async def test_one_begun_without_an_end_is_uncertain_and_never_done_again(
    tmp_path: Path,
) -> None:
    stopped, identity = Outside(), str(uuid4())
    stopped.go_on.clear()
    process = asyncio.create_task(_records(tmp_path).submit(_ask(identity), effect=stopped))
    await stopped.reached.wait()  # the identity is written down: another process finds it
    after, outside = _records(tmp_path), Outside()

    answer = await after.submit(_ask(identity), effect=outside)

    assert (answer.outcome, answer.payload) == (O.UNCERTAIN, None)
    assert (await _standing(after, identity))["outcome"] == "uncertain"
    assert outside.done == 0
    process.cancel()
    await asyncio.gather(process, return_exceptions=True)


async def test_an_effect_that_broke_may_have_happened(tmp_path: Path) -> None:
    outside, identity, records = Outside(breaks=True), str(uuid4()), _records(tmp_path)

    answers = [await records.submit(_ask(identity), effect=outside) for _ in range(2)]

    assert [answer.outcome for answer in answers] == [O.UNCERTAIN, O.UNCERTAIN]
    assert outside.done == 1


async def test_a_repeat_while_it_is_under_way_is_pending(tmp_path: Path) -> None:
    outside, identity, records = Outside(), str(uuid4()), _records(tmp_path)
    outside.go_on.clear()
    first = asyncio.create_task(records.submit(_ask(identity), effect=outside))
    await outside.reached.wait()

    again = await asyncio.wait_for(records.submit(_ask(identity), effect=outside), 5)
    assert (again.outcome, (await _standing(records, identity))["outcome"]) == (
        O.PENDING, "pending")

    outside.go_on.set()
    assert (await first).outcome is O.COMPLETE
    assert (await _standing(records, identity))["outcome"] == "complete"
    assert outside.done == 1


async def test_another_effect_under_one_identity_is_refused_and_changes_nothing(
    tmp_path: Path,
) -> None:
    outside, identity, records = Outside(), str(uuid4()), _records(tmp_path)
    await records.submit(_ask(identity), effect=outside)
    before = await _standing(records, identity)

    refused = await records.submit(_ask(identity, subject="post/2"), effect=outside)

    assert (refused.outcome, refused.payload["reason"]) == (O.REJECTED, "operation_conflict")
    assert await _standing(records, identity) == before
    assert outside.done == 1


async def test_the_same_bytes_after_a_release_are_still_the_same_operation(
    tmp_path: Path,
) -> None:
    class LikeSince(Like):
        """The payload as a later release declares it."""

        loud: bool = False

    outside, sent = Outside(), {"id": str(uuid4()), "kind": "engage", "subject": "post/1"}
    answers = [await _records(tmp_path).submit(
        OperationRequest(caller=_caller(), payload=shape.model_validate(sent)), effect=outside)
        for shape in (Like, LikeSince)]

    assert [answer.outcome for answer in answers] == [O.COMPLETE, O.COMPLETE]
    assert outside.done == 1


async def test_an_identity_is_its_callers_alone(tmp_path: Path) -> None:
    outside, identity, records = Outside(), str(uuid4()), _records(tmp_path)
    await records.submit(_ask(identity), effect=outside)

    assert await _standing(records, identity, who="other") is None
    await records.submit(_ask(identity, who="other"), effect=outside)
    assert outside.done == 2


async def test_nothing_is_done_while_the_identity_cannot_be_written_down(tmp_path: Path) -> None:
    (tmp_path / "operations").mkdir()  # no file can be there
    outside = Outside()

    answer = await _records(tmp_path).submit(_ask(str(uuid4())), effect=outside)

    assert answer.outcome is O.UNAVAILABLE
    assert outside.done == 0


async def test_an_identity_is_kept_for_as_long_as_it_could_be_sent(tmp_path: Path) -> None:
    now = datetime(2026, 12, 25, tzinfo=UTC)
    at = [now]
    records = _records(tmp_path, clock=lambda: at[0], keep=timedelta(hours=1))
    submit = functools.partial(records.submit, effect=Outside())
    identity = str(uuid4())
    await submit(_ask(identity))

    at[0] = now + timedelta(minutes=59)
    await submit(_ask(str(uuid4())))
    assert await _standing(records, identity) is not None
    at[0] = now + timedelta(minutes=61)
    await submit(_ask(str(uuid4())))
    assert await _standing(records, identity) is None
