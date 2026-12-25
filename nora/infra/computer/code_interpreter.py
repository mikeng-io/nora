"""The computer on AWS: a machine rented from AgentCore Code Interpreter for one piece of work.

Nora's functions keep nothing between runs and several run at once, so a scope's machine is one row
of `work_hold`: who has it, until when, and which machine it is. Whoever holds the row is the only
one to use that machine, and ends it with the work. A run that breaks off leaves the row behind;
the next one to take the scope ends the machine it names, and AWS ends any at its own limit.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import Any, Protocol, TypeVar
from uuid import uuid4

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from urllib3.exceptions import HTTPError

from nora.domain.computer import BytesResult, ComputerCallObserver, SandboxStatus
from nora.infra.aws import aws_session
from nora.infra.computer.client import ComputerClient, NoAnswerError, UnavailableError
from nora.memory import EffectRecorder

log = logging.getLogger("nora.computer")

__all__ = ["ABOUT", "MAX_TRANSFER_BYTES", "CodeInterpreterRuntime", "interpreter_client"]

T = TypeVar("T")

#: What a tool's result adds where it is true, because the tools' own texts tell of the one at home.
ABOUT = (
    "This computer is lent for this task alone: when you have answered it is gone, with its files "
    "and whatever still runs, so send out or keep now what must last. It reaches no network.")
#: AWS answers in one message, of which its library takes 24 MiB, and bytes travel as base64.
MAX_TRANSFER_BYTES = 16 * 1024 * 1024

_SCOPE = re.compile(r"[0-9a-f]{16,64}")
_IN_MACHINE = Path(__file__).with_name("in_machine.py").read_text(encoding="utf-8")
#: A row's holder is somebody without a machine yet, or this and the machine's id.
_MACHINE = "machine:"
#: Longer than what a call that runs nothing takes, and what a command leaves for its own answer.
_CALL_SECONDS, _SLACK_SECONDS = 60.0, 15.0
_ENDED = "its time was up, and its files are gone; the next call begins on an empty computer"


#: Times a step for the trace: its name, and `computer.op`.
Span = Callable[..., AbstractContextManager[None]]


def _no_span(_name: str, **_: object) -> AbstractContextManager[None]:
    return nullcontext()


class ScopeHolds(Protocol):
    """`nora.infra.sql.room_holds.SqlRoomHolds`, on the rows for work."""

    seconds: float

    async def take(self, room: str, holder: str, *, replaces: str | None = None) -> bool: ...

    async def renew(self, room: str, holder: str) -> bool: ...

    async def release(self, room: str, holder: str) -> None: ...

    async def last_holder(self, room: str) -> str | None: ...


def interpreter_client(region: str, *, seconds: float) -> Any:
    """AWS's client, which waits as long as the longest command. One attempt: a second one would
    run a command twice."""
    config = Config(
        connect_timeout=5, read_timeout=seconds, proxies={}, retries={"total_max_attempts": 1},
        use_fips_endpoint=False, use_dualstack_endpoint=False)
    return aws_session(region).client("bedrock-agentcore", config=config, verify=True)


@dataclass
class _Machine:
    session: str
    ends_at: float
    keeper: asyncio.Task[None] | None = field(default=None)

    @property
    def holder(self) -> str:
        return _MACHINE + self.session

    @property
    def left(self) -> float:
        return self.ends_at - monotonic()


class CodeInterpreterRuntime(ComputerClient):
    """Satisfies `nora.domain.ports.SandboxRuntime`. It has no lasting terminals, no long jobs and
    no browser, and says so."""

    def __init__(
        self, *, interpreter: str, client: Any, holds: ScopeHolds, session_seconds: int,
        max_output_chars: int = 8000, observer: ComputerCallObserver | None = None,
        effects: EffectRecorder | None = None, span: Span = _no_span,
    ) -> None:
        super().__init__(target="code-interpreter", max_output_chars=max_output_chars,
                         observer=observer, effects=effects)
        self._interpreter, self._client, self._holds = interpreter, client, holds
        self._seconds, self._span = session_seconds, span
        # AWS's library waits in the thread that calls it, also for a command that was given up. The
        # end of a machine has threads of its own, because it is what stops such a command.
        self._threads = ThreadPoolExecutor(8, thread_name_prefix="code-interpreter")
        self._ending = ThreadPoolExecutor(8, thread_name_prefix="code-interpreter-end")
        self._open: dict[str, asyncio.Task[_Machine]] = {}
        #: Scopes whose machine ended under the work that used it, which has to hear it once.
        self._ended: set[str] = set()
        self._pieces = 0

    @asynccontextmanager
    async def one_piece_of_work(self) -> AsyncIterator[None]:
        """End every machine when the last piece of work under way ends, however it ends. Outside
        one a machine ends when its time is up."""
        self._pieces += 1
        try:
            yield
        finally:
            self._pieces -= 1
            if not self._pieces:
                await self.aclose()

    async def aclose(self) -> None:
        await asyncio.gather(*(self._end(scope, made) for scope, made in [*self._open.items()]))
        self._ended.clear()

    # -- what carries the answers ------------------------------------------

    async def _post_json(
        self, op: str, payload: dict[str, Any], *, deadline_s: float | None = None,
    ) -> dict[str, Any]:
        scope = payload["scope"]
        if op == "write":
            return await self._put_bytes(scope, payload["path"], payload["content"].encode())
        if not _SCOPE.fullmatch(scope):
            return {"status": "denied", "reason": "scope must be a lowercase hex key"}
        machine = await self._machine(scope)
        asked = {key: value for key, value in payload.items() if key != "scope"}
        if op == "run":
            # A command cannot outlive the machine it runs on.
            asked["timeout_s"] = min(payload["timeout_s"], machine.left - 2 * _SLACK_SECONDS)
        with self._span("computer.call", **{"computer.op": op}):
            result = await self._invoke(
                scope, "executeCode", {
                    "language": "python",
                    "code": f"{_IN_MACHINE}\nprint(answer({json.dumps({'op': op, **asked})!r}))"},
                deadline_s or _CALL_SECONDS)
        lines = result["stdout"].strip().splitlines()
        try:
            told = json.loads(lines[-1]) if lines else None
        except ValueError:
            told = None
        if not isinstance(told, dict):  # what was asked may have been done all the same
            raise NoAnswerError("the computer gave no answer that can be read")
        return told

    async def _put_bytes(self, scope: str, path: str, data: bytes) -> dict[str, Any]:
        if not _SCOPE.fullmatch(scope):
            return {"status": "denied", "reason": "scope must be a lowercase hex key"}
        if len(data) > MAX_TRANSFER_BYTES:
            return {"status": "denied", "reason": _too_large(len(data))}
        await self._machine(scope)
        arrived = f"arrived-{uuid4().hex}"
        with self._span("computer.call", **{"computer.op": "send"}):
            await self._invoke(scope, "writeFiles", {"content": [{"path": arrived, "blob": data}]},
                               _CALL_SECONDS)
        return await self._post_json("place", {"scope": scope, "path": path, "arrived": arrived})

    async def _fetched(self, scope: str, path: str, max_bytes: int) -> BytesResult:
        told = await self._post_json("fetch", {
            "scope": scope, "path": path, "max_bytes": min(max_bytes, MAX_TRANSFER_BYTES)})
        if told.get("status") != "ok":
            try:
                status = SandboxStatus(told.get("status", ""))
            except ValueError:
                status = SandboxStatus.UNAVAILABLE
            return BytesResult(status, reason=told.get("reason"))
        with self._span("computer.call", **{"computer.op": "receive"}):
            result = await self._invoke(scope, "readFiles", {"paths": [told["at"]]}, _CALL_SECONDS)
        return BytesResult(SandboxStatus.OK, data=_file_in(result["content"], told["sha256"]),
                           sha256=told["sha256"])

    async def _invoke(
        self, scope: str, tool: str, arguments: dict[str, Any], seconds: float,
    ) -> dict[str, Any]:
        """One tool of AWS's on the scope's machine, and the whole of what it answered."""
        machine = await self._machine(scope)

        def _call() -> dict[str, Any]:
            whole: dict[str, Any] = {"stdout": "", "content": [], "failed": None}
            reply = self._client.invoke_code_interpreter(
                codeInterpreterIdentifier=self._interpreter, sessionId=machine.session,
                name=tool, arguments=arguments)
            for event in reply["stream"]:
                result = event.get("result", {})
                whole["stdout"] += result.get("structuredContent", {}).get("stdout") or ""
                whole["content"] += result.get("content", [])
                whole["failed"] = whole["failed"] or result.get("isError", False)
            return whole

        try:
            whole = await self._aws(_call, seconds)
        except NoAnswerError as exc:
            if str(exc) != "ResourceNotFoundException":
                raise NoAnswerError(f"AWS did not answer for the computer ({exc})") from None
            await self._end(scope, self._open.get(scope))
            raise UnavailableError(_ENDED) from None
        if whole["failed"] is not False:  # none came, or it broke off after it had begun
            raise NoAnswerError(f"the computer did not say how it ended ({tool})")
        return whole

    async def _aws(
        self, call: Callable[[], T], seconds: float, *, on: ThreadPoolExecutor | None = None,
    ) -> T:
        # What AWS says about a failure may quote what was sent, so only its name is kept.
        try:
            return await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(on or self._threads, call), seconds)
        except ClientError as exc:
            raise NoAnswerError(exc.response.get("Error", {}).get("Code", "unknown")) from None
        except (BotoCoreError, HTTPError, OSError) as exc:  # the last two while an answer streams
            raise NoAnswerError(type(exc).__name__) from None

    # -- the machine of a scope --------------------------------------------

    async def _machine(self, scope: str) -> _Machine:
        # Calls that come together share it. One that is given up does not stop the beginning, whose
        # machine has to be known to be ended.
        if scope in self._ended:
            self._ended.discard(scope)
            raise UnavailableError(_ENDED)
        beginning = self._open.get(scope)
        if beginning is None:
            beginning = self._open[scope] = asyncio.ensure_future(self._begin(scope))

            def _forget(done: asyncio.Task[_Machine]) -> None:
                failed = done.cancelled() or done.exception() is not None
                if failed and self._open.get(scope) is done:
                    del self._open[scope]

            beginning.add_done_callback(_forget)
        machine = await asyncio.shield(beginning)
        if machine.left <= 3 * _SLACK_SECONDS:
            await self._end(scope, beginning)
            raise UnavailableError(_ENDED)
        return machine

    async def _begin(self, scope: str) -> _Machine:
        row, me = _row(scope), uuid4().hex
        before = await self._holds.last_holder(row)
        if not await self._holds.take(row, me):
            raise UnavailableError("it is busy with other work of the same people; try again later")
        machine = None
        try:
            if before is not None and before.startswith(_MACHINE):
                await self._stop(before.removeprefix(_MACHINE))
            with self._span("computer.open"):
                begun = await self._aws(lambda: self._client.start_code_interpreter_session(
                    codeInterpreterIdentifier=self._interpreter,
                    sessionTimeoutSeconds=self._seconds), _CALL_SECONDS)
            machine = _Machine(begun["sessionId"], monotonic() + self._seconds)
            if not await self._holds.take(row, machine.holder, replaces=me):
                raise UnavailableError("other work took the computer over")
        except BaseException as exc:
            if machine is not None:
                await self._stop(machine.session)
            await self._holds.release(row, me)
            if isinstance(exc, NoAnswerError):
                raise NoAnswerError(f"AWS gave no computer ({exc})") from None
            raise
        machine.keeper = asyncio.ensure_future(self._keep(scope, machine))
        return machine

    async def _keep(self, scope: str, machine: _Machine) -> None:
        # The machine ends with its time, or with the row: then others may begin one for this scope.
        sure_until = monotonic() + self._holds.seconds
        while machine.left > _SLACK_SECONDS and monotonic() < sure_until:
            await asyncio.sleep(min(self._holds.seconds / 4, machine.left - _SLACK_SECONDS))
            asked = monotonic()
            try:
                if not await self._holds.renew(_row(scope), machine.holder):
                    break
            except Exception as exc:  # noqa: BLE001 — an unread row is unknown until it runs out
                log.warning("a computer's hold was not renewed (%s)", type(exc).__name__)
                continue
            sure_until = asked + self._holds.seconds
        self._ended.add(scope)
        await self._end(scope, self._open.get(scope))

    async def _end(self, scope: str, beginning: asyncio.Task[_Machine] | None) -> None:
        # The row stays when AWS does not say that the machine ended: it runs out, and whoever takes
        # it next tries again.
        if beginning is None or self._open.get(scope) is not beginning:
            return
        del self._open[scope]
        try:
            machine = await beginning
        except Exception:  # noqa: BLE001 — it never began, and whoever asked was told why
            return
        if machine.keeper is not None and machine.keeper is not asyncio.current_task():
            machine.keeper.cancel()
        if await self._stop(machine.session):
            try:
                await self._holds.release(_row(scope), machine.holder)
            except Exception as exc:  # noqa: BLE001 — the row runs out on its own
                log.warning("a computer's hold was not released (%s)", type(exc).__name__)

    async def _stop(self, session: str) -> bool:
        with self._span("computer.end"):
            try:
                await self._aws(lambda: self._client.stop_code_interpreter_session(
                    codeInterpreterIdentifier=self._interpreter, sessionId=session),
                    _CALL_SECONDS, on=self._ending)
            except NoAnswerError as exc:
                if str(exc) == "ResourceNotFoundException":
                    return True  # it had ended already
                log.warning("a computer was not ended (%s); it ends at its time", exc)
                return False
        return True


def _row(scope: str) -> str:
    return f"computer:{scope}"


def _too_large(size: int) -> str:
    return f"file is {size} bytes, and this computer hands over at most {MAX_TRANSFER_BYTES}"


def _file_in(content: list[dict[str, Any]], digest: str) -> bytes:
    """The one file AWS handed over, as text or bytes, if it is the one the machine described."""
    for block in content:
        held = block.get("resource") or {}
        data = held.get("blob")
        if data is None and isinstance(held.get("text"), str):
            data = held["text"].encode()
        if data is not None and hashlib.sha256(data).hexdigest() == digest:
            return bytes(data)
    raise UnavailableError("the bytes received are not the file's")
