"""The computer rented on AWS: when a machine begins and ends, and what leaves for it. What it
answers is the port's contract suite's."""

from __future__ import annotations

import asyncio
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from nora.domain.computer import SandboxStatus, computer_unit_scope
from nora.infra.computer import code_interpreter
from tests.unit.bedrock_wire import made_up_sign_in
from tests.unit.code_interpreter_wire import CodeInterpreterWire, MemoryHolds

SCOPE, OTHER = computer_unit_scope("generated-unit"), computer_unit_scope("another-unit")


@pytest.fixture
def aws(monkeypatch, tmp_path: Path) -> CodeInterpreterWire:
    made_up_sign_in(monkeypatch, tmp_path)
    return CodeInterpreterWire(tmp_path)


async def _run(runtime, command: str = "echo done", scope: str = SCOPE):
    return await runtime.run(scope=scope, command=command, timeout_s=10)


async def test_one_machine_serves_a_scope_for_a_piece_of_work_and_ends_with_it(aws):
    holds = MemoryHolds()
    runtime = aws.runtime(holds)
    async with runtime.one_piece_of_work():
        together = await asyncio.gather(_run(runtime), _run(runtime), _run(runtime, scope=OTHER))
        assert [each.stdout for each in together] == ["done\n"] * 3
        assert aws.operations().count("start") == 2 and len(aws.live) == 2
        assert set(holds.rows.values()) == {f"machine:{session}" for session in aws.live}
    assert (aws.live, len(aws.stopped), holds.rows) == ({}, 2, {})


async def test_a_machine_ends_when_the_work_fails_or_is_given_up_while_it_begins(aws):
    runtime = aws.runtime()
    with pytest.raises(ValueError, match="generated"):
        async with runtime.one_piece_of_work():
            await _run(runtime)
            raise ValueError("generated")
    assert (aws.live, len(aws.stopped)) == ({}, 1)

    async def _given_up() -> None:
        async with runtime.one_piece_of_work():
            await _run(runtime)

    aws.asked_for.clear()
    aws.may_begin.clear()
    work = asyncio.ensure_future(_given_up())
    assert await asyncio.to_thread(aws.asked_for.wait, 10)
    work.cancel()
    aws.may_begin.set()
    with pytest.raises(asyncio.CancelledError):
        await work
    assert (aws.live, len(aws.stopped)) == ({}, 2)


async def test_the_work_that_ends_first_leaves_the_machine_to_the_other(aws):
    runtime = aws.runtime()
    async with runtime.one_piece_of_work():
        await runtime.write_text(scope=SCOPE, path="kept.txt", content="here")
        async with runtime.one_piece_of_work():
            await _run(runtime)
        assert (await runtime.read(scope=SCOPE, path="kept.txt")).content == "here"
    assert aws.live == {}


async def test_a_held_scope_is_busy_and_nothing_is_begun_for_it(aws):
    holds = MemoryHolds()
    first, second = aws.runtime(holds), aws.runtime(holds)
    async with first.one_piece_of_work(), second.one_piece_of_work():
        await _run(first)
        refused = await _run(second)
        assert refused.status is SandboxStatus.UNAVAILABLE and "busy" in refused.reason
        assert aws.operations().count("start") == 1
        assert (await _run(second, scope=OTHER)).status is SandboxStatus.OK


