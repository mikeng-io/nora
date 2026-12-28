"""Nudges as messages on AWS's queue: what is sent once a write commits, against botocore's own
stubs, and what a silent or refusing AWS costs that write. Generated placeholders only."""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from botocore.awsrequest import AWSResponse, HeadersDict
from botocore.httpsession import URLLib3Session
from botocore.stub import ANY, Stubber
from pydantic import ValidationError

from nora.app.loop_nudges import LoopNudges
from nora.config_work_queue import WorkQueueConfig
from nora.domain.work_nudges import WorkKind
from nora.infra import work_queue as work_queue_module
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.work_nudges import nudge_after_commit, send_after_commit
from nora.infra.work_queue import SEND_SECONDS, QueueNudges, work_queue
from tests.fakes import FakeClock
from tests.hang_guard import ends
from tests.unit.bedrock_wire import made_up_sign_in

QUEUE = "arn:aws:sqs:ap-southeast-1:123456789012:generated-work.fifo"
URL = "https://sqs.ap-southeast-1.amazonaws.com/123456789012/generated-work.fifo"
ROLE = "arn:aws:iam::123456789012:role/generated-schedule"
KEYS = {WorkKind.ROOM: "signal:gener/ated+group==", WorkKind.DUE_TIME: "family",
        WorkKind.REMINDER: "family", WorkKind.REFLECTION: "生成的家庭",
        WorkKind.JOB_RESULT: "job-1", WorkKind.SIGN_IN_CODE: "00000000-generated"}
SENT, MADE = {"MessageId": "generated", "MD5OfMessageBody": "0" * 32}, {"ScheduleArn": "generated"}


