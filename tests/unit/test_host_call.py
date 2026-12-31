"""One live call at the call host, between a scripted page, live pass and speech model, on a clock
the test moves (docs/design/voice/live-call.md)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest

from nora.calls.app.host_call import HostCall, Limits
from nora.calls.app.page_stream import (
    CameraOff,
    FaceInView,
    Faces,
    HangUp,
    Heard,
    InView,
    NameFace,
    Picture,
    Stay,
    ThatsMe,
)
from nora.calls.app.pass_stream import (
    LookAnswer,
    LookShown,
    PassEnded,
    PeopleInView,
    PictureFaces,
    Read,
    RequestState,
    StopLine,
)
from nora.calls.domain.her_line import SECOND, HerLine
from nora.calls.domain.recall import worth_asking
from nora.calls.domain.speech import (
    Interrupted,
    NoraSaid,
    NoraSound,
    PersonSaid,
    PersonSpeaking,
    ToolAsked,
    ToolsDropped,
    TurnOver,
)

END = object()


class _End:
    """One end of a line: what the test puts in comes out in order, and what is told is kept."""

    def __init__(self) -> None:
        self.come: asyncio.Queue[Any] = asyncio.Queue()
        self.told: list[Any] = []

    async def messages(self) -> AsyncIterator[Any]:
        while (told := await self.come.get()) is not END:
            yield told

    events = messages


class _Page(_End):
    sound = 0

    async def say(self, message: Any) -> None:
        self.told.append(message)

    async def play(self, sound: bytes) -> None:
        self.sound += len(sound)


class _Pass(_End):
    """Reads her words at once, unless the test wants to say when."""

    reads = True

    async def tell(self, message: Any) -> None:
        self.told.append(message)
        if self.reads and message.type == "said" and message.by == "nora":
            self.come.put_nowait(Read(line=message.line))


class _Speech(_End):
    async def hear(self, sound: bytes) -> None:
        self.told.append(sound)

    async def see(self, jpeg: bytes) -> None:
        self.told.append(("picture", jpeg))

    async def tell(self, text: str, *, answer: bool) -> None:
        self.told.append((text, answer))

    async def give(self, asked: ToolAsked, answer: str) -> None:
        self.told.append((asked.id, answer))


class _Call:
    def __init__(self, **changes: Any) -> None:
        self.page, self.held, self.speech = _Page(), _Pass(), _Speech()
        self.now = 1000.0
        self._tick: asyncio.Queue[None] = asyncio.Queue()
        self.late = asyncio.Event()
        self.host = HostCall(
            page=self.page, held=self.held, speech=self.speech, limits=Limits(),
            recalls=changes.pop("recalls", False), knows_faces=changes.pop("knows_faces", False),
            mark=self._mark,
            clock=lambda: self.now, sleep=self._sleep,
            today=lambda: datetime(2026, 12, 27, 13, 0, tzinfo=UTC))
        self.running: asyncio.Task[Any] = asyncio.create_task(self.host.run())

    async def _sleep(self, seconds: float) -> None:
        await (self.late.wait() if seconds == Limits().unmarked else self._tick.get())

    def _mark(self, jpeg: bytes, faces: Any) -> bytes:
        if faces[0].name == "broken":
            raise OSError
        return jpeg + b" marked " + faces[0].name.encode()

    async def looked_at(self, number: int, *names: str) -> None:
        """The pass says who is in the picture that came with this number."""
        self.held.come.put_nowait(PictureFaces(number=number, faces=Faces(
            took_seconds=0.03, faces=[FaceInView(by_caller=False,
                number=1, name=name, box=(0.1, 0.1, 0.2, 0.2), joined="new", pictures=2,
                steady=None, likeness=None, score=0.9, turn=0.0, sharpness=90.0, size=80)
                for name in names])))
        await asyncio.sleep(0.05)  # it is drawn in a thread
        await self.settle()

    def pictures(self) -> list[bytes]:
        return [told[1] for told in self.speech.told if told[0] == "picture"]

    async def settle(self) -> None:
        for _ in range(30):
            await asyncio.sleep(0)

    async def says(self, *events: Any) -> None:
        for event in events:
            self.speech.come.put_nowait(event)
        await self.settle()

    async def passes(self, *seconds: float) -> None:
        for each in seconds:
            self.now += each
            self._tick.put_nowait(None)
            await self.settle()

    def shown(self, kind: str) -> list[Any]:
        return [m for m in self.page.told if m.type == kind]

    def written(self, kind: str) -> list[Any]:
        return [m for m in self.held.told if m.type == kind]


@pytest.fixture
async def call() -> AsyncIterator[_Call]:
    made = _Call()
    await made.settle()
    yield made
    made.running.cancel()
    await asyncio.gather(made.running, return_exceptions=True)


def _sound(seconds: float) -> NoraSound:
    return NoraSound(b"\0" * int(seconds * SECOND))


async def test_a_call_opens_and_both_lines_reach_the_page_and_the_record(call):
    assert call.shown("opened") and call.speech.told == [("(The call has connected.)", True)]
    await call.says(PersonSpeaking(True), PersonSaid("Where "), PersonSaid("is it?"),
                    PersonSpeaking(False), _sound(1), NoraSaid("By the quay."), TurnOver())
    assert [(m.by, m.text) for m in call.written("said")] == [
        ("person", "Where "), ("person", "Where is it?"), ("nora", "By the quay.")]
    call.page.come.put_nowait(Heard(type="heard", line=call.written("said")[-1].line, ms=1000))
    await call.settle()
    assert [(m.text, m.cut_off, m.heard) for m in call.written("line_ended")] == [
        (None, False, True), ("By the quay.", False, True)]
    assert [(m.by, m.text) for m in call.shown("line") if m.state == "settled"] == [
        ("person", "Where is it?"), ("nora", "By the quay.")]


async def test_sound_runs_no_further_than_a_short_way_ahead_of_words_that_were_read(call):
    call.held.reads = False
    await call.says(_sound(10), NoraSaid(SENTENCE * 2))
    assert call.page.sound == 3 * SECOND
    call.held.come.put_nowait(Read(line=call.written("said")[-1].line))
    await call.settle()
    assert call.page.sound == 10 * SECOND


async def test_speech_nobody_could_read_in_time_stops_and_twice_ends_the_call(call):
    call.held.reads = False
    await call.says(_sound(10), NoraSaid("Well"))
    await call.passes(3.5)
    assert call.shown("stop")
    await call.says(_sound(1), NoraSaid(" never"))
    assert call.page.sound == 3 * SECOND  # nothing more of that turn
    await call.says(TurnOver(), _sound(10))
    await call.passes(3.5)
    assert await call.running == "stopped"


SENTENCE = "我已經幫你安排好提醒，星期五放工之後會提你去買餸。"  # 4.4 s of her voice


async def test_words_that_all_come_before_their_sound_let_all_of_it_be_heard(call):
    await call.says(_sound(0.1), NoraSaid(SENTENCE), _sound(4.3), TurnOver())
    assert call.page.sound == int(4.4 * SECOND)
    await call.passes(3.5)
    assert not call.shown("stop")


async def test_sound_far_longer_than_the_words_that_were_read_is_still_stopped(call):
    await call.says(_sound(0.1), NoraSaid("Well."), _sound(20), TurnOver())
    assert call.page.sound < 4 * SECOND
    await call.passes(3.5)
    assert call.shown("stop")
    # That turn was over, so what she says next is heard.
    await call.says(PersonSaid("What?"), _sound(1), NoraSaid("Sorry."), TurnOver())
    assert call.shown("line")[-1].text == "Sorry."


async def test_an_early_word_lets_no_long_sound_that_came_before_it_be_heard(call):
    await call.says(_sound(30), NoraSaid("Well."))
    assert call.page.sound < 7 * SECOND
    await call.passes(3.5)
    assert call.shown("stop")


async def test_sound_that_goes_on_between_two_waits_is_not_late(call):
    call.held.reads = False
    await call.says(_sound(4), NoraSaid(SENTENCE))
    await call.passes(2.5)
    call.held.come.put_nowait(Read(line=call.written("said")[-1].line))
    await call.says(_sound(8))
    await call.passes(1.0)
    assert not call.shown("stop")


async def test_how_long_she_was_waited_for_and_every_hole_in_her_voice_are_counted(call):
    await call.says(PersonSpeaking(True), PersonSaid("Where?"), PersonSpeaking(False))
    call.now += 1.5
    await call.says(_sound(1), NoraSaid("By"))
    call.now += 1.0
    await call.says(_sound(1), NoraSaid(" the"))  # just in time
    call.now += 1.4
    await call.says(_sound(1), NoraSaid(" quay."), TurnOver())
    assert call.host.answered_after == [1.5]
    assert call.host.holes == [pytest.approx(0.4)]
    call.now += 1.0 + 1.7
    call.page.come.put_nowait(Heard(type="heard", line=call.written("said")[-1].line, ms=3000))
    await call.settle()
    assert call.host.told_after == [pytest.approx(1.7 + 0.4)]


async def test_a_line_that_never_sounded_says_nothing_of_how_far_the_page_is(call):
    await call.says(NoraSaid("Well."), TurnOver())
    assert call.shown("line")[-1].text == "Well."  # read, so shown, with or without a sound
    call.page.come.put_nowait(Heard(type="heard", line=call.written("said")[-1].line, ms=0))
    await call.settle()
    assert [m.heard for m in call.written("line_ended")] == [False]
    assert call.host.told_after == []


async def test_what_was_heard_so_far_is_told_as_it_grows(call):
    await call.says(_sound(2), NoraSaid("At seven by the quay"), _sound(3),
                    NoraSaid(" and bring a coat"))
    await call.passes(0.5, 1.0, 0.0)
    first, then = [told.text for told in call.written("heard_so_far")]
    assert "At seven by the quay".startswith(then) and then.startswith(first) and first


async def test_cut_off_early_only_the_words_there_was_time_for_were_said(call):
    await call.says(_sound(0.1), NoraSaid(SENTENCE), _sound(1.9), PersonSpeaking(True),
                    Interrupted())
    line = call.written("said")[-1].line
    call.page.come.put_nowait(Heard(type="heard", line=line, ms=2000))
    await call.settle()
    [ended] = call.written("line_ended")
    assert ended.cut_off and 5 <= len(ended.text) <= 14 and SENTENCE.startswith(ended.text)


async def test_speaking_over_a_line_whose_turn_is_over_stops_it_too(call):
    await call.says(_sound(0.1), NoraSaid(SENTENCE), _sound(4.3), TurnOver())
    await call.passes(1.0)
    await call.says(PersonSpeaking(True))
    assert call.shown("stop")
    await call.says(PersonSaid("Wait"), PersonSpeaking(False), _sound(1), NoraSaid("Yes?"))
    assert call.shown("line")[-1].text == "Yes?"


async def test_speaking_over_a_line_she_is_still_making_stops_it_at_once(call):
    await call.says(_sound(1), NoraSaid("At seven by the quay"), PersonSpeaking(True))
    assert call.shown("stop")
    await call.says(_sound(1), NoraSaid(" and bring a coat"))
    assert call.page.sound == SECOND  # nothing more of that turn is heard
    await call.says(TurnOver(), PersonSaid("Wait"), PersonSpeaking(False), _sound(1),
                    NoraSaid("Yes?"))
    assert call.shown("line")[-1].text == "Yes?"
    assert not call.running.done()


async def test_words_that_may_not_be_said_stop_the_sound_and_are_never_shown(call):
    call.held.reads = False
    await call.says(_sound(1), NoraSaid("The key is "), NoraSaid("SECRET"))
    line = call.written("said")[-1].line
    call.held.come.put_nowait(Read(line=line))
    call.held.come.put_nowait(StopLine(line=line))
    await call.settle()
    call.page.come.put_nowait(Heard(type="heard", line=line, ms=1000))
    await call.settle()
    assert call.shown("stop")
    assert not [m for m in call.shown("line") if "SECRET" in m.text]
    [ended] = call.written("line_ended")
    assert ended.cut_off and "SECRET" not in ended.text


async def test_being_spoken_over_keeps_only_what_was_heard(call):
    await call.says(_sound(1), NoraSaid("At seven by the quay"), _sound(1),
                    NoraSaid(" and bring a coat"), PersonSpeaking(True), Interrupted())
    line = call.written("said")[-1].line
    call.page.come.put_nowait(Heard(type="heard", line=line, ms=1000))
    await call.settle()
    [ended] = call.written("line_ended")
    assert (ended.text, ended.cut_off) == ("At seven by the quay", True)
    await call.says(TurnOver(), PersonSaid("Wait"))
    assert call.written("said")[-1].text == "Wait"


async def test_a_page_that_says_nothing_of_what_was_heard_does_not_leave_a_line_open(call):
    await call.says(_sound(2), NoraSaid("At seven."), TurnOver())
    await call.passes(1.0)
    assert not call.written("line_ended")
    await call.passes(1.0, 4.5)
    [ended] = call.written("line_ended")
    assert (ended.text, ended.cut_off) == ("At seven.", False)


async def test_a_look_goes_to_the_pass_and_its_answer_to_the_model(call):
    await call.says(PersonSaid("Who comes?"),
                    ToolAsked("f1", "graph_search", {"exact_terms": ["supper"]}), TurnOver())
    [asked] = call.written("look_up")
    assert (asked.name, asked.arguments) == ("graph_search", {"exact_terms": ["supper"]})
    call.held.come.put_nowait(LookShown(id=asked.id, words=["supper"]))
    call.held.come.put_nowait(LookAnswer(id=asked.id, outcome="found", said="Ada", words=[]))
    await call.settle()
    assert ("f1", "Ada") in call.speech.told
    assert [m.type for m in call.page.told if m.type.startswith("look")] == ["looking", "looked"]


async def test_she_answers_after_a_few_looks_and_may_look_again_for_the_next_one(call):
    async def looks(first: int, most: int) -> int:
        """How many of `most` looks in a row were made."""
        before = len(call.written("look_up"))
        for n in range(first, first + most):
            await call.says(ToolAsked(f"f{n}", "graph_search", {"query": "supper"}), TurnOver())
            for asked in call.written("look_up")[before:]:
                call.held.come.put_nowait(
                    LookAnswer(id=asked.id, outcome="nothing", said="none", words=[]))
            await call.settle()
        return len(call.written("look_up")) - before

    await call.says(PersonSaid("Who comes?"))
    assert await looks(0, 9) == 6
    assert "did not find it" in dict(t for t in call.speech.told if t[0] == "f8")["f8"]
    await call.says(_sound(1), NoraSaid("I found nothing."), TurnOver(), PersonSaid("And Ben?"))
    assert await looks(20, 2) == 2


async def test_a_look_that_is_not_wanted_any_more_is_dropped(call):
    await call.says(ToolAsked("f1", "graph_search", {}), ToolsDropped(("f1",)))
    [asked] = call.written("look_up")
    assert [m.id for m in call.written("drop_look")] == [asked.id]
    call.held.come.put_nowait(LookAnswer(id=asked.id, outcome="found", said="late", words=[]))
    await call.settle()
    assert ("f1", "late") not in call.speech.told


async def test_a_request_is_taken_at_once_and_its_answer_is_said_when_the_talk_rests(call):
    await call.says(PersonSaid("Remind me"), ToolAsked("f1", "call_request", {
        "request": "Remind Ada of supper on Friday"}))
    [asked] = call.written("request")
    call.held.come.put_nowait(RequestState(id=asked.id, state="waiting"))
    await call.settle()
    assert ("f1", '{"status": "taken"}') in call.speech.told
    await call.says(_sound(1), NoraSaid("I'll see to it."))
    call.held.come.put_nowait(RequestState(id=asked.id, state="answered", text="Done: Friday."))
    await call.settle()
    assert ("(answer) Done: Friday.", True) not in call.speech.told  # it would cut her off
    await call.says(TurnOver())
    assert ("(answer) Done: Friday.", True) in call.speech.told
    assert [m.state for m in call.shown("asked")] == ["waiting", "answered"]


async def test_her_memory_is_asked_about_what_was_said_unless_she_looked():
    call = _Call(recalls=True)
    await call.settle()
    await call.says(PersonSaid("Remember the lighthouse trip?"), _sound(1), NoraSaid("Yes!"),
                    TurnOver())
    [asked] = call.written("look_up")
    assert asked.arguments == {"exact_terms": ["Remember", "lighthouse", "trip"],
                               "until": "2026-12-27T13:00:00+00:00"}  # nothing of this call
    call.held.come.put_nowait(LookAnswer(id=asked.id, outcome="found", said="rows", words=[]))
    await call.settle()
    assert ("(from memory) rows", False) in call.speech.told
    assert not call.shown("looked")  # nobody asked for it
    call.running.cancel()


async def test_a_picture_goes_to_the_model_and_to_the_pass_only_where_faces_are_known():
    for knows in (False, True):
        call = _Call(knows_faces=knows)
        await call.settle()
        call.page.come.put_nowait(Picture(type="picture", jpeg="/9j/4AAQ"))
        call.page.come.put_nowait(ThatsMe(type="thats_me"))
        call.page.come.put_nowait(NameFace(type="name_face", number=3, name="Paul"))
        call.page.come.put_nowait(CameraOff(type="camera_off"))
        await call.settle()
        # With the camera off, one that still waited for its marks is not given at all.
        assert call.pictures() == ([] if knows else [b"\xff\xd8\xff\xe0\x00\x10"])
        assert [m.type for m in call.held.told] == (
            ["seen", "own_face", "face_named", "unseen"] if knows else [])
        call.running.cancel()


A_PICTURE = b"\xff\xd8\xff\xe0\x00\x10"


@pytest.fixture
async def seeing() -> AsyncIterator[_Call]:
    made = _Call(knows_faces=True)
    made.page.come.put_nowait(Picture(type="picture", jpeg="/9j/4AAQ"))
    await made.settle()
    yield made
    made.running.cancel()
    await asyncio.gather(made.running, return_exceptions=True)


async def test_the_record_is_told_with_all_words_whether_the_camera_is_on(call):
    await call.says(PersonSaid("Hello"), _sound(1), NoraSaid("Hi."), TurnOver())
    call.page.come.put_nowait(Picture(type="picture", jpeg="AAAA"))
    await call.settle()
    await call.says(PersonSaid("And now?"), _sound(1), NoraSaid("I see."), TurnOver())
    call.page.come.put_nowait(CameraOff(type="camera_off"))
    await call.settle()
    await call.says(PersonSaid("Now?"))
    assert [(m.text, m.camera) for m in call.written("said")] == [
        ("Hello", False), ("Hi.", False), ("And now?", True), ("I see.", True), ("Now?", False)]


async def test_a_picture_waits_for_its_marks_and_is_given_once_with_them(seeing):
    assert seeing.pictures() == [] and seeing.written("seen")[0].number == 1
    await seeing.looked_at(1, "Ada")
    seeing.late.set()
    await seeing.settle()
    assert seeing.pictures() == [A_PICTURE + b" marked Ada"]
    assert (len(seeing.host.marked_after), seeing.host.plain) == (1, 0)
    assert [face.name for face in seeing.shown("faces")[0].faces] == ["Ada"]


async def test_a_picture_whose_marks_are_late_goes_plain_and_never_twice(seeing):
    seeing.late.set()
    await seeing.settle()
    await seeing.looked_at(1, "Ada")
    assert seeing.pictures() == [A_PICTURE]
    assert seeing.shown("faces")  # the page shows them nevertheless
    assert (seeing.host.marked_after, seeing.host.plain) == ([], 1)


async def test_marks_are_never_drawn_on_another_picture_than_their_own(seeing):
    seeing.page.come.put_nowait(Picture(type="picture", jpeg="/9j/4AAR"))
    await seeing.settle()
    assert seeing.pictures() == [A_PICTURE]  # overtaken, so plain
    await seeing.looked_at(1, "Ada")
    assert seeing.pictures() == [A_PICTURE]
    await seeing.looked_at(2, "Ben")
    assert seeing.pictures()[1:] == [b"\xff\xd8\xff\xe0\x00\x11 marked Ben"]


async def test_a_picture_that_waits_when_the_camera_goes_off_is_not_given_any_more(seeing):
    seeing.page.come.put_nowait(CameraOff(type="camera_off"))
    await seeing.settle()
    seeing.late.set()
    await seeing.looked_at(1, "Ada")
    assert seeing.pictures() == []


async def test_a_camera_that_goes_off_while_a_picture_is_drawn_keeps_it_from_the_model(seeing):
    drawing, drawn = threading.Event(), threading.Event()

    def slowly(jpeg: bytes, _faces: Any) -> bytes:
        drawing.set()
        drawn.wait(5)
        return jpeg

    seeing.host._mark = slowly
    looked = asyncio.create_task(seeing.looked_at(1, "Ada"))
    await asyncio.to_thread(drawing.wait, 5)
    seeing.page.come.put_nowait(CameraOff(type="camera_off"))
    await seeing.settle()
    drawn.set()
    await looked
    assert seeing.pictures() == []


@pytest.mark.parametrize("names", [(), ("broken",)])
async def test_a_picture_with_nobody_or_that_cannot_be_drawn_on_goes_plain(seeing, names):
    await seeing.looked_at(1, *names)
    assert seeing.pictures() == [A_PICTURE]


async def test_who_is_in_view_is_told_between_two_turns(call):
    await call.says(_sound(1), NoraSaid("Hello"))
    view = InView(status="ok", names=["Ada"], others=0, may_be_you=False)
    call.held.come.put_nowait(PeopleInView(view=view, said="(camera) In view: Ada."))
    await call.settle()
    assert call.shown("in_view") and ("(camera) In view: Ada.", False) not in call.speech.told
    await call.says(TurnOver())
    assert ("(camera) In view: Ada.", False) in call.speech.told


async def test_a_quiet_call_says_so_and_ends_and_a_press_keeps_it(call):
    await call.says(TurnOver())
    await call.passes(21)
    assert call.shown("quiet")[-1].ends_in_seconds == 9
    call.page.come.put_nowait(Stay(type="stay"))
    await call.settle()
    await call.passes(1)
    assert call.shown("quiet")[-1].ends_in_seconds is None
    await call.passes(30)
    assert await call.running == "quiet"
    assert call.shown("ended")[-1].reason == "quiet"


async def test_a_waiting_request_or_her_own_long_answer_is_not_quiet(call):
    await call.says(_sound(40), NoraSaid("A long story. " * 30), TurnOver())
    await call.passes(35)
    assert not call.shown("quiet")
    await call.says(ToolAsked("f1", "call_request", {"request": "Find a hotel"}))
    await call.passes(20, 20, 20)
    assert not call.running.done()


async def test_a_very_long_call_ends(call):
    for _ in range(30):
        await call.says(PersonSaid("on "))
        await call.passes(20)
    assert await call.running == "too_long"


@pytest.mark.parametrize(("which", "message", "reason"), [
    ("page", HangUp(type="hang_up"), "hung_up"), ("page", END, "hung_up"),
    ("held", PassEnded(reason="replaced"), "replaced"), ("held", END, "unavailable"),
    ("speech", END, "unavailable"),
])
async def test_when_one_of_the_three_is_gone_the_call_ends_and_its_lines_are_closed(
    call, which, message, reason,
):
    await call.says(PersonSaid("Tell me"), _sound(2), NoraSaid("It began in"))
    call.now += 1.0
    getattr(call, which).come.put_nowait(message)
    assert await call.running == reason
    assert [(m.cut_off, m.heard) for m in call.written("line_ended")] == [
        (True, True), (False, True)]


def test_a_line_that_stopped_in_a_word_holds_that_word():
    line = HerLine("n1", lead=3.0)
    line.sound(b"\0" * SECOND)
    line.say("Tomorrow evening at seven")
    line.was_read()
    assert line.heard(0) == ""
    assert line.heard(700) == "Tomorrow evening "
    assert line.heard(1000) == "Tomorrow evening at "  # the rest of its sound has not come
    line.whole = True  # she speaks faster than most, and that was all of it
    assert line.heard(1000) == "Tomorrow evening at seven"


@pytest.mark.parametrize(("said", "words"), [
    ("聽日去唔去燒烤呀？", ("燒烤",)), ("What about the BBQ?", ("BBQ",)), ("好呀", ()),
])
def test_only_what_tells_something_is_asked_of_her_memory(said, words):
    assert worth_asking(said) == words