async def test_a_machine_whose_time_is_up_is_told_once_and_then_replaced(aws, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(code_interpreter, "monotonic", lambda: now[0])
    runtime = aws.runtime()
    async with runtime.one_piece_of_work():
        await runtime.write_text(scope=SCOPE, path="a.txt", content="x")
        now[0] += 890
        told = await runtime.read(scope=SCOPE, path="a.txt")
        assert told.status is SandboxStatus.UNAVAILABLE and "files are gone" in told.reason
        assert (await runtime.read(scope=SCOPE, path="a.txt")).status is SandboxStatus.NOTHING_FOUND
    assert len(aws.stopped) == 2


async def test_a_machine_that_aws_ended_is_told_and_then_replaced(aws):
    runtime = aws.runtime()
    async with runtime.one_piece_of_work():
        await _run(runtime)
        aws.live.clear()
        told = await _run(runtime)
        assert told.status is SandboxStatus.UNAVAILABLE and "files are gone" in told.reason
        assert (await _run(runtime)).stdout == "done\n"


async def test_a_machine_ends_when_its_hold_is_lost(aws):
    holds = MemoryHolds()
    holds.seconds = 0.04
    runtime = aws.runtime(holds)
    async with runtime.one_piece_of_work():
        await _run(runtime)
        [row] = holds.rows
        holds.rows[row] = "somebody else"
        assert await asyncio.to_thread(aws.has_ended.wait, 10)
        told = await _run(runtime)
        assert told.status is SandboxStatus.UNAVAILABLE and "files are gone" in told.reason
    assert holds.rows == {row: "somebody else"}


async def test_a_command_is_given_no_more_time_than_its_machine_has(aws):
    runtime = aws.runtime(session_seconds=120)
    async with runtime.one_piece_of_work():
        await runtime.run(scope=SCOPE, command="true", timeout_s=900)
    [code] = [body["arguments"]["code"] for name, body, _ in aws.asked if name == "executeCode"]
    asked = json.loads(code.rpartition("print(answer('")[2].removesuffix("'))"))
    assert 80 < asked["timeout_s"] <= 90


@pytest.mark.parametrize("operation", ["start", "executeCode"])
async def test_a_failure_of_aws_is_unavailable_in_words_that_quote_nothing(aws, operation):
    aws.refuse[operation] = [(429, "ThrottlingException")]
    runtime = aws.runtime()
    async with runtime.one_piece_of_work():
        got = await _run(runtime)
        assert (got.status, got.answered) == (SandboxStatus.UNAVAILABLE, False)
        assert "ThrottlingException" in got.reason and "generated words" not in got.reason
        assert aws.operations().count(operation) == 1  # a second try would run a command twice
        assert (await _run(runtime)).status is SandboxStatus.OK
    assert aws.live == {}


@contextmanager
def _listener(*, stays: bool):
    """A real server that begins the answer to a command, and then goes or says no more."""
    done = threading.Event()

    class Begins(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            self.send_response(200)
            self.send_header("content-type", "application/vnd.amazon.eventstream")
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"40\r\nhalf")
            self.wfile.flush()
            if stays:
                done.wait(10)
            self.close_connection = True

        def log_message(self, *_: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Begins) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            done.set()
            server.shutdown()


@pytest.mark.parametrize("stays", [False, True])
async def test_a_command_whose_answer_breaks_off_may_have_run(aws, stays):
    runtime = aws.runtime(client=aws.client(seconds=0.5))
    async with runtime.one_piece_of_work():
        await _run(runtime)
        with _listener(stays=stays) as aws.elsewhere:
            got = await _run(runtime)
    assert (got.status, got.answered) == (SandboxStatus.UNAVAILABLE, False), got
    assert ("ReadTimeoutError" if stays else "ProtocolError") in got.reason


@pytest.mark.parametrize("instead", [
    [], [{"content": [], "isError": True}],
    [{"content": [], "structuredContent": {"stdout": "no answer of hers"}, "isError": False}]])
async def test_a_command_without_a_whole_answer_may_have_run(aws, instead):
    aws.instead = instead
    runtime = aws.runtime()
    async with runtime.one_piece_of_work():
        got = await _run(runtime)
    assert (got.status, got.answered) == (SandboxStatus.UNAVAILABLE, False), got


async def test_commands_that_were_given_up_do_not_hold_up_the_end(aws):
    runtime = aws.runtime()
    async with asyncio.timeout(10):
        async with runtime.one_piece_of_work():
            await _run(runtime)
            aws.may_end.clear()
            held = [asyncio.create_task(_run(runtime)) for _ in range(8)]
            while aws.operations().count("executeCode") < 9:  # noqa: ASYNC110 — threads count them
                await asyncio.sleep(0.01)
            for each in held:
                each.cancel()
            await asyncio.gather(*held, return_exceptions=True)
        assert aws.live == {}
    aws.may_end.set()


async def test_a_machine_that_could_not_be_ended_stays_named_for_the_next(aws):
    holds = MemoryHolds()
    runtime = aws.runtime(holds)
    aws.refuse["stop"] = [(500, "InternalServerException")]
    async with runtime.one_piece_of_work():
        await _run(runtime)
    assert list(holds.rows.values()) == [f"machine:{next(iter(aws.live))}"]


async def test_files_that_are_too_large_or_arrive_changed_are_not_taken(aws, monkeypatch):
    runtime = aws.runtime()
    async with runtime.one_piece_of_work():
        await runtime.write_text(scope=SCOPE, path="a.txt", content="abc")
        aws.garble = True
        got = await runtime.fetch(scope=SCOPE, path="a.txt", max_bytes=100)
        assert (got.status, got.data) == (SandboxStatus.UNAVAILABLE, b"")
        monkeypatch.setattr(code_interpreter, "MAX_TRANSFER_BYTES", 2)
        for got in (await runtime.put(scope=SCOPE, path="b.txt", data=b"abc"),
                    await runtime.fetch(scope=SCOPE, path="a.txt", max_bytes=100)):
            assert got.status is SandboxStatus.DENIED and "3 bytes" in got.reason


async def test_the_machine_is_told_nothing_of_whose_it_is_and_gets_no_sign_in(aws, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://generated")
    runtime = aws.runtime()
    async with runtime.one_piece_of_work():
        await runtime.put(scope=SCOPE, path="a.txt", data=b"abc")
        await _run(runtime)
    begun = [body for name, body, _ in aws.asked if name == "start"]
    assert [set(body) - {"clientToken"} for body in begun] == [{"sessionTimeoutSeconds"}]
    for _, body, whole in aws.asked:
        assert SCOPE not in whole
        assert not any(word in json.dumps(body) for word in ("generated", "postgresql", "AKIA"))


async def test_its_steps_are_timed_by_name_and_say_nothing_of_what_ran(aws):
    timed = []

    @contextmanager
    def span(name, **attributes):
        timed.append((name, attributes))
        yield

    runtime = aws.runtime(span=span)
    async with runtime.one_piece_of_work():
        await runtime.put(scope=SCOPE, path="a.txt", data=b"abc")
        await _run(runtime)
    assert timed == [
        ("computer.open", {}), *(("computer.call", {"computer.op": op}) for op in (
            "send", "place", "run")), ("computer.end", {})]
