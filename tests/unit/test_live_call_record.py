"""The record of a live call is written beside the talk, in order, and is never lost in silence
(docs/design/voice/live-call.md «What stays»). Generated placeholders."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nora.engagement.live import LiveCall
from nora.engagement.slots import RoomHold
from nora.obs.metrics import Metrics


class _Lines:
    """The record, on a disk that writes only when the test lets it."""

    def __init__(self) -> None:
        self.disk = asyncio.Event()
        self.broken = False
        self.kept: list[tuple[Any, ...]] = []
        self.cameras: list[bool | None] = []

    async def _write(self, *what: Any) -> None:
        await self.disk.wait()
        if self.broken:
            raise OSError("generated")
        self.kept.append(what)

    async def write_line(self, _person: str, _unit: str, _pass: str, ordinal: int, by: str,
                         text: str, camera: bool | None) -> int:
        self.cameras.append(camera)
        await self._write("begins", 100 + ordinal, by, text)
        return 100 + ordinal

    async def heard_line(self, row_id: int, text: str) -> None:
        await self._write("heard", row_id, text)

    async def close_line(self, row_id: int, *, text: str | None, cut_off: bool,
                         heard: bool, camera: bool | None) -> None:
        self.cameras.append(camera)
        await self._write("ends", row_id, text)


def _call(lines: _Lines, **changes: Any) -> LiveCall:
    return LiveCall(person_id="p-one", unit="u-one", pass_id="c-one", lines=lines,  # noqa: S106 -- a name
                    hold=RoomHold("room", None), guard=lambda _text: None, metrics=Metrics(),
                    **changes)


async def test_the_talk_goes_on_while_its_lines_wait_and_they_are_kept_in_order():
    lines = _Lines()
    call = _call(lines)
    asked, _ = call.begin_line("person", "When?")
    told, refused = call.begin_line("nora", "At")
    assert refused is None and call.hear(told, "At seven") is None
    call.heard_so_far(told, "At")
    call.settle_line(asked, said=None, cut_off=False)
    call.settle_line(told, said="At seven", cut_off=False)
    assert lines.kept == [] and call.asked_in is None
    lines.disk.set()
    await call.recorded()
    assert lines.kept == [
        ("begins", 101, "person", "When?"), ("begins", 102, "nora", "At"), ("heard", 102, "At"),
        ("ends", 101, "When?"), ("ends", 102, "At seven")]
    assert call.asked_in == 101


async def test_a_line_that_cannot_be_written_is_told_and_nothing_is_written_after_it():
    lines = _Lines()
    lines.broken = True
    lines.disk.set()
    call = _call(lines)
    call.begin_line("person", "When?")
    with pytest.raises(OSError, match="generated"):
        await call.unrecorded()
    lines.broken = False
    call.begin_line("nora", "At seven")
    with pytest.raises(OSError, match="generated"):
        await call.recorded()
    assert lines.kept == []


async def test_a_write_that_never_ends_counts_as_one_that_failed():
    call = _call(_Lines(), record_seconds=0.01)
    call.begin_line("person", "When?")
    with pytest.raises(TimeoutError):
        await call.unrecorded()


async def test_nothing_is_said_or_kept_once_the_call_has_ended():
    lines = _Lines()
    lines.disk.set()
    call = _call(lines)
    await call.end()
    assert call.begin_line("nora", "One more thing")[1] == "closed"
    await call.recorded()
    assert lines.kept == []


@pytest.mark.parametrize(("told", "kept"), [
    ((False, True), (False, True)), ((True, False), (True, True)), ((False, False), (False, False)),
    ((None, None), (None, None)), ((None, True), (None, True))])
async def test_a_line_was_said_with_the_camera_on_if_it_was_on_at_any_moment_of_it(told, kept):
    lines = _Lines()
    lines.disk.set()
    call = _call(lines)
    line, _ = call.begin_line("person", "And", camera=told[0])
    call.hear(line, "And this?", camera=told[1])
    call.settle_line(line, said=None, cut_off=False)
    await call.recorded()
    assert tuple(lines.cameras) == kept
