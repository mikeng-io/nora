"""AWS below botocore's last step: one bucket and a role's credentials, with no network. The
addresses, the proxies, the signing and the parsing are the library's own."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from botocore.awsrequest import AWSResponse, HeadersDict
from botocore.exceptions import EndpointConnectionError
from botocore.httpsession import URLLib3Session

from tests.unit.bedrock_wire import made_up_sign_in

REGION = "ap-southeast-1"
BUCKET = "made-up-files"
HOST = f"{BUCKET}.s3.{REGION}.amazonaws.com"
#: Where a container asks for the credentials of its own role.
ROLE_HOST = "169.254.170.2"
SECRET = "made-up-role-secret"  # noqa: S105 — generated, never a real one
TOKEN = "made-up-role-token"  # noqa: S105 — generated, never a real one


_library_send = URLLib3Session.send


class _Raw:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self, count: int | None = None) -> bytes:
        count = len(self._body) if count is None else count
        part, self._body = self._body[:count], self._body[count:]
        return part

    def stream(self, *_: Any, **__: Any) -> Iterator[bytes]:
        yield self.read()

    def close(self) -> None:
        self._body = b""


def _unchunked(body: bytes) -> bytes:
    """The object in an `aws-chunked` body, which is how the library uploads over TLS."""
    whole = b""
    while size := int((line := body.partition(b"\r\n"))[0], 16):
        whole, body = whole + line[2][:size], line[2][size + 2:]
    return whole


@dataclass
class Sent:
    method: str
    url: str
    proxy: str | None
    headers: dict[str, str]
    trusts: Any
    timeout: tuple[float, float]


@dataclass
class FakeAws:
    """`credentials` holds each answer's seconds of life; the last one is given again."""

    credentials: list[float] = field(default_factory=lambda: [3600.0])
    token: str = TOKEN
    region: str = REGION
    exists: bool = True
    refuses: bool = False
    away: bool = False
    objects: dict[str, bytes] = field(default_factory=dict)
    sent: list[Sent] = field(default_factory=list)
    signed_in: int = 0

    def send(self, session: Any, request: Any) -> AWSResponse:
        headers = {name.lower(): value.decode() if isinstance(value, bytes) else str(value)
                   for name, value in request.headers.items()}
        address = urlsplit(request.url)
        if address.hostname == ROLE_HOST:
            return self._role(request)
        # The library's own reading of the environment, asked as its real `send` asks it.
        proxy = session._proxy_config.proxy_url_for(request.url)
        wait = session._timeout
        self.sent.append(Sent(request.method, request.url, proxy, headers, session._verify,
                              (wait.connect_timeout, wait.read_timeout)))
        if any("\n" in value for value in headers.values()):
            # The library's real last step quotes the header it refuses. Plain HTTP checks each
            # one before it connects, so nothing is sent.
            request.url = "http://127.0.0.1:9/"
            return _library_send(session, request)
        if self.away:
            raise EndpointConnectionError(endpoint_url=request.url)
        return self._store(request, address.path.lstrip("/"), headers)

    def _role(self, request: Any) -> AWSResponse:
        self.signed_in += 1
        lasts = self.credentials.pop(0) if len(self.credentials) > 1 else self.credentials[0]
        ends = datetime.now(UTC) + timedelta(seconds=lasts)
        return AWSResponse(request.url, 200, HeadersDict(), _Raw(json.dumps({
            "AccessKeyId": f"ROLE{self.signed_in}", "SecretAccessKey": SECRET,
            "Token": self.token, "Expiration": ends.isoformat()}).encode()))

    def _store(self, request: Any, key: str, headers: dict[str, str]) -> AWSResponse:
        def _answer(status: int, body: bytes = b"", code: str = "", **more: str) -> AWSResponse:
            if code:
                body = f"<Error><Code>{code}</Code><Message>{code}</Message></Error>".encode()
            sized = HeadersDict({"content-length": str(len(body)), **more})
            return AWSResponse(request.url, status, sized,
                               _Raw(b"" if request.method == "HEAD" else body))

        asked_in = str(urlsplit(request.url).hostname).partition("s3.")[2].partition(".")[0]
        if self.exists and asked_in != self.region:
            return _answer(301, code="PermanentRedirect", **{"x-amz-bucket-region": self.region})
        if self.refuses:
            return _answer(403, code="AccessDenied")
        if not self.exists:
            return _answer(404, code="NoSuchBucket")
        if not key:
            return _answer(200, **{"x-amz-bucket-region": self.region})
        if request.method == "PUT":
            chunked = headers.get("content-encoding") == "aws-chunked"
            self.objects[key] = _unchunked(request.body.read()) if chunked else request.body
            return _answer(200)
        held = self.objects.get(key)
        if held is None:
            return _answer(404, code="NoSuchKey")
        etag = {"etag": f'"{hashlib.sha256(held).hexdigest()}"'}
        if asked := headers.get("range"):
            first, last = map(int, asked.removeprefix("bytes=").split("-"))
            return _answer(206, held[first:last + 1], **etag)
        return _answer(200, held, **etag)


def made_up_role(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeAws:
    """This process as a container with a role on a made-up AWS, and nothing of this machine's."""
    made_up_sign_in(monkeypatch, tmp_path)
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "/role")
    # The library sleeps between its attempts.
    monkeypatch.setattr("botocore.retryhandler.delay_exponential", lambda **_: 0)
    aws = FakeAws()
    monkeypatch.setattr(URLLib3Session, "send", lambda session, request: aws.send(
        session, request))
    return aws
