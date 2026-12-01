"""Serve an eval computer's HTTP requests directly from the active URL world."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import re
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from http import HTTPStatus
from tempfile import NamedTemporaryFile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from multidict import CIMultiDict

from nora.subject.computer_manifest import (
    BROWSER_PROXY_START,
    LOOPBACK,
    TARGET_HEADER,
    ComputerManifest,
    certificate,
    new_key,
    private_key_pem,
)
from nora.subject.eval_evidence import current
from nora.subject.url_world import (
    URL_UNAVAILABLE,
    WORLD_BROWSER_INTERNAL,
    ReplayResponse,
    UrlWorld,
    http_url,
    redacted_url,
)


@contextlib.asynccontextmanager
async def serve_url_world(
    manifest: ComputerManifest | None, world: UrlWorld,
    *, warm_browser: Callable[[], Awaitable[None]] | None = None,
) -> AsyncIterator[None]:
    """Open only while a case owns the URL world and network guard."""
    if manifest is None:
        yield
        return
    async with _listen(manifest, world, warm_browser):
        yield


@contextlib.asynccontextmanager
async def _listen(manifest: ComputerManifest, world: UrlWorld,
                  warm_browser: Callable[[], Awaitable[None]] | None) -> AsyncIterator[None]:
    connections: set[asyncio.Task[None]] = set()
    warming = warm_browser is not None

    async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None  # noqa: S101 - asyncio schedules this callback as a task
        connections.add(task)
        try:
            async with asyncio.timeout(10):
                await _serve(reader, writer, manifest, world, lambda: warming)
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError,
                asyncio.LimitOverrunError):
            pass
        finally:
            writer.transport.abort()
            connections.discard(task)

    server = await asyncio.start_server(accept, LOOPBACK, manifest.port)
    try:
        if warm_browser is not None:
            await warm_browser()
        warming = False
        yield
    finally:
        server.close()
        for connection in tuple(connections):
            connection.cancel()
        await asyncio.gather(*connections, return_exceptions=True)
        await server.wait_closed()


async def _request(reader: asyncio.StreamReader) -> tuple[str, str, CIMultiDict[str]]:
    head = await reader.readuntil(b"\r\n\r\n")
    start, *fields = head[:-4].decode("latin-1").split("\r\n")
    method, target, version = start.split(" ")
    if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", method) or version not in {
        "HTTP/1.0", "HTTP/1.1",
    }:
        raise ValueError("unsupported proxy request")
    headers = CIMultiDict((name, value.strip()) for name, value in
                          (field.split(":", 1) for field in fields))
    return method, target, headers


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 manifest: ComputerManifest, world: UrlWorld,
                 warming: Callable[[], bool]) -> None:
    method, target, headers = await _request(reader)
    authorization = headers.get("Proxy-Authorization", "").encode("latin-1")
    browser = hmac.compare_digest(authorization, manifest.browser_authorization.encode())
    command = hmac.compare_digest(authorization, manifest.command_authorization.encode())
    if warming():
        if method == "GET" and target == BROWSER_PROXY_START:
            await _authenticate_browser(reader, writer, manifest, browser)
            return
        if not browser:
            # The subject has not started. Cold Chrome connections cannot open a tunnel.
            return
    if method == "CONNECT":
        origin = http_url(f"https://{target}")
        if origin != origin.origin():
            raise ValueError("invalid CONNECT authority")
        host = origin.host
        assert host is not None  # noqa: S101 - http_url requires a host
        context = _tls_context(manifest, host)
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()
        await writer.start_tls(context)
        method, target, headers = await _request(reader)
        if not target.startswith("/"):
            raise ValueError("expected an origin-form target")
        url = http_url(str(origin.origin()) + target)
    else:
        url = http_url(target)
        if url.scheme != "http":
            raise ValueError("HTTPS requires CONNECT")
    controlled = hmac.compare_digest(headers.get(TARGET_HEADER, "").encode("latin-1"),
                                     manifest.request_token.encode())
    if browser and not controlled:
        if evidence := current():
            evidence.record(WORLD_BROWSER_INTERNAL, method=method, url=redacted_url(url))
        response = URL_UNAVAILABLE
    else:
        channel = "browser" if browser else "command" if command else "unattributed"
        response = world.fetch(method, url, channel=channel)
    await _answer(writer, method, response)


async def _authenticate_browser(reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                                manifest: ComputerManifest, authenticated: bool) -> None:
    if not authenticated:
        writer.write(b'HTTP/1.1 407 Proxy Authentication Required\r\n'
                     b'Proxy-Authenticate: Basic realm="Nora eval browser"\r\n'
                     b'Content-Length: 0\r\n\r\n')
        await writer.drain()
        method, target, headers = await _request(reader)
        if (method != "GET" or target != BROWSER_PROXY_START or not hmac.compare_digest(
                headers.get("Proxy-Authorization", "").encode("latin-1"),
                manifest.browser_authorization.encode())):
            return
    await _answer(writer, "GET", ReplayResponse(
        200, {"Content-Type": "text/html"}, b'<link rel="icon" href="data:,">Proxy ready'))


def _tls_context(manifest: ComputerManifest, host: str) -> ssl.SSLContext:
    identity: x509.GeneralName
    try:
        identity = x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        identity = x509.DNSName(host.encode("idna").decode("ascii"))
    key = new_key()
    leaf = (certificate("Nora eval URL world", key).issuer_name(manifest.ca.subject)
            .add_extension(x509.SubjectAlternativeName([identity]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                manifest.key.public_key()), critical=False)
            .sign(manifest.key, hashes.SHA256()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with NamedTemporaryFile(dir=manifest.directory) as chain:
        chain.write(leaf.public_bytes(serialization.Encoding.PEM))
        chain.write(manifest.ca.public_bytes(serialization.Encoding.PEM))
        chain.write(private_key_pem(key))
        chain.flush()
        context.load_cert_chain(chain.name)
    return context


async def _answer(writer: asyncio.StreamWriter, method: str, response: ReplayResponse) -> None:
    status = response.status
    try:
        reason = HTTPStatus(status).phrase
    except ValueError:
        reason = ""
    headers = CIMultiDict(response.headers)
    headers["Connection"] = "close"
    headers["Content-Length"] = str(len(response.body_bytes))
    headers.popall("Transfer-Encoding", None)
    headers.setdefault("Content-Type", "text/plain; charset=utf-8")
    head = "".join(f"{name}: {value}\r\n" for name, value in headers.items())
    writer.write(f"HTTP/1.1 {status} {reason}\r\n{head}\r\n".encode("latin-1"))
    if method != "HEAD":
        writer.write(response.body_bytes)
    await writer.drain()
    writer.close()
    await writer.wait_closed()
