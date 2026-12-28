"""What a bridge lets go of, and that nothing else is touched by it
(docs/design/platform/README.md, «What a bridge keeps»)."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nora.platform.bridge import journal as journal_module
from nora.platform.bridge.clearing import (
    ALLOWED,
    DAY_SECONDS,
    Clearing,
    clearing_of,
    finished_by_intake,
    finished_by_queue,
    is_finished,
)
from nora.platform.bridge.envelope import Envelope, canonical_digest
from nora.platform.bridge.intake import IntakeProducer, IntakeSpool
from nora.platform.bridge.journal import Journal, JournalError
from nora.platform.bridge.service import JournalPublisher

CASES = json.loads((Path(__file__).parents[1] / "fixtures" / "bridge_clearing.json").read_text())
NOW = 1_800_000_000.0


def _envelope(name: str, *, days: float, files: tuple[str, ...] = ()) -> dict[str, Any]:
    at = int((NOW - days * DAY_SECONDS) * 1000)
    return Envelope(
        platform="signal", account_key="example", kind="message", source_key=f"source {name}",
        event_id=name, conversation_id="room", conversation_type="group", sender_id="sender",
        sender_name=None, sent_ms=at, received_ms=at, queued_ms=at, time_quality="upstream",
        message={"body": name, "media": [{"platform_id": key} for key in files]}).to_fields()


async def _until(true: Callable[[], bool]) -> None:
    for _ in range(1000):
        if true():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it never came to that")


class _Queue:
    """What Redis answers, by a source's name; `sent` is what was handed over to it."""

    def __init__(self, entries: dict[str, str | None] | None = None, *, given: str = "50-0",
                 waiting: tuple[str, ...] = ()) -> None:
        self.entries, self.given, self.waiting = entries or {}, given, waiting
        self.sent: list[str] = []
        self.away = False

    async def reached(self) -> tuple[str, frozenset[str]]:
        if self.away:
            raise ConnectionError
        return self.given, frozenset(self.waiting)

    async def entries_of(self, sources: list[str]) -> list[str | None]:
        return [self.entries.get(source.removeprefix("source ")) for source in sources]

    async def enqueue(self, envelope: Envelope) -> tuple[str, str]:
        self.sent.append(envelope.event_id)
        return "1-0", envelope.event_id


class _World:
    """A journal, its folder and a publisher that has handed over all that lies there."""

    def __init__(self, folder: Path, queue: _Queue) -> None:
        self.path, self.files, self.queue = folder / "journal" / "j.jsonl", folder / "files", queue
        self.files.mkdir(parents=True)
        self.path.parent.mkdir()
        self.journal = Journal(self.path)
        self.publisher = JournalPublisher(journal=self.journal, producer=queue)  # type: ignore[arg-type]

    def file(self, name: str, *, days: float) -> Path:
        path = self.files / name
        path.write_bytes(b"generated")
        at = NOW - days * DAY_SECONDS
        os.utime(path, (at, at))
        return path

    def clearing(self, **other: Any) -> Clearing:
        return Clearing(**{
            "journal": self.journal, "journal_path": self.path, "publisher": self.publisher,
            "finished": finished_by_queue(self.queue), "folders": (self.files,),  # type: ignore[arg-type]
            "now": lambda: NOW, **other})

    def allow(self) -> None:
        (self.path.parent / ALLOWED).touch()

    @contextlib.asynccontextmanager
    async def publishing(self) -> Any:
        task = asyncio.ensure_future(self.publisher.run())
        try:
            yield
        finally:
            self.publisher.stop()
            task.cancel()
            await asyncio.wait({task})

    def names(self) -> list[str]:
        return [r["envelope"]["event_id"] for r in self.journal.recover() if "envelope" in r]


@pytest.fixture
def world(tmp_path) -> _World:
    return _World(tmp_path, _Queue({"old": "10-0", "new": "40-0"}))


@pytest.mark.parametrize("case", CASES["finished"], ids=lambda case: str(case))
def test_an_entry_is_finished_only_when_it_was_given_and_waits_no_more(case) -> None:
    assert is_finished(case["entry"], case["given"], case["waiting"]) is case["finished"]


