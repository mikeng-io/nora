"""The work nudge on AWS: a message on one queue, whose content is what `POST /work` takes, now or
by a schedule that puts it there once and deletes itself. Nothing is read, changed or taken back:
a nudge too many finds nothing, and the sweep makes good a lost one."""

from __future__ import annotations

import hashlib
import json
import logging
import string
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any
from urllib.parse import quote

from botocore.config import Config
from botocore.exceptions import ClientError

from nora.domain.work_nudges import WorkKind
from nora.infra.aws import aws_session

log = logging.getLogger("nora.infra.work_queue")

#: All that one write may wait for AWS. Its nudges follow each other at once, so a pause longer
#: than this tells the next write.
SEND_SECONDS, _PAUSE_SECONDS = 2.0, 0.05
#: A schedule's own precision, and the least time ahead that it still finds in the future.
_MINUTE, _AHEAD = timedelta(minutes=1), timedelta(seconds=5)
#: The queue's own operation, because a schedule's short form for queues sends no id: two for one
#: key within five minutes would be one message.
_SEND_MESSAGE = "arn:aws:scheduler:::aws-sdk:sqs:sendMessage"


class QueueNudges:
    """Satisfies `nora.domain.work_nudges.WorkNudges`. `send` ends within its time, because the
    process may be frozen as soon as its caller has answered."""

    def __init__(self, queue: str, schedule_role: str) -> None:
        *_, region, account, name = queue.split(":")
        self._queue, self._role = queue, schedule_role
        self._url = f"https://sqs.{region}.amazonaws.com/{account}/{name}"
        session = aws_session(region)
        # Set here because the environment and a profile can otherwise choose each of them. The
        # client gives up after `send` has, so that one that ran out of time is always told so.
        config = Config(
            connect_timeout=2 * SEND_SECONDS, read_timeout=2 * SEND_SECONDS, proxies={},
            retries={"total_max_attempts": 1}, use_fips_endpoint=False,
            use_dualstack_endpoint=False)
        self._sqs: Any = session.client("sqs", config=config, verify=True)
        self._scheduler: Any = session.client("scheduler", config=config, verify=True)
        # A thread, because neither a name's lookup nor the sign-in keeps to the client's limits.
        self._threads = ThreadPoolExecutor(2, thread_name_prefix="work-queue")
        self._left, self._ended = SEND_SECONDS, 0.0

    def send(self, kind: WorkKind, key: str, at: datetime | None = None) -> None:
        began = monotonic()
        if began - self._ended > _PAUSE_SECONDS:
            self._left = SEND_SECONDS
        call = self._threads.submit(self._send, kind, key, at)
        try:
            call.result(timeout=max(0.0, self._left))
        except TimeoutError:
            call.cancel()
            raise
        except ClientError as exc:
            log.warning("AWS refused a nudge: %s", exc.response["Error"]["Code"])
            raise
        finally:
            self._ended = monotonic()
            self._left -= self._ended - began

    def _send(self, kind: WorkKind, key: str, at: datetime | None) -> None:
        message = {
            "QueueUrl": self._url, "MessageBody": json.dumps({"kind": kind.value, "key": key}),
            # What a group may hold: at most 128 characters, letters, digits and punctuation.
            "MessageGroupId": quote(f"{kind.value}:{key}", safe=string.punctuation)[:128],
            "MessageDeduplicationId": uuid.uuid4().hex}
        now = datetime.now(UTC)
        if at is None or at <= now:
            self._sqs.send_message(**message)
            return
        # The full minute after it, so whatever was due within that minute is due when it runs.
        due = max(at.astimezone(UTC), now + _AHEAD) + _MINUTE - timedelta(microseconds=1)
        due = due.replace(second=0, microsecond=0)
        name = hashlib.sha256(f"{self._queue} {key}".encode()).hexdigest()[:32]
        try:
            self._scheduler.create_schedule(
                Name=f"{kind.value}-{name}-{due:%Y%m%dT%H%M}",
                ScheduleExpression=f"at({due:%Y-%m-%dT%H:%M:%S})",
                ScheduleExpressionTimezone="UTC", FlexibleTimeWindow={"Mode": "OFF"},
                ActionAfterCompletion="DELETE",
                Target={"Arn": _SEND_MESSAGE, "RoleArn": self._role,
                        "Input": json.dumps(message)})
        except self._scheduler.exceptions.ConflictException:
            log.debug("a schedule for this minute exists already")


def work_queue(settings: Any) -> QueueNudges | None:
    """The sender `[work_queue]` describes, or None without one."""
    return QueueNudges(settings.queue, settings.schedule_role) if settings.queue else None
