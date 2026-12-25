"""AgentCore Code Interpreter below botocore's last step, with no network: the client, its check of
what is asked, the signature and the parsing are the library's own. The answers have the shape of
AWS's documentation (API_InvokeCodeInterpreter and API_StartCodeInterpreterSession in the AgentCore
API reference). Each session is a folder, and the code it is given runs there for real."""

from __future__ import annotations

import base64
import itertools
import json
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from botocore.awsrequest import AWSResponse

from nora.infra.computer.code_interpreter import CodeInterpreterRuntime, interpreter_client
from tests.unit.bedrock_wire import _Raw, frame

REGION, IDENTIFIER = "ap-southeast-1", "Nora-a1b2c3d4e5"
ARN = f"arn:aws:bedrock-agentcore:{REGION}:000000000000:code-interpreter-custom/{IDENTIFIER}"
SESSION_HEADER = "x-amzn-code-interpreter-session-id"


class MemoryHolds:
    """`SqlRoomHolds` for one process: who holds a row, without its clock."""

    seconds = 60.0

    def __init__(self) -> None:
        self.rows: dict[str, str] = {}

    async def take(self, room: str, holder: str, *, replaces: str | None = None) -> bool:
        if self.rows.get(room) not in (None, replaces):
            return False
        self.rows[room] = holder
        return True

    async def renew(self, room: str, holder: str) -> bool:
        return self.rows.get(room) == holder

    async def release(self, room: str, holder: str) -> None:
        if self.rows.get(room) == holder:
            del self.rows[room]

    async def last_holder(self, room: str) -> str | None:
        return self.rows.get(room)


class CodeInterpreterWire:
    def __init__(self, root: Path) -> None:
        self._root, self._numbers = root, itertools.count()
        self.live: dict[str, Path] = {}
        self.stopped: list[str] = []
        #: Each request: its operation, its body, and its whole text as it leaves.
        self.asked: list[tuple[str, dict[str, Any], str]] = []
        #: The next answers to an operation, in place of the right one: `(status, code)`.
        self.refuse: dict[str, list[tuple[int, str]]] = {}
        self.garble = False
        #: `executeCode` is answered with this one result, or with none, or by who listens there.
        self.instead: list[dict[str, Any]] | None = None
        self.elsewhere = ""
        #: A command may end; until then it holds the thread that waits for it.
        self.may_end = threading.Event()
        self.may_end.set()
        #: A session is asked for, may be given, and has ended.
        self.asked_for, self.may_begin, self.has_ended = (threading.Event() for _ in range(3))
        self.may_begin.set()

    def client(self, seconds: float = 30) -> Any:
        """A client that speaks to this. Its caller has a made-up sign-in."""
        client = interpreter_client(REGION, seconds=seconds)
        client.meta.events.register("before-send.bedrock-agentcore", self._answer)
        return client

    def runtime(self, holds: Any = None, **more: Any) -> CodeInterpreterRuntime:
        return CodeInterpreterRuntime(**{
            "interpreter": IDENTIFIER, "client": self.client(), "holds": holds or MemoryHolds(),
            "session_seconds": 900, **more})

    def operations(self) -> list[str]:
        return [operation for operation, *_ in self.asked]

    def _answer(self, request: Any, **_: Any) -> AWSResponse | None:
        url = urlsplit(request.url)
        assert url.hostname == f"bedrock-agentcore.{REGION}.amazonaws.com"
        assert url.path.startswith(f"/code-interpreters/{IDENTIFIER}/")
        body = json.loads(request.body or b"{}")
        operation = body.get("name") or url.path.rpartition("/")[2]
        self.asked.append((operation, body, f"{request.url} {dict(request.headers)} {body}"))
        if self.refuse.get(operation):
            return self._refused(request, *self.refuse[operation].pop(0))
        if operation == "start":
            self.asked_for.set()
            assert self.may_begin.wait(10)
            session = f"01SESSION{next(self._numbers):04d}"
            self.live[session] = self._root / session
            self.live[session].mkdir()
            return self._json(request, {
                "codeInterpreterIdentifier": IDENTIFIER, "sessionId": session,
                "createdAt": datetime.now(UTC).isoformat()})
        if operation == "stop":
            [session] = parse_qs(url.query)["sessionId"]
            if self.live.pop(session, None) is None:
                return self._refused(request, 404, "ResourceNotFoundException")
            self.stopped.append(session)
            self.has_ended.set()
            return self._json(request, {
                "codeInterpreterIdentifier": IDENTIFIER, "sessionId": session,
                "lastUpdatedAt": datetime.now(UTC).isoformat()})
        session = request.headers[SESSION_HEADER]
        folder = self.live.get(session.decode() if isinstance(session, bytes) else session)
        if folder is None:
            return self._refused(request, 404, "ResourceNotFoundException")
        if operation == "executeCode" and self.elsewhere:
            request.url = self.elsewhere  # the library sends it itself, and reads what comes
            return None
        results = [getattr(self, f"_{operation}")(folder, body["arguments"])]
        if operation == "executeCode" and self.instead is not None:
            results = self.instead
        return AWSResponse(
            request.url, 200, {"content-type": "application/vnd.amazon.eventstream"},
            _Raw([frame(("result", result)) for result in results]))

    def _json(self, request: Any, body: dict[str, Any], status: int = 200,
              **headers: str) -> AWSResponse:
        return AWSResponse(request.url, status, {"content-type": "application/json", **headers},
                           _Raw([json.dumps(body).encode()]))

    def _refused(self, request: Any, status: int, code: str) -> AWSResponse:
        return self._json(request, {"message": "generated words that quote the request"}, status,
                          **{"x-amzn-errortype": code})

    def _executeCode(self, folder: Path, asked: dict[str, Any]) -> dict[str, Any]:
        assert asked["language"] == "python"
        assert self.may_end.wait(20)
        ran = subprocess.run([sys.executable, "-"], input=asked["code"], cwd=folder,
                             capture_output=True, text=True)
        return {
            "content": [{"type": "text", "text": ran.stdout or ran.stderr}],
            "structuredContent": {"stdout": ran.stdout, "stderr": ran.stderr,
                                  "exitCode": ran.returncode, "executionTime": 0.01},
            "isError": ran.returncode != 0}

    def _writeFiles(self, folder: Path, asked: dict[str, Any]) -> dict[str, Any]:
        for each in asked["content"]:
            (folder / each["path"]).write_bytes(base64.b64decode(each["blob"]))
        return {"content": [{"type": "text", "text": "Successfully wrote all files"}],
                "isError": False}

    def _readFiles(self, folder: Path, asked: dict[str, Any]) -> dict[str, Any]:
        content = []
        for path in asked["paths"]:
            data = (folder / path).read_bytes()
            if self.garble:
                data = data[:-1] + b"?"
            try:
                # Seen on a real one: the line ends of a text are changed.
                text = data.decode().replace("\r\n", "\n").replace("\r", "\n")
                held = {"type": "text", "text": text}
            except UnicodeDecodeError:
                held = {"type": "blob", "blob": base64.b64encode(data).decode()}
            content.append({"type": "resource", "resource": {
                "uri": f"file:///{path}", "mimeType": "application/octet-stream", **held}})
        return {"content": content, "isError": False}