async def test_only_what_is_old_and_finished_goes_with_the_files_nothing_else_names(
        tmp_path, caplog) -> None:
    case = CASES["clearing"]
    world = _World(tmp_path, _Queue(
        {line["id"]: line["entry"] for line in case["lines"] if "id" in line},
        given=case["given"], waiting=tuple(case["waiting"])))
    files = {}
    for line in case["lines"]:
        if "id" in line:
            name = f"file-of-{line['id']}"
            files[name] = line["goes"], world.file(name, days=line["days"])
            world.journal.append({"envelope": _envelope(
                line["id"], days=line["days"], files=(name,))})
        else:
            world.journal.append({"ambiguous": {
                "received_ms": int((NOW - line["days"] * DAY_SECONDS) * 1000)}})
    for other in case["other_files"]:
        files[other["name"]] = other["goes"], world.file(other["name"], days=other["days"])
    world.allow()
    with caplog.at_level(logging.INFO):
        async with world.publishing():
            assert await world.clearing().once()
    assert world.names() == [
        line["id"] for line in case["lines"] if "id" in line and not line["goes"]]
    assert sum("ambiguous" in r for r in world.journal.recover()) == 1
    assert {name for name, (_, path) in files.items() if not path.exists()} == {
        name for name, (goes, _) in files.items() if goes}
    assert f"{case['unfinished']} arrivals older than seven days stay" in caplog.text


async def test_the_first_clearing_of_an_installation_says_what_it_would_take_and_waits(
        world, caplog) -> None:
    world.journal.append({"envelope": _envelope("old", days=9, files=("gone",))})
    old = world.file("gone", days=9)
    world.file("too new to go", days=1)
    before = world.path.read_bytes()
    clearing = world.clearing()
    async with world.publishing():
        assert not await clearing.once()
        assert not await clearing.once()
        assert world.path.read_bytes() == before
        assert old.exists()
        assert caplog.text.count("waits to be allowed: it would take 1 journal lines and 1 files (9"
                                 " bytes)") == 1
        world.allow()
        assert await clearing.once()
        assert world.names() == []
        assert not old.exists()
        (world.path.parent / ALLOWED).unlink()
        again = world.file("gone too", days=9)
        assert not await clearing.once()
        assert again.exists(), "taking the leave back stops it"


async def test_a_new_installation_clears_by_itself(world) -> None:
    clearing = world.clearing()
    world.journal.append({"envelope": _envelope("old", days=9)})
    async with world.publishing():
        assert await clearing.once()
        assert await world.clearing().once()
    assert world.names() == []


@pytest.mark.parametrize("held", ["a file", "a line"])
async def test_an_installation_that_holds_anything_is_not_new(world, held) -> None:
    if held == "a file":
        world.file("gone", days=9)
        world.journal.probe()
    else:
        world.journal.append({"envelope": _envelope("old", days=9)})
    async with world.publishing():
        assert not await world.clearing().once()


async def test_while_the_queue_is_away_nothing_goes_and_the_bridge_goes_on(
        world, caplog) -> None:
    world.journal.append({"envelope": _envelope("old", days=9, files=("gone",))})
    old = world.file("gone", days=9)
    world.allow()
    world.queue.away = True
    looks = 0

    async def sleep(_seconds: float) -> None:
        nonlocal looks
        looks += 1
        if looks == 4:
            world.queue.away = False
        if looks == 6:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    async with world.publishing():
        with pytest.raises(asyncio.CancelledError):
            await world.clearing(sleep=sleep).run()
    assert caplog.text.count("nothing is cleared for now (ConnectionError)") == 1
    assert not old.exists(), "it is tried again, and works once the queue is back"
    assert world.queue.sent == ["old"]


async def test_what_arrives_meanwhile_stays_and_each_line_is_handed_over_once(world) -> None:
    world.journal.append({"envelope": _envelope("old", days=9)})
    world.journal.append({"envelope": _envelope("new", days=1)})
    world.allow()

    async def finished(lines: Any) -> set[int]:
        await _until(lambda: world.queue.sent == ["old", "new"])
        # The copy is not made yet, and a message arrives.
        world.journal.append({"envelope": _envelope("meanwhile", days=0)})
        return {place for place, _ in lines}

    async with world.publishing():
        assert await world.clearing(finished=finished).once()
        world.journal.append({"envelope": _envelope("after", days=0)})
        world.publisher.wake()
        await _until(lambda: "after" in world.queue.sent)
    assert world.names() == ["new", "meanwhile", "after"]
    assert world.queue.sent == ["old", "new", "meanwhile", "after"]


async def test_a_file_that_comes_again_stays(world, monkeypatch) -> None:
    again = world.file("gone", days=9)
    world.allow()
    clearing = world.clearing()
    looked = clearing._spare

    def then_it_came(*asked: Any) -> Any:
        found = looked(*asked)
        os.utime(again, (NOW, NOW))
        return found

    monkeypatch.setattr(clearing, "_spare", then_it_came)
    world.journal.probe()
    async with world.publishing():
        assert await clearing.once()
    assert again.exists()


def _fails(*_: Any) -> None:
    raise OSError(errno.ENOSPC, "made up")


