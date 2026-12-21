"""The embedding service and model fingerprint an evaluation plan declares."""

from __future__ import annotations

import socket
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlsplit

from nora.infra.embedder import fingerprint

EMBEDDER_PATH = "memory.index.embedder_url"
#: The embedder as the eval host reaches it, when that differs from the deployment's URL.
EVAL_EMBEDDER_URL_ENV = "NORA_EVAL_EMBEDDER_URL"
_PORTS = {"http": 80, "https": 443}
_REQUESTS = (("GET", "/props"), ("GET", "/health"),
             ("POST", "/tokenize"), ("POST", "/embedding"))


def plain_upstream(url: str) -> str:
    """`url` if it is a plain http(s) endpoint: a host, a nonzero port, no credentials, query or
    fragment. Anything else refuses without echoing it."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError("embedder requires a plain http(s) upstream") from None
    if ("?" in url or "#" in url or parts.scheme not in _PORTS or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or port == 0):
        raise ValueError("embedder requires a plain http(s) upstream")
    return url


def _loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    if host is None:
        return False
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class EmbedderDependency:
    """An offline world supplies the service, or a live plan declares its upstream."""

    fingerprint: str
    upstream: str | None = None

    def __post_init__(self) -> None:
        if not self.fingerprint:
            raise ValueError("embedder fingerprint is missing")
        if self.upstream is not None:
            plain_upstream(self.upstream)

    @property
    def upstream_host(self) -> str | None:
        return urlsplit(self.upstream).hostname if self.upstream is not None else None

    @property
    def remote_upstream(self) -> bool:
        return self.upstream is not None and not _loopback(self.upstream_host)

    @classmethod
    def configured(cls, index, *, live: bool) -> EmbedderDependency | None:
        """The same fingerprint used to select vectors in the subject."""
        if not index.embed:
            return None
        url = index.embedder_url
        upstream = url if live or _loopback(urlsplit(url).hostname) else None
        return cls(fingerprint(index.embedder_model), upstream)

    def verify(self, index) -> None:
        """Refuse configuration drift before any embedding request can be admitted."""
        if self != self.configured(index, live=self.remote_upstream):
            raise ValueError("embedder dependency changed (URL or fingerprint)")

    def resolve(self) -> ResolvedEmbedder | None:
        """Pin a live upstream before the network guard installs."""
        if self.upstream is None:
            return None
        parts = urlsplit(self.upstream)
        host = parts.hostname or ""
        port = parts.port or _PORTS[parts.scheme]
        addresses = frozenset(
            (str(item[4][0]), port)
            for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        )
        if not addresses:
            raise ValueError("embedder upstream resolves to no address")
        if _loopback(host) and any(not _loopback(address) for address, _ in addresses):
            raise ValueError("loopback embedder resolved to a non-loopback address")
        return ResolvedEmbedder(parts.scheme, host, port, parts.path.rstrip("/"), addresses)


@dataclass(frozen=True, slots=True)
class ResolvedEmbedder:
    """The pinned endpoint admits only the embedding protocol's fixed routes."""

    scheme: str
    host: str
    port: int
    prefix: str
    addresses: frozenset[tuple[str, int]]

    def admits(self, method: str, url: str) -> bool:
        parts = urlsplit(url)
        return (
            (parts.scheme, parts.hostname, parts.port or _PORTS.get(parts.scheme))
            == (self.scheme, self.host, self.port)
            and parts.username is None and not (parts.query or parts.fragment)
            and (method, parts.path.removeprefix(self.prefix)) in _REQUESTS
            and parts.path.startswith(self.prefix)
        )
