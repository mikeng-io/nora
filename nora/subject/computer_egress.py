"""Serve an eval computer's HTTP requests directly from the active URL world."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import re
import ssl
from collections.abc import AsyncIterator
from http import HTTPStatus
from tempfile import NamedTemporaryFile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from multidict import CIMultiDict

from nora.subject.computer_manifest import (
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
) -> AsyncIterator[None]:
    """Open only while a case owns the URL world and network guard."""
    if manifest is None:
        yield
        return
    async with _listen(manifest, world):
        yield


@contextlib.asynccontextmanager
async def _listen(manifest: ComputerManifest, world: UrlWorld) -> AsyncIterator[None]:
    connections: set[asyncio.Task[None]] = set()

    async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None  # noqa: S101 - asyncio schedules this callback as a task
        connections.add(task)
        try:
            async with asyncio.timeout(10):
                await _serve(reader, writer, manifest, world)
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError,
                asyncio.LimitOverrunError):
            pass
        finally:
            writer.transport.abort()
            connections.discard(task)

    server = await asyncio.start_server(accept, LOOPBACK, manifest.port)
    try:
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
                 manifest: ComputerManifest, world: UrlWorld) -> None:
    method, target, headers = await _request(reader)
    command = hmac.compare_digest(headers.get("Proxy-Authorization", "").encode("latin-1"),
                                  manifest.command_authorization.encode())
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
    if command or controlled:
        response = world.fetch(method, url)
    else:
        if evidence := current():
            evidence.record(WORLD_BROWSER_INTERNAL, method=method, url=redacted_url(url))
        response = URL_UNAVAILABLE
    await _answer(writer, method, response)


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
