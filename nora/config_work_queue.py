"""`[work_queue]`: the queue that starts Nora for her work where she runs without loops."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, model_validator

_QUEUE = re.compile(r"arn:aws:sqs:[a-z0-9-]+:\d{12}:[A-Za-z0-9_-]{1,75}\.fifo")
_ROLE = re.compile(r"arn:aws:iam::\d{12}:role/[\w+=,.@/-]+", re.ASCII)


class WorkQueueConfig(BaseModel):
    """Empty: nothing is sent. The queue's ARN names its region and its account too."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    queue: str = ""
    schedule_role: str = ""

    @model_validator(mode="after")
    def _names_both(self) -> WorkQueueConfig:
        if not self.queue and not self.schedule_role:
            return self
        if not _QUEUE.fullmatch(self.queue):
            raise ValueError("[work_queue] queue must be the ARN of an Amazon SQS FIFO queue")
        if not _ROLE.fullmatch(self.schedule_role):
            raise ValueError("[work_queue] schedule_role must be the ARN of an IAM role")
        return self
