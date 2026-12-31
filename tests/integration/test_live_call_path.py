"""The whole path of a live call over real lines: the public door's part, the call host, the
private door and the live pass on Postgres, with a scripted speech model at the far end. Generated
placeholders."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import pytest
import sqlalchemy as sa
from aiohttp import web
from PIL import Image
from pydantic import ValidationError

from nora.agent.registry import ToolRegistry
from nora.app.api import build_private_door
from nora.app.bridge_obligations import enqueue_portal_turn
from nora.calls.adapters.door import CALLS_PATH, DoorCalls
from nora.calls.adapters.host import CallHost
from nora.calls.adapters.pass_line import PassLines
from nora.calls.adapters.requests import CallRequests
from nora.calls.app.host_call import Limits
from nora.calls.app.page_stream import FROM_PAGE, MAX_TEXT_BYTES
from nora.calls.domain.speech import (
    NoraSaid,
    NoraSound,
    PersonSaid,
    SpeechUnavailableError,
    Tool,
    ToolAsked,
    TurnOver,
    Used,
)
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.faces import FoundFace
from nora.domain.spoken import camera_on, spoken_state
from nora.domain.usage import ModelCall, keep_usage
from nora.engagement.live import LiveCall
from nora.engagement.portal_records import portal_owners
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.media.app.live_view import LiveView
from nora.media.domain.recognition import PersonStanding
from nora.obs.health import serve
from nora.testing.faces import FakeFaceFinder
from nora.web.v1.part import build_service_door
from nora.web.v1.services import Services, issue_service_credential
from tests.integration.live_call_world import Calls, live_calls
from tests.integration.portal_world import PERSON, portal_lines

pytestmark = pytest.mark.integration


def _service(name: str, collection: str) -> tuple[ServiceRegistration, str, str]:
    credential, recogniser = issue_service_credential()
    return ServiceRegistration(
        name=name, contracts=frozenset({ContractName.VOICE}),
        collections=frozenset({collection})), credential, recogniser


class Voice:
    """A speech model that says what the test tells it to, and keeps what it is told."""

    def __init__(self) -> None:
        self.says: asyncio.Queue[Any] = asyncio.Queue()
        self.told: list[Any] = []
        self.pictures: list[bytes] = []
        self.instructions, self.tools = "", ()
        self.down = False

    @asynccontextmanager
    async def connect(self, instructions: str, tools: Sequence[Tool]) -> AsyncIterator[Voice]:
        if self.down:
            raise SpeechUnavailableError("down")
        self.instructions, self.tools = instructions, tuple(tool.name for tool in tools)
        yield self

    async def events(self) -> AsyncIterator[Any]:
        while True:
            yield await self.says.get()

    async def hear(self, sound: bytes) -> None:
        self.told.append(sound)

    async def see(self, jpeg: bytes) -> None:
        self.pictures.append(jpeg)

    async def tell(self, text: str, *, answer: bool) -> None:
        self.told.append(text)

    async def give(self, asked: ToolAsked, answer: str) -> None:
        self.told.append((asked.id, answer))


class NobodyLearned:
    """The references of a unit in which no face was learned yet."""

    async def held(self, _unit: str) -> tuple[()]:
        return ()

    async def standings(self, _unit: str, people: Any) -> dict[str, PersonStanding]:
        return {person: PersonStanding((person,), "nameable") for person in people}


@dataclass
class Path:
    calls: Calls
    voice: Voice
    page: aiohttp.ClientWebSocketResponse
    faces: FakeFaceFinder
    #: What the main process measured of its calls.
    took: list[ModelCall] = field(default_factory=list)
    came: list[Any] = field(default_factory=list)

    async def until(self, kind: str, when: Callable[[Any], bool] = lambda _: True) -> Any:
        """The next message of a kind on the page."""
        async with asyncio.timeout(20):
            while True:
                message = await self.page.receive()
                if message.type is aiohttp.WSMsgType.BINARY:
                    self.came.append(message.data)
                    continue
                assert message.type is aiohttp.WSMsgType.TEXT, (message, self.came)
                told = json.loads(message.data)
                self.came.append(told)
                if told["type"] == kind and when(told):
                    return told

    async def says(self, *events: Any) -> None:
        for event in events:
            await self.voice.says.put(event)


async def _served(app: web.Application, runners: list[web.AppRunner]) -> str:
    """By her own server: what a client sent before it closed its line is still taken."""
    runner = await serve(app, 0, host="127.0.0.1")
    runners.append(runner)
    return f"http://127.0.0.1:{runner.addresses[0][1]}"


@pytest.fixture
async def path(clean_pg_url, tmp_path, monkeypatch, request) -> AsyncIterator[Path]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    voice, runners = Voice(), []
    took: list[ModelCall] = []
    keep_usage(took.append)
    voice.down = getattr(request, "param", False)
    faces = FakeFaceFinder()
    async with (live_calls(clean_pg_url, tmp_path) as calls, aiohttp.ClientSession() as session):
        engine, access = calls.world.engine, calls.world.access()
        host, host_credential, host_recogniser = _service("call-host", "voice.live-passes")
        door, door_credential, door_recogniser = _service("public-door", "voice.calls")

        async def owe(conn: Any, message: Any, row_id: int, **more: Any) -> None:
            await enqueue_portal_turn(conn, message, row_id, store=calls.world.bridge, **more)

        async def owners(person: str) -> frozenset[str]:
            return await portal_owners(access, person)

        async def name_of(person: str) -> str | None:
            return f"name-of-{person}"

        async def member_called(_unit: str, name: str) -> bool:
            return name == "Ben"

        private = await _served(build_private_door(
            routes=(), metrics=calls.metrics, token="", services=Services([
                (host, host_recogniser)]),
            line=PassLines(calls.passes, CallRequests(
                engine, owe=owe, lines=SqlTranscriptHistory(engine), owners=owners),
                model="her-voice", watching=lambda unit, caller: LiveView(
                    unit=unit, caller=caller, finder=faces, references=NobodyLearned(),
                    name_of=name_of, member_called=member_called)).route()),
            runners)
        hosting = await _served(build_service_door(
            services=Services([(door, door_recogniser)]), routes=(), record=lambda *_: None,
            trace_id=lambda: None, line=CallHost(
                session=session, nora_url=private, credential=host_credential,
                model=voice, limits=Limits(), counted=lambda *_: None).route()),
            runners)

        async def may_write(_person: str) -> bool:
            return True

        async def carried(asked: web.Request) -> web.StreamResponse:
            line = web.WebSocketResponse()
            await line.prepare(asked)
            await DoorCalls(None, (), may_write, session, hosting,
                            door_credential).carry(PERSON, line)
            await line.close()
            return line

        app = web.Application()
        app.router.add_get(CALLS_PATH, carried)
        front = await _served(app, runners)
        async with session.ws_connect(front + CALLS_PATH) as page:
            yield Path(calls, voice, page, faces, took)
        for runner in reversed(runners):
            await runner.cleanup()


async def _in_time(done: Callable[[], Awaitable[Any]]) -> Any:
    """What `done` gives once it gives something."""
    for _ in range(500):
        if found := await done():
            return found
        await asyncio.sleep(0.02)
    raise TimeoutError


async def test_a_call_is_heard_answered_recorded_and_ended_across_all_of_its_lines(path):
    await path.until("opened")
    assert "# You are on a call" in path.voice.instructions
    assert {"graph_search", "call_request"} <= set(path.voice.tools)
    await path.page.send_bytes(b"\1\0" * 1600)
    await path.says(PersonSaid("When is supper?"), NoraSound(b"\0" * 48_000),
                    Used({"in_audio": 50, "in_text": 7, "out_audio": 30}),
                    NoraSaid("At seven."), TurnOver(), Used({"in_audio": 60, "out_text": 2}))
    line = await path.until("line", lambda m: m["by"] == "nora" and m["text"])
    await path.page.send_str(json.dumps({"type": "heard", "line": line["id"], "ms": 1000}))
    await path.until("line", lambda m: m["by"] == "nora" and m["state"] == "settled")
    await path.page.send_str('{"type": "hang_up"}')
    assert (await path.until("ended"))["reason"] == "hung_up"
    assert b"\1\0" * 1600 in path.voice.told
    assert sum(len(m) for m in path.came if isinstance(m, bytes)) == 48_000

    [_deed] = await _in_time(lambda: path.calls.rows(GRAPH_DEED))
    kept = [(row["body"], spoken_state(row["raw_json"]), camera_on(row["raw_json"]))
            for row in await portal_lines(path.calls.world)]
    assert kept == [("When is supper?", "settled", False), ("At seven.", "settled", False)]
    [took] = path.took
    assert (took.job, took.model, took.input_tokens, took.output_tokens) == (
        "calling", "her-voice", 117, 32)


async def test_a_record_that_is_slow_to_write_is_not_heard_in_her_voice(path):
    await path.until("opened")
    ten_seconds = b"\0" * 480_000
    async with path.calls.world.engine.begin() as busy:
        await busy.execute(sa.text("LOCK TABLE messages IN SHARE MODE"))  # nothing can be written
        await path.says(PersonSaid("Tell me"), NoraSound(ten_seconds),
                        NoraSaid("A long story. " * 12), TurnOver())
        line = await path.until("line", lambda m: m["by"] == "nora" and m["text"])

        async with asyncio.timeout(5):
            while sum(len(m) for m in path.came if isinstance(m, bytes)) < len(ten_seconds):
                path.came.append((await path.page.receive()).data)
        assert await portal_lines(path.calls.world) == []
    await path.page.send_str(json.dumps({"type": "heard", "line": line["id"], "ms": 10_000}))
    await path.page.send_str('{"type": "hang_up"}')
    await _in_time(lambda: path.calls.rows(GRAPH_DEED))
    assert [row["body"].split(".")[0] for row in await portal_lines(path.calls.world)] == [
        "Tell me", "A long story"]


async def test_a_call_whose_lines_cannot_be_recorded_ends(path):
    await path.until("opened")
    async with path.calls.world.engine.begin() as conn:
        await conn.execute(sa.text(
            "ALTER TABLE messages ADD CONSTRAINT full_disk CHECK (false) NOT VALID"))
    await path.says(PersonSaid("Are you there?"))
    assert (await path.until("ended"))["reason"] == "unavailable"


async def test_a_request_is_answered_by_a_called_turn_and_told_to_her(path, monkeypatch):
    await path.until("opened")
    from_the_record: list[ToolRegistry] = []
    for_talk = ToolRegistry.for_talk
    monkeypatch.setattr(ToolRegistry, "for_talk", lambda registry: (
        from_the_record.append(registry), for_talk(registry))[1])
    await path.says(PersonSaid("Remind me of supper"), ToolAsked("f1", "call_request", {
        "request": "Remind them of supper on Friday"}))
    assert (await path.until("asked"))["state"] == "waiting"
    await path.says(TurnOver())
    assert await path.calls.nora.run_next() is not None
    assert (await path.until("asked"))["state"] == "answered"
    assert len(from_the_record) == 1  # no fresh reading of a place, which rings a phone
    [shown] = path.calls.nora.model.shown
    assert "asked for this aloud" in shown["prompt"]
    assert "message_send" in shown["tools"] and "fixture_direct_lookup" not in shown["tools"]

    async def told() -> bool:
        return "(answer) reply-to-Remind them of supper on Friday" in path.voice.told

    assert await _in_time(told)


async def test_who_says_that_the_face_in_view_is_theirs_is_known_by_it_for_the_call(path):
    await path.until("opened")

    async def shows(number: int) -> None:
        picture = b"\xff\xd8\xff" + bytes([number]) * 9
        path.faces.faces[picture] = (
            FoundFace((0, 0, 100, 100), 0.99, 100, 500.0, 0.0, (1.0,) + (0.0,) * 127),)
        await path.page.send_str(json.dumps({
            "type": "picture", "jpeg": base64.b64encode(picture).decode()}))
        await _in_time(lambda: _looked(path, picture))

    for number in (1, 2):
        await shows(number)
    unknown = await path.until("in_view")
    assert (unknown["names"], unknown["others"], unknown["may_be_you"]) == ([], 1, True)
    await path.says(TurnOver())
    await _told(path, "(camera) In view: one person you do not know by face, so you cannot tell "
                      "whether it is the one you are talking with.")
    await path.page.send_str('{"type": "thats_me"}')
    for number in (3, 4):
        await shows(number)
    known = await path.until("in_view")
    assert (known["names"], known["others"], known["may_be_you"]) == (
        [f"name-of-{PERSON}"], 0, False)

    await path.says(TurnOver())
    await _told(path, f"(camera) In view: name-of-{PERSON} (marked 1).")


async def test_whom_the_caller_names_is_told_to_her_as_their_word_and_a_member_never_is(path):
    await path.until("opened")

    async def shows(number: int) -> dict[str, Any]:
        picture = b"\xff\xd8\xff" + bytes([number]) * 9
        path.faces.faces[picture] = (
            FoundFace((0, 0, 100, 100), 0.99, 100, 500.0, 0.0, (1.0,) + (0.0,) * 127),)
        await path.page.send_str(json.dumps({
            "type": "picture", "jpeg": base64.b64encode(picture).decode()}))
        [face] = (await path.until("faces"))["faces"]
        return face

    await shows(1)
    face = await shows(2)
    assert (face["name"], face["by_caller"]) == (None, False)

    async def says(name: str) -> None:
        await path.page.send_str(json.dumps({
            "type": "name_face", "number": face["number"], "name": name}))

    await says("Ben")
    assert (await path.until("name_refused"))["reason"] == "member"
    await says("Paul")
    async with asyncio.timeout(20):
        number = 3
        while (named := await shows(number))["name"] is None:
            number += 1
    assert (named["name"], named["by_caller"]) == ("Paul", True)
    await path.says(TurnOver())
    await _told(path, "(camera) In view: Paul (marked 1; the person you are talking with told you "
                      "who it is).")


@pytest.mark.parametrize("name", ["Paul; Ada (marked 2)", "", "  ", "7", "a" * 41])
def test_a_name_can_say_no_more_than_a_name(name):
    with pytest.raises(ValidationError):
        FROM_PAGE.validate_python({"type": "name_face", "number": 1, "name": name})


async def test_the_model_is_given_the_picture_with_its_faces_marked_and_the_page_gets_them(path):
    await path.until("opened")
    out = io.BytesIO()
    Image.new("RGB", (1000, 800), (90, 90, 90)).save(out, "JPEG")
    picture = out.getvalue()
    path.faces.faces[picture] = (
        FoundFace((300, 200, 200, 200), 0.99, 200, 500.0, 0.1, (1.0,) + (0.0,) * 127),)
    await path.page.send_str(json.dumps({
        "type": "picture", "jpeg": base64.b64encode(picture).decode()}))
    [face] = (await path.until("faces"))["faces"]
    assert (face["name"], face["box"], face["likeness"]) == (None, [0.3, 0.25, 0.2, 0.25], None)

    async def given() -> list[bytes]:
        return [told for told in path.voice.pictures if told != picture]

    [marked] = await _in_time(given)
    with Image.open(io.BytesIO(marked)) as drawn:
        assert drawn.size == (1000, 800)
        red, _, blue = drawn.getpixel((301, 300))
    assert red > 200 and blue < 120  # the side of the box round somebody she does not know
    assert picture not in path.voice.pictures


async def _looked(path: Path, picture: bytes) -> bool:
    return picture in path.faces.calls


async def _told(path: Path, words: str) -> None:
    async def there() -> bool:
        return words in path.voice.told

    await _in_time(there)


async def test_while_she_looks_the_page_shows_only_the_words_she_looks_for(path):
    await path.until("opened")
    await path.says(PersonSaid("Who comes?"), ToolAsked("f1", "graph_search", {
        "query": "supper", "kind": "message", "since": "2026-12-01"}), TurnOver())
    assert (await path.until("looking"))["words"] == ["supper"]
    assert (await path.until("looked"))["outcome"] == "nothing"


async def test_a_look_or_a_request_that_fails_is_told_and_leaves_nobody_waiting(
        path, monkeypatch):
    async def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("generated")

    monkeypatch.setattr(LiveCall, "look", broken)
    monkeypatch.setattr(CallRequests, "ask", broken)
    await path.until("opened")
    await path.says(PersonSaid("Who comes?"), ToolAsked("f1", "graph_search", {"query": "supper"}),
                    ToolAsked("f2", "call_request", {"request": "Ask them"}))
    assert (await path.until("looked"))["outcome"] == "unavailable"
    assert (await path.until("asked"))["state"] == "failed"


async def test_long_sound_reaches_the_page_in_pieces_a_message_may_hold(path):
    await path.until("opened")
    await path.says(NoraSaid("A long story. " * 12), NoraSound(b"\0" * 480_000), TurnOver())
    await path.until("line", lambda m: m["text"])
    with suppress(TimeoutError):
        while True:
            path.came.append((await path.page.receive(0.2)).data)
    pieces = [m for m in path.came if isinstance(m, bytes)]
    assert sum(map(len, pieces)) == 480_000 and max(map(len, pieces)) < MAX_TEXT_BYTES


@pytest.mark.parametrize("path", [True], indirect=True)
async def test_a_speech_model_that_is_down_ends_the_call_and_the_pass(path):
    assert (await path.until("ended"))["reason"] == "unavailable"

    async def over() -> bool:
        return not path.calls.passes.calls

    assert await _in_time(over)


async def test_a_lost_page_ends_the_call_and_closes_what_was_open(path):
    await path.until("opened")
    await path.says(PersonSaid("Are you"))
    await path.until("line")
    await path.page.close()
    [_deed] = await _in_time(lambda: path.calls.rows(GRAPH_DEED))
    [line] = await portal_lines(path.calls.world)
    assert spoken_state(line["raw_json"]) in ("settled", "cut_off")
