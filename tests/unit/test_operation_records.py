"""The record of operations of a process without a database, in what is its own beside the contract
it shares with the one in Postgres."""

from __future__ import annotations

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
    """What an effect reaches: it counts."""

    def __init__(self) -> None:
        self.done = 0

    async def __call__(self, _request: OperationRequest) -> Ended:
        self.done += 1
        return Ended(O.COMPLETE)


async def _standing(records: FileOperationRecords, identity: str, who: str = "nora") -> Any:
    read = await records.get(ReadRequest(caller=_caller(who), item_id=identity))
    return None if read.outcome is ReadOutcome.NOTHING_FOUND else read.payload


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
