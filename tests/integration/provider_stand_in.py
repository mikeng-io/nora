"""A stand-in for Discord's sign-in, for a Kratos in a container that is set up as shipped.

Kratos keeps Discord's own addresses: its way out is a proxy that ends at this stand-in, whose
certificate it trusts. The stand-in knows whoever a test says is there; `approve` is the person
pressing «authorize» on Discord's page.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import ssl
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from tests.integration.managed_ory import _free_loopback_port

CLIENT_ID, CLIENT_SECRET = "generated-client", "generated-client-secret"
_HOST = "discord.com"
_API = "/api/v9"


@dataclass
class ProviderStandIn:
    away: bool = False
    slow_seconds: float = 0.0
    grants_scope: bool = True
    _codes: dict[str, tuple[str, dict[str, str]]] = field(default_factory=dict)
    _tokens: dict[str, str] = field(default_factory=dict)

    def approve(self, url: str, account: str) -> dict[str, str]:
        """What Discord sends the browser back with once `account` allowed the sign-in."""
        assert url.startswith(f"https://{_HOST}{_API}/oauth2/authorize?"), url
        query = {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
        assert (query["client_id"], query["scope"]) == (CLIENT_ID, "identify")
        code = uuid.uuid4().hex
        self._codes[code] = (account, query)
        return {"code": code, "state": query["state"]}

    async def _token(self, request: web.Request) -> web.Response:
        await asyncio.sleep(self.slow_seconds)
        if self.away:
            return web.Response(status=502)
        form = await request.post()
        # Discord takes the client either way, and Kratos tries the second when the first fails.
        client = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        if (request.headers.get("Authorization") != f"Basic {client}"
                and (form.get("client_id"), form.get("client_secret"))
                != (CLIENT_ID, CLIENT_SECRET)):
            return web.json_response({"error": "invalid_client"}, status=401)
        account, asked = self._codes.pop(str(form.get("code")), ("", {}))
        digest = hashlib.sha256(str(form.get("code_verifier", "")).encode()).digest()
        proved = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        # As at Discord, a code asked for without a proof key is given to whoever brings it.
        if (not account or form.get("redirect_uri") != asked["redirect_uri"]
                or asked.get("code_challenge", proved) != proved):
            return web.json_response({"error": "invalid_grant"}, status=400)
        token = uuid.uuid4().hex
        self._tokens[token] = account
        return web.json_response({
            "access_token": token, "token_type": "Bearer", "expires_in": 300,
            "scope": asked["scope"] if self.grants_scope else ""})

    async def _me(self, request: web.Request) -> web.Response:
        account = self._tokens.get(request.headers.get("Authorization", "").removeprefix("Bearer "))
        if self.away or account is None:
            return web.Response(status=502 if self.away else 401)
        return web.json_response({"id": account, "username": "somebody", "discriminator": "0"})


def provider_certificate(folder: Path, host: str = _HOST) -> Path:
    """A certificate for `host` with its key, trusted by whoever trusts this file."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now, day = datetime.datetime.now(datetime.UTC), datetime.timedelta(days=1)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - day).not_valid_after(now + day)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256()))
    path = folder / "provider.pem"
    path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    path.chmod(0o644)  # Kratos runs as its own user
    return path


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()


@asynccontextmanager
async def provider_stand_in(port: int, certificate: Path) -> AsyncIterator[ProviderStandIn]:
    """Serve one behind the proxy on `port`, which leads nowhere else."""
    stand_in, inside = ProviderStandIn(), free_port()

    async def _proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asked = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")[0]
        if asked != f"CONNECT {_HOST}:443 HTTP/1.1".encode():
            writer.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            writer.close()
            return
        inner_reader, inner_writer = await asyncio.open_connection("127.0.0.1", inside)
        writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
        await asyncio.gather(_copy(reader, inner_writer), _copy(inner_reader, writer))

    app = web.Application()
    app.router.add_post(f"{_API}/oauth2/token", stand_in._token)
    app.router.add_get(f"{_API}/users/@me", stand_in._me)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(certificate)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", inside, ssl_context=tls).start()
        # Every interface, because a container on Linux reaches the host by its bridge address.
        proxy = await asyncio.start_server(_proxy, "0.0.0.0", port)
        try:
            yield stand_in
        finally:
            proxy.close()
    finally:
        await runner.cleanup()


def free_port() -> int:
    return _free_loopback_port()