@pytest.mark.parametrize("fault", ["no room", "in the copy", "in its last part", "nobody takes it"])
async def test_a_copy_that_does_not_become_the_journal_leaves_nothing(
        world, monkeypatch, caplog, fault) -> None:
    world.journal.append({"envelope": _envelope("old", days=9, files=("gone",))})
    old = world.file("gone", days=9)
    world.allow()
    before = world.path.read_bytes()
    clearing = world.clearing()
    if fault == "no room":
        monkeypatch.setattr(journal_module.shutil, "disk_usage",
                            lambda _: SimpleNamespace(free=journal_module.LEFT_FREE - 1))
    elif fault == "nobody takes it":
        monkeypatch.setattr("nora.platform.bridge.clearing.PLACE_SECONDS", 0.01)

        async def never(_: Any) -> None:
            await asyncio.Event().wait()

        monkeypatch.setattr(world.publisher, "shorten", never)
    else:
        at = "without" if fault == "in the copy" else "put_in_place"
        real = getattr(Journal, at)

        def failing(*args: Any) -> Any:
            with monkeypatch.context() as patch:
                patch.setattr(journal_module.os, "fsync", _fails)
                return real(*args)

        monkeypatch.setattr(Journal, at, failing)
    async with world.publishing():
        with pytest.raises((JournalError, TimeoutError)):
            await clearing.once()
        assert world.path.read_bytes() == before
        assert not list(world.path.parent.glob("*.shorter"))
        assert not old.exists(), "on a full disk the files make the room"
        world.journal.append({"envelope": _envelope("new", days=0)})


async def test_a_copy_that_a_stop_left_goes_at_the_start(world) -> None:
    left = world.path.with_name(world.path.name + ".shorter")
    left.write_bytes(b"half")
    world.clearing()
    assert not left.exists()


async def test_a_leave_taken_back_is_not_given_again_by_a_start(world) -> None:
    world.journal.probe()
    async with world.publishing():
        assert await world.clearing().once()
        (world.path.parent / ALLOWED).unlink()
        assert world.names() == []
        assert not await world.clearing().once()
    assert not (world.path.parent / ALLOWED).exists()


async def test_a_journal_that_does_not_take_lines_is_left_alone(world) -> None:
    world.journal.append({"envelope": _envelope("old", days=9)})
    world.allow()
    world.journal.unwritable = True
    assert not await world.clearing().once()


class _Store:
    def __init__(self, *unfinished: str) -> None:
        self.unfinished = frozenset(canonical_digest(f"source {name}") for name in unfinished)

    async def unfinished_sources(self, *, platform: str, account_key: str) -> frozenset[str]:
        assert (platform, account_key) == ("signal", "example")
        return self.unfinished


async def test_over_intake_a_line_goes_once_handed_over_and_recorded(world) -> None:
    for name in ("recorded", "still open", "not handed over"):
        world.journal.append({"envelope": _envelope(name, days=9)})
    world.publisher._offset = 2
    finished = finished_by_intake(world.publisher, _Store("still open"))  # type: ignore[arg-type]
    lines = [(i, r["envelope"]) for i, r in enumerate(world.journal.recover())]
    assert await finished(lines) == {0}


class _Intake(IntakeProducer):
    def __init__(self, spool: IntakeSpool) -> None:
        super().__init__(url="http://nora.invalid", credential="", spool=spool)
        self.sent: list[str] = []

    async def hand_over(self, envelope: Envelope) -> str:
        self.sent.append(envelope.event_id)
        return envelope.event_id


@pytest.mark.parametrize("newer", [("new",), ()], ids=["some stay", "none stays"])
async def test_the_place_kept_over_intake_is_right_in_the_shorter_journal(
        tmp_path, newer, caplog) -> None:
    world = _World(tmp_path, _Queue())
    producer = _Intake(IntakeSpool(world.path.with_name("j.intake")))
    world.publisher = JournalPublisher(journal=world.journal, producer=producer)
    for name, days in (("old", 9), ("older file", 9), *((name, 1) for name in newer)):
        world.journal.append({"envelope": _envelope(name, days=days)})
    kept = world.file("set-aside", days=9)
    producer.spool.set_aside(
        Envelope.from_fields(_envelope("refused", days=9, files=("set-aside",))), "broken", at_ms=1)
    world.allow()
    clearing = clearing_of(
        journal=world.journal, journal_path=world.path, publisher=world.publisher,
        producer=producer, store=_Store(), folders=(world.files,))  # type: ignore[arg-type]
    clearing._now = lambda: NOW
    async with world.publishing():
        await _until(lambda: len(producer.sent) == 2 + len(newer))
        assert await clearing.once()
    assert world.names() == list(newer)
    assert kept.exists(), "the operator may have it sent again"

    world.journal.append({"envelope": _envelope("after", days=0)})
    after = _Intake(IntakeSpool(world.path.with_name("j.intake")))
    world.publisher = JournalPublisher(journal=world.journal, producer=after)
    async with world.publishing():
        await _until(lambda: bool(after.sent))
    assert after.sent == ["after"]
    assert "position unreadable" not in caplog.text