class _Shown:
    """Equal to any value, which it keeps, so that a stub's call can be looked at afterwards."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def __eq__(self, other: object) -> bool:
        self.seen.append(str(other))
        return True

    __hash__ = None  # type: ignore[assignment]


@pytest.fixture
def queue(monkeypatch, tmp_path) -> QueueNudges:
    made_up_sign_in(monkeypatch, tmp_path)
    return QueueNudges(QUEUE, ROLE)


@pytest.fixture
async def engine(clean_pg_url, queue):
    """Commits here send to the queue as those of `nora work-door` do."""
    made = create_sql_engine(clean_pg_url)
    send_after_commit(made, LoopNudges(queue=queue))
    yield made
    await made.dispose()


@pytest.mark.parametrize("kind", list(WorkKind))
async def test_recorded_work_puts_one_message_on_the_queue_once_it_commits(engine, queue, kind):
    ids, group = _Shown(), _Shown()
    with Stubber(queue._sqs) as sqs, Stubber(queue._scheduler):
        sqs.add_response("send_message", SENT, {
            "QueueUrl": URL, "MessageBody": json.dumps({"kind": kind.value, "key": KEYS[kind]}),
            "MessageGroupId": group, "MessageDeduplicationId": ids})
        async with engine.begin() as conn:
            nudge_after_commit(conn, kind, KEYS[kind])
            await conn.execute(sa.text("SELECT 1"))
            assert ids.seen == []
        sqs.assert_no_pending_responses()
    if KEYS[kind].isascii():
        assert group.seen[-1] == f"{kind.value}:{KEYS[kind]}"
    assert re.fullmatch(r"[!-~]{1,128}", group.seen[-1])


@pytest.mark.parametrize("kind", list(WorkKind))
async def test_work_due_later_makes_one_schedule_that_sends_the_same_message(engine, queue, kind):
    due = datetime.now(UTC).replace(second=20, microsecond=5) + timedelta(hours=3)
    runs = due.replace(second=0, microsecond=0) + timedelta(minutes=1)
    name, message = _Shown(), _Shown()
    with Stubber(queue._sqs), Stubber(queue._scheduler) as scheduler:
        asked = {
            "Name": name, "ScheduleExpression": f"at({runs:%Y-%m-%dT%H:%M}:00)",
            "ScheduleExpressionTimezone": "UTC", "FlexibleTimeWindow": {"Mode": "OFF"},
            "ActionAfterCompletion": "DELETE", "Target": {
                "Arn": "arn:aws:scheduler:::aws-sdk:sqs:sendMessage", "RoleArn": ROLE,
                "Input": message}}
        scheduler.add_response("create_schedule", MADE, asked)
        scheduler.add_client_error("create_schedule", "ConflictException", expected_params=asked)
        for later in (0, 30):  # the second is due within the same minute: that schedule is there
            async with engine.begin() as conn:
                nudge_after_commit(conn, kind, KEYS[kind], due + timedelta(seconds=later))
        scheduler.assert_no_pending_responses()
    assert len(set(name.seen)) == 1 and re.fullmatch(r"[\w.-]{1,64}", name.seen[0], re.ASCII)
    sent = json.loads(message.seen[0])
    assert json.loads(sent.pop("MessageBody")) == {"kind": kind.value, "key": KEYS[kind]}
    assert sent.pop("MessageDeduplicationId") != json.loads(
        message.seen[-1])["MessageDeduplicationId"]
    assert sent == {"QueueUrl": URL, "MessageGroupId": ANY}


async def test_a_schedule_is_never_made_for_a_minute_that_has_begun(queue):
    when = _Shown()
    with Stubber(queue._scheduler) as scheduler:
        scheduler.add_response("create_schedule", MADE, {
            "Name": ANY, "ScheduleExpression": when, "ScheduleExpressionTimezone": ANY,
            "FlexibleTimeWindow": ANY, "ActionAfterCompletion": ANY, "Target": ANY})
        asked = datetime.now(UTC)
        queue.send(WorkKind.ROOM, "telegram:1", asked + timedelta(seconds=1))
    at = datetime.strptime(when.seen[0], "at(%Y-%m-%dT%H:%M:%S)").replace(tzinfo=UTC)
    assert timedelta(seconds=5) <= at - asked <= timedelta(seconds=66) and at.second == 0


async def test_a_write_that_is_rolled_back_sends_nothing(engine, queue):
    with Stubber(queue._sqs), Stubber(queue._scheduler):  # any call here would be refused
        with pytest.raises(LookupError):
            async with engine.begin() as conn:
                nudge_after_commit(conn, WorkKind.ROOM, "telegram:1")
                nudge_after_commit(conn, WorkKind.ROOM, "telegram:1",
                                   datetime.now(UTC) + timedelta(hours=1))
                raise LookupError
        async with engine.connect() as conn:
            assert await conn.scalar(sa.text("SELECT 1")) == 1
        assert queue._threads._threads == set()  # nothing was ever handed to AWS's client


async def _written(engine) -> int:
    async with engine.begin() as conn:
        await conn.execute(sa.text("CREATE TABLE IF NOT EXISTS generated_work (n int)"))
        await conn.execute(sa.text("INSERT INTO generated_work VALUES (1)"))
        for kind in (WorkKind.ROOM, WorkKind.REFLECTION, WorkKind.DUE_TIME):
            nudge_after_commit(conn, kind, "telegram:1")
    async with engine.connect() as conn:
        return await conn.scalar(sa.text("SELECT count(*) FROM generated_work"))


async def test_an_aws_that_refuses_does_not_fail_the_write(engine, queue, caplog):
    with Stubber(queue._sqs) as sqs:
        for _ in range(3):
            sqs.add_client_error("send_message", "AccessDenied", "generated secret text")
        assert await _written(engine) == 1
    assert "AccessDenied" in caplog.text and "generated secret text" not in caplog.text


class _Aws:
    """AWS's side of the sender's threads: each call takes `seconds` of a held clock."""

    def __init__(self, clock: FakeClock, seconds: float) -> None:
        self._clock, self._seconds = clock, seconds

    def submit(self, *_work: Any) -> _Aws:
        return self

    def result(self, timeout: float) -> None:
        self._clock.advance(min(timeout, self._seconds))
        if timeout < self._seconds:
            raise TimeoutError

    def cancel(self) -> None:
        pass


@pytest.mark.parametrize(("seconds", "lost"), [(30, 3), (0.9, 1)], ids=["silent", "slow"])
async def test_an_aws_that_is_slow_costs_one_write_two_seconds_in_all(
    engine, queue, monkeypatch, caplog, seconds, lost,
):
    clock = FakeClock()
    monkeypatch.setattr(work_queue_module, "monotonic", clock)
    monkeypatch.setattr(queue, "_threads", _Aws(clock, seconds))
    assert await _written(engine) == 1
    assert clock.t - 1000 == pytest.approx(SEND_SECONDS)
    assert caplog.text.count("nudge not sent (TimeoutError)") == lost


async def test_an_aws_that_never_answers_fails_no_write(engine, queue, monkeypatch, caplog):
    """Below the library's last step, so that its own limits and threads are the real ones."""
    answer = threading.Event()

    def send(_session, request):
        answer.wait()
        return AWSResponse(request.url, 200, HeadersDict(), SimpleNamespace(
            stream=lambda *_, **__: iter([b"{}"])))

    monkeypatch.setattr(URLLib3Session, "send", send)
    try:
        with ends():
            assert await _written(engine) == 1
        assert caplog.text.count("nudge not sent (TimeoutError)") == 3
    finally:
        answer.set()


@pytest.mark.parametrize("said", [
    {"queue": QUEUE}, {"schedule_role": ROLE},
    {"queue": QUEUE.removesuffix(".fifo"), "schedule_role": ROLE},
    {"queue": URL, "schedule_role": ROLE}, {"queue": QUEUE, "schedule_role": "generated"}])
def test_a_table_half_set_or_of_another_queue_is_refused(said):
    with pytest.raises(ValidationError, match="work_queue"):
        WorkQueueConfig(**said)


def test_without_the_table_there_is_no_sender():
    assert work_queue(WorkQueueConfig()) is None
    assert work_queue(SimpleNamespace(queue=QUEUE, schedule_role=ROLE)) is not None
