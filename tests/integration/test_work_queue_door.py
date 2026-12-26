"""From a bridge's event to Nora's reply by way of AWS's queue: what `nora work-door` puts on it is
what her door takes when AWS hands it back. AWS answers below its library's last step."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest
from botocore.awsrequest import AWSResponse, HeadersDict
from botocore.httpsession import URLLib3Session

from nora.app import public_door_process
from nora.app.public_door_process import PublicDoorProcess
from nora.config import load
from nora.infra.sql.work_nudges import nudges_of
from nora.infra.work_queue import QueueNudges
from nora.platform.bridge.intake import IntakeSettings
from tests.infra.test_work_queue import QUEUE, ROLE, URL
from tests.integration.portal_world import Echo
from tests.integration.test_work_door import make as make
from tests.integration.work_door_world import CREDENTIAL, KEY, message
from tests.unit.bedrock_wire import made_up_sign_in

pytestmark = pytest.mark.integration

TABLE = {"queue": QUEUE, "schedule_role": ROLE}


class _Body:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def stream(self, *_, **__):
        yield self._body


@pytest.fixture
def aws(monkeypatch, tmp_path) -> list[tuple[str, dict]]:
    """Each request's host and content, in order."""
    made_up_sign_in(monkeypatch, tmp_path)
    asked = []

    def send(_session, request):
        asked.append((urlsplit(request.url).hostname, json.loads(request.body)))
        return AWSResponse(request.url, 200, HeadersDict(), _Body(b"{}"))

    monkeypatch.setattr(URLLib3Session, "send", send)
    return asked


def _delivered(sent: dict) -> dict:
    """The event by which AWS starts a function for one message of a FIFO queue."""
    return {"Records": [{
        "messageId": "generated", "receiptHandle": "generated", "body": sent["MessageBody"],
        "attributes": {"ApproximateReceiveCount": "1", "MessageGroupId": sent["MessageGroupId"],
                       "MessageDeduplicationId": sent["MessageDeduplicationId"]},
        "messageAttributes": {}, "eventSource": "aws:sqs", "eventSourceARN": QUEUE,
        "awsRegion": "ap-southeast-1"}]}


async def test_a_message_as_aws_delivers_it_is_worked_on_unchanged(make, aws, tmp_path):
    world = make(work_queue=TABLE)
    async with world.door(Echo()) as door:
        bridge = IntakeSettings(door.private_url, CREDENTIAL).producer(tmp_path / "journal")
        await bridge.enqueue(message(41, "nora hello"))
        await bridge.close()
        rooms = [sent for host, sent in aws if host == "sqs.ap-southeast-1.amazonaws.com"
                 and json.loads(sent["MessageBody"])["kind"] == "room"]
        assert [sent["QueueUrl"] for sent in rooms] == [URL]
        assert json.loads(rooms[0]["MessageBody"]) == {"kind": "room", "key": KEY}
        assert await door.ask(_delivered(rooms[0])) == (200, {"state": "done"})
        assert world.bridge.spoken == ["reply-to-nora hello"]


@pytest.mark.parametrize("table", [{}, TABLE], ids=["no table", "table"])
async def test_the_public_door_sends_there_too_when_the_table_is_there(
    make, aws, monkeypatch, clean_pg_url, table,
):
    sends = []

    async def opened(_cfg, engine, **_):
        sends.append(nudges_of(engine))
        raise public_door_process.PublicDoorError("far enough")

    monkeypatch.setattr(public_door_process, "open_door_parts", opened)
    monkeypatch.setattr(  # what it refuses for want of identity services is not asked here
        public_door_process, "door_settings", lambda cfg: (cfg.api.public, clean_pg_url))
    process = PublicDoorProcess(load(make(work_queue=table).config))
    with pytest.raises(public_door_process.PublicDoorStartupError):
        await process.start()
    assert [type(nudges) for nudges in sends] == [QueueNudges if table else type(None)]
