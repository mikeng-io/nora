"""A Bedrock Runtime stand-in below botocore: real clients, signing and parsing, no network."""

from __future__ import annotations

import json
import struct
import threading
from binascii import crc32
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest
from botocore.awsrequest import AWSResponse

from nora.agent.bedrock import BedrockConnection

REGION = "ap-southeast-1"
NOVA = "global.amazon.nova-2-lite-v1:0"
ERGO = "global.amazon.ergo-1.0"
USAGE = {"inputTokens": 10, "outputTokens": 4, "totalTokens": 14}

Event = tuple[str, dict[str, Any]]


def made_up_sign_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A made-up sign-in and nothing of this machine's; returns the profile file AWS reads."""
    profile = tmp_path / "aws-config"
    profile.write_text("")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(profile))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "absent"))
    monkeypatch.setenv("BOTO_CONFIG", str(tmp_path / "absent"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "generated")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "generated")
    for name in ("AWS_PROFILE", "AWS_SESSION_TOKEN", "AWS_BEARER_TOKEN_BEDROCK"):
        monkeypatch.delenv(name, raising=False)
    return profile


def _header(name: str, value: str) -> bytes:
    raw = value.encode()
    return bytes([len(name)]) + name.encode() + b"\x07" + struct.pack("!H", len(raw)) + raw


def frame(event: Event) -> bytes:
    """One `application/vnd.amazon.eventstream` message."""
    name, payload = event
    kind = "exception" if name.endswith("Exception") else "event"
    body = json.dumps(payload).encode()
    headers = (_header(f":{kind}-type", name) + _header(":content-type", "application/json")
               + _header(":message-type", kind))
    prelude = struct.pack("!II", 16 + len(headers) + len(body), len(headers))
    head = prelude + struct.pack("!I", crc32(prelude)) + headers + body
    return head + struct.pack("!I", crc32(head))


def answer(*blocks: dict[str, Any], stop: str = "end_turn",
           usage: dict[str, int] | None = USAGE) -> list[Event]:
    """The ConverseStream events for one assistant message; `usage=None` leaves it unreported."""
    events: list[Event] = [("messageStart", {"role": "assistant"})]
    for index, block in enumerate(blocks):
        if use := block.get("toolUse"):
            start = {"toolUse": {"toolUseId": use["toolUseId"], "name": use["name"]}}
            events.append(("contentBlockStart", {"contentBlockIndex": index, "start": start}))
            deltas = [{"toolUse": {"input": json.dumps(use["input"])}}]
        elif reasoning := block.get("reasoningContent"):
            deltas = [{"reasoningContent": {key: value}} for key, value in reasoning.items()]
        else:
            deltas = [{"text": block["text"]}]
        events += [("contentBlockDelta", {"contentBlockIndex": index, "delta": delta})
                   for delta in deltas]
        events.append(("contentBlockStop", {"contentBlockIndex": index}))
    events.append(("messageStop", {"stopReason": stop}))
    if usage is not None:
        events.append(("metadata", {"usage": usage, "metrics": {"latencyMs": 5}}))
    return events


class _Raw:
    """The urllib3 body botocore reads: chunks, and a close it can be asked for."""

    def __init__(self, chunks: Iterable[bytes]) -> None:
        self._chunks = chunks
        self.closed = threading.Event()

    def stream(self, *_: Any, **__: Any) -> Iterator[bytes]:
        yield from self._chunks

    def close(self) -> None:
        self.closed.set()


def _refused_mark(asked: dict[str, Any], *, nova: bool) -> str | None:
    """Bedrock's refusal of a mark for what it keeps, or None. Measured on Nova 2 Lite: a mark in a
    message is taken directly after a text, and never next to a tool's result alone."""
    for place, message in enumerate(asked["messages"]):
        for at, block in enumerate(message["content"]):
            if "cachePoint" in block and not (nova and at and "text" in message["content"][at - 1]):
                return (f"Malformed input request: #/messages/{place}/content/{at}: "
                        "extraneous key [cachePoint] is not permitted")
    return None


class BedrockWire:
    """Answers each HTTP attempt with the next reply: events, `(status, code, message)` (the
    message is optional), or an exception. A mark that Bedrock refuses is refused here too."""

    def __init__(self, *replies: Any, region: str = REGION) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.sizes: list[int] = []
        self.bodies: list[_Raw] = []
        self.arrived = threading.Event()
        self.connection = BedrockConnection(region=region, timeout_seconds=30.0)
        # Registered after the connection's own guard, so a refused attempt never arrives here.
        self.connection.client.meta.events.register("before-send.bedrock-runtime", self._answer)

    def _answer(self, request: Any, **_: Any) -> AWSResponse:
        self.requests.append(json.loads(request.body))
        self.sizes.append(len(request.body))
        self.headers.append({
            key.lower(): value.decode() if isinstance(value, bytes) else str(value)
            for key, value in request.headers.items()})
        self.arrived.set()
        refused = _refused_mark(self.requests[-1], nova="nova" in request.url)
        reply = (400, "ValidationException", refused) if refused else self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, tuple):
            status, code, *message = reply
            raw = _Raw([json.dumps({"message": message[0] if message else "refused"}).encode()])
            return AWSResponse(request.url, status, {
                "x-amzn-errortype": code, "content-type": "application/json"}, raw)
        chunks: Callable[[], Iterable[bytes]] = (
            reply if callable(reply) else lambda: [frame(event) for event in reply])
        raw = _Raw(chunks())
        self.bodies.append(raw)
        return AWSResponse(
            request.url, 200, {"content-type": "application/vnd.amazon.eventstream"}, raw)
