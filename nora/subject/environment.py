"""Case-owned wire services; production clients keep their normal protocols."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import platform
import shutil
import socket
import ssl
import subprocess
import uuid
from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from types import TracebackType
from typing import Any, Never
from unittest.mock import patch
from urllib.parse import urlsplit, urlunsplit

import aiohttp
import httpx
import httpx2
from aiohttp import web
from pydantic import BaseModel
from sqlalchemy.engine import make_url
from yarl import URL

from nora.domain.computer_vms import ScopedEndpoint
from nora.subject.computer_dependency import EvalComputer
from nora.subject.decoder_admission import admits, refuse_os_process_entries
from nora.subject.embedder_dependency import EMBEDDER_PATH, EmbedderDependency, ResolvedEmbedder
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.model_gateway import (
    _ADMITTED_DISPATCH,
    ModelGateway,
    ResolvedGateway,
)
from nora.subject.url_world import (
    SYNTHETIC_ADDRESS,
    WORLD_UNAVAILABLE,
    ReplayResponse,
    UrlWorld,
    aiohttp_response,
    endpoint_field,
    http_component,
    http_origin,
    http_url,
    is_ip_literal,
)

#: The declared model upstream reachable for an in-flight admitted dispatch
#: on this task — the only non-owned destination the process guard opens,
#: and only for the duration of one admitted request.
_admitted_egress: ContextVar[ResolvedGateway | ResolvedEmbedder | None] = ContextVar(
    "admitted_egress", default=None)

#: Teardown's budget for the shielded close: a close that outlives it must
#: not hold the process-global guard the next case would inherit.
_CLOSE_BUDGET = 60


@contextlib.contextmanager
def _environment_patch(values: Mapping[str, str]):
    """Patch only the named process-environment keys, not the whole mapping."""
    missing = {key for key in values if key not in os.environ}
    previous = {key: os.environ[key] for key in values if key in os.environ}
    os.environ.update(values)
    try:
        yield
    finally:
        for key in values:
            if key in missing:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous[key]


class BoundaryEvidenceError(EvidenceError):
    """A case-boundary refusal carrying its typed cause or causes."""

    def __init__(self, causes: Iterable[str], diagnostics: Iterable[str] = ()) -> None:
        self.boundary_causes = tuple(sorted(set(causes)))
        if not self.boundary_causes:
            raise ValueError("a boundary evidence error requires a cause")
        message = "; ".join(self.boundary_causes)
        detail = "; ".join(dict.fromkeys(diagnostics))
        super().__init__(f"{message} ({detail})" if detail else message)


@dataclass(frozen=True, slots=True)
class UnavailableHit:
    service: str
    method: str
    path: str
    reason: str


def _destination_category(value: Any) -> str:
    if isinstance(value, str):
        return "unix-path" if value.startswith("/") else "hostname"
    if isinstance(value, tuple):
        return "tcp-endpoint"
    return "network-endpoint"


class IsolatedServices:
    """Own HTTP listeners and optional Redis for one evaluation case.

    Applications implement external services, never Nora's control loop.
    Missing routes retain their protocol errors. Unbound network destinations
    are refused, including clients which use a hard-coded remote endpoint.
    Declared model and embedder dependencies are admitted request by request.
    The context encloses composition, execution and dependency teardown.
    """

    def __init__(self, *, database_url: str,
                 applications: Mapping[str, web.Application],
                 revocation_authority_url: str | None = None,
                 redis: bool = False,
                 model_gateway: ModelGateway | None = None,
                 embedder: EmbedderDependency | None = None,
                 url_world: UrlWorld | None = None, computer: EvalComputer | None = None,
                 promote_denials: bool = False, media_custody_url: str | None = None) -> None:
        self.database_url = database_url
        self._revocation_authority_url = revocation_authority_url
        self._media_custody_url = media_custody_url
        self._applications = dict(applications)
        self._redis = redis
        self._gateway = model_gateway
        self._embedder = embedder
        self._url_world, self._computer = url_world, computer
        self._embedder_egress: ResolvedEmbedder | None = None
        self._embedder_verified = False
        self._promote_denials = promote_denials
        self._egress: ResolvedGateway | None = None
        self.urls: dict[str, str] = {}
        self.redis_url = ""
        self.denied: list[dict[str, str]] = []
        self.unavailable_hits: list[UnavailableHit] = []
        self._runners: list[web.AppRunner] = []
        self._process: asyncio.subprocess.Process | None = None
        self._directory: TemporaryDirectory[str] | None = None
        self._patches = contextlib.ExitStack()
        self._active = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._addresses: set[tuple[str, int]] = set()
        self._database_addresses: dict[tuple[str, int], set[str]] = {}
        self._unix: set[str] = set()
        self._subjects: list[Any] = []
        self._before_tasks: set[asyncio.Task[Any]] = set()
        self._case = ""
        #: The services plan that opened this environment, when the plan
        #: carries request-aware state a driver needs back (e.g. the journey
        #: world's counters). `None` for positional recordings.
        self.world: Any | None = None

    @property
    def active(self) -> bool:
        return self._active

    @property
    def computer_endpoint(self) -> ScopedEndpoint | None:
        return self._computer.endpoint if self._computer is not None and self.active else None

    @property
    def guarded(self) -> bool:
        return self.active and getattr(socket.socket.connect,
                                       "_nora_eval_environment", None) is self

    def check(self) -> None:
        if not self.guarded:
            raise BoundaryEvidenceError(
                ("external_dependency_not_isolated",), ("guard_uninstalled",))
        if error := self._boundary_error():
            raise error

    def _boundary_error(self) -> BoundaryEvidenceError | None:
        if self.denied:
            return BoundaryEvidenceError(
                (row["cause"] for row in self.denied), self._denial_diagnostics(),
            )
        return None

    def _denial_diagnostics(self) -> tuple[str, ...]:
        diagnostics = []
        for row in self.denied:
            if "host" not in row:
                diagnostics.append(f"{row['operation']}:{row.get('detail') or 'undetailed'}")
                continue
            diagnostic = "{operation}:{component}@{host}".format(**row)
            if path := row.get("path"):
                diagnostic += path
            diagnostics.append(diagnostic)
        return tuple(diagnostics)

    def _record_mismatch(self, diagnostic: dict[str, str]) -> None:
        self.denied.append(diagnostic)
        if evidence := current():
            evidence.record("external_service_mismatch", **diagnostic)

    def unrecorded_response(self, service: str, request: web.Request, *,
                            position: str = "unmatched", expected_method: str = "unmatched"
                            ) -> None:
        self._record_mismatch({
            "operation": "unrecorded_response", "cause": "external_response_not_recorded",
            "component": service, "host": request.url.host or "unknown",
            "method": request.method, "path": request.url.path,
            "position": position, "expected_method": expected_method,
        })

    def unavailable_response(self, *, service: str, method: str, path: str,
                             reason: str) -> None:
        """Record an unknown historical response at the world boundary."""
        self.unavailable_hits.append(UnavailableHit(service, method, path, reason))
        if evidence := current():
            evidence.record(WORLD_UNAVAILABLE, service=service, method=method,
                            path=path, reason=reason)

    def register_subject(self, subject: Any) -> None:
        self._subjects.append(subject)

    async def close_subject(self, subject: Any) -> None:
        if not any(owned is subject for owned in self._subjects):
            return
        self._subjects = [owned for owned in self._subjects if owned is not subject]
        from nora.app.lifecycle import close_dependencies

        await close_dependencies(subject.deps)

    def owns(self, url: str) -> bool:
        origin = http_origin(url)
        return self.active and bool(url) and (
            url == self.redis_url or any(
                origin == http_origin(owned)
                for owned in self.urls.values()))

    def bind_config(self, cfg: Any) -> Any:
        """Change resource addresses, retaining behavior and API base paths."""
        from nora.subject.obtain import _DOCKER_HOST, _model_config_from_host, _with

        self.check()
        if self._egress is not None:
            # The gateway was resolved before the guard installed.
            cfg = _model_config_from_host(
                cfg, docker_host_resolves=self._egress.host == _DOCKER_HOST)
        if self._embedder is not None:
            self._embedder.verify(cfg.memory.index)
            if self._embedder.upstream is not None and EMBEDDER_PATH in self.urls:
                raise ValueError("live embedder cannot bind to a recorded service")
            self._embedder_verified = True
        for path, url in self.urls.items():
            node = cfg
            parts = path.split(".")
            try:
                for part in parts[:-1]:
                    if isinstance(node, dict):
                        node = node[part]
                    elif isinstance(node, BaseModel) and part in type(node).model_fields:
                        node = getattr(node, part)
                    else:
                        raise ValueError
                field = parts[-1]
                if (not isinstance(node, BaseModel) or field not in type(node).model_fields
                        or not endpoint_field(field)):
                    raise ValueError
                node = getattr(node, field)
                original = urlsplit(node)
                if original.scheme not in ("http", "https") or not original.hostname:
                    raise ValueError
            except (KeyError, AttributeError, TypeError, ValueError):
                raise ValueError(
                    f"{path}: an isolated binding must name an HTTP endpoint"
                ) from None
            replacement = urlsplit(url)
            cfg = _with(cfg, path, urlunsplit((replacement.scheme, replacement.netloc,
                                              original.path, original.query, "")))
        providers = set(cfg.providers)
        if self._gateway is not None:
            providers = {cfg.llm.provider, *(route.provider for route in cfg.model_routes.values())}
            providers.update(
                describer.provider for modality in ("image", "audio", "video")
                if (describer := cfg.media.describer_for(modality)) is not None
                and describer.enabled
            )
            providers.intersection_update(cfg.providers)
        model_urls = [cfg.llm.base_url, *(cfg.providers[name].base_url for name in providers)]
        if any(url and not self.owns(url) and not self._declared_endpoint(url)
               for url in model_urls):
            raise ValueError("model dispatch requires a case-owned service boundary")
        variable = f"NORA_SUBJECT_DATABASE_URL_{uuid.uuid4().hex}"
        cfg = _with(cfg, "store.database_url_env", variable)
        cfg._credentials = {**cfg.credentials, variable: self.database_url}
        if self.redis_url:
            self._patches.enter_context(_environment_patch({
                cfg.bridges.redis_url_env: self.redis_url,
                cfg.computer.scoped.redis_url_env: self.redis_url,
                # Bridge mode refuses to start without the shared bearer
                # (docs/design/platform/README.md «Startup»);
                # the case-owned bridges are local, so a generated one serves.
                cfg.bridges.token_env: cfg.credentials.get(cfg.bridges.token_env)
                or uuid.uuid4().hex,
            }))
        return cfg

    def _declared_endpoint(self, url: str) -> bool:
        """Whether `url` IS the declared model gateway's upstream origin."""
        egress = self._egress
        if egress is None:
            return False
        parts = urlsplit(url)
        return (parts.scheme, (parts.hostname or "").lower(),
                parts.port or (443 if parts.scheme == "https" else 80)) == (
            egress.scheme, egress.host, egress.port)

    def _deny_dispatch(self, cause: str, method: str, host: str | None, client: str) -> Never:
        self._record_mismatch({"operation": "http", "cause": cause, "method": method,
                               "host": host or "unknown",
                               "component": http_component(client)})
        raise PermissionError(errno.EACCES, "evaluation dependency is not isolated")

    async def _model_refusal_async(self, client: Any, request: Any) -> str | None:
        if self._egress is None:
            return "external_dependency_not_isolated"
        try:
            raw = request.content
        except (httpx.StreamError, httpx2.StreamError):
            try:
                raw = await request.aread()
            except (httpx.StreamError, httpx2.StreamError):
                raw = None
        return self._egress.refusal(client, request, raw)

    def _model_refusal(self, client: Any, request: Any) -> str | None:
        if self._egress is None:
            return "external_dependency_not_isolated"
        try:
            raw = request.content
        except (httpx.StreamError, httpx2.StreamError):
            try:
                raw = request.read()
            except (httpx.StreamError, httpx2.StreamError):
                raw = None
        return self._egress.refusal(client, request, raw)

    async def __aenter__(self) -> IsolatedServices:
        if self._active or self._runners:
            raise RuntimeError("an evaluation environment cannot be re-entered")
        holder = getattr(socket.socket.connect, "_nora_eval_environment", None)
        if holder is not None:
            if not holder._released():
                raise RuntimeError("evaluation cases must not share a network context"
                                   + (f"; held by {holder._case}" if holder._case else ""))
            # A dead owner's stack is retired BEFORE this case patches, so a
            # late-finalized predecessor exit cannot restore the originals
            # underneath a live guard, and this case captures the real
            # surfaces rather than the zombie's wrappers.
            holder._unwind_guard()
        try:
            self._case = os.environ.get("PYTEST_CURRENT_TEST", "")
            # OpenAI's SDK lazily reads platform.platform() for its user-agent.
            # macOS may run uname/file for that read; resolve host metadata
            # before the effect boundary, without exempting later subprocesses.
            platform.platform()
            bound: dict[int, str] = {}
            for key, application in self._applications.items():
                if id(application) in bound:
                    self.urls[key] = bound[id(application)]
                    continue
                application.middlewares.append(self._coverage(key))
                runner = web.AppRunner(application, access_log=None)
                self._runners.append(runner)
                await runner.setup()
                listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    listener.bind(("127.0.0.1", 0))
                    listener.setblocking(False)
                    port = listener.getsockname()[1]
                    await web.SockSite(runner, listener).start()
                except BaseException:
                    listener.close()
                    raise
                self.urls[key] = f"http://127.0.0.1:{port}"
                bound[id(application)] = self.urls[key]
                self._addresses.add(("127.0.0.1", port))
            if self._redis:
                await self._start_redis()
            # Read-only media custody is admitted like the revocation authority.
            for url in (self.database_url, self._revocation_authority_url, self._media_custody_url):
                if url is not None:
                    self._admit_endpoint(url)
            if self._gateway is not None:
                # Real resolution, before the guard installs: the declared
                # upstream's addresses are pinned for the case's lifetime.
                self._egress = self._gateway.resolve()
            if self._embedder is not None:
                self._embedder_egress = self._embedder.resolve()
            if self._computer is not None:
                self._addresses.add(await self._computer.verify())
            self._loop = asyncio.get_running_loop()
            self._guard_network()
            self._before_tasks = asyncio.all_tasks()
            self._active = True
            return self
        except BaseException:
            await self.__aexit__(None, None, None)
            raise

    def _admit_endpoint(self, url: str) -> None:
        database = make_url(url)
        host, port = database.host, database.port or 5432
        if not host:
            return
        if host.startswith("/"):
            self._unix.add(str(Path(host) / f".s.PGSQL.{port}"))
            return
        endpoint = (host, port)
        if endpoint not in self._database_addresses:
            addresses = {str(item[4][0]) for item in socket.getaddrinfo(
                host, port, type=socket.SOCK_STREAM)}
            self._database_addresses[endpoint] = addresses
            self._addresses.update((address, port) for address in addresses)

    def _coverage(self, service: str) -> Any:
        @web.middleware
        async def coverage(request: web.Request, handler: Any) -> web.StreamResponse:
            if request.match_info.http_exception is not None:
                self.unrecorded_response(service, request)
            return await handler(request)

        return coverage

    async def _start_redis(self) -> None:
        executable = shutil.which("redis-server")
        if executable is None:
            raise RuntimeError("isolated bridge execution requires redis-server")
        self._directory = TemporaryDirectory(prefix="nora-eval-redis-", dir="/tmp")
        path = str(Path(self._directory.name) / "redis.sock")
        self._unix.add(path)
        self.redis_url = f"unix://{path}"
        self._process = await asyncio.create_subprocess_exec(
            executable, "--port", "0", "--unixsocket", path,
            "--unixsocketperm", "700", "--save", "", "--appendonly", "no",
            "--dir", self._directory.name,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        if self._process.stdout is None:
            raise RuntimeError("isolated Redis has no readiness stream")
        async with asyncio.timeout(5):
            while True:
                line = await self._process.stdout.readline()
                if not line:
                    raise RuntimeError("isolated Redis failed before readiness")
                if b"ready to accept connections" in line.lower():
                    break

    def _released(self) -> bool:
        """True when the guard no longer protects: unwound, or its owner loop
        is gone — a teardown abandoned mid-suspension on a dead loop cannot
        protect anything, and its flag must not poison the process."""
        return (not self._active
                or (self._loop is not None and self._loop.is_closed()))

    def _allowed(self, address: Any) -> bool:
        if isinstance(address, tuple) and len(address) >= 2:
            if (str(address[0]), int(address[1])) in self._addresses:
                return True
            egress = _admitted_egress.get()
            return (egress is not None
                    and (str(address[0]), int(address[1])) in egress.addresses)
        return isinstance(address, str) and address in self._unix

    def _refuse(self, operation: str,
                cause: str = "external_dependency_not_isolated", detail: str = "") -> Never:
        self.denied.append({"operation": operation, "cause": cause, "detail": detail})
        held = f" (guard held by {self._case})" if self._case else ""
        raise PermissionError(
            errno.EACCES, f"evaluation dependency is not isolated{held}")

    def _guard_network(self) -> None:
        # ponytail: one case per process, as SDK max_workers=1 requires;
        # parallel case execution needs separate worker processes.
        holder = getattr(socket.socket.connect, "_nora_eval_environment", None)
        if holder is not None and not holder._released():
            raise RuntimeError("evaluation cases must not share a network context"
                               + (f"; held by {holder._case}" if holder._case else ""))
        self._guard_lookup()
        # Loopback services are direct even on developer hosts with a proxy.
        self._patches.enter_context(_environment_patch({
            "NO_PROXY": "127.0.0.1,localhost,::1",
            "no_proxy": "127.0.0.1,localhost,::1",
        }))
        self._guard_requests()
        if self._url_world is not None or self._computer is not None:
            self._guard_aiohttp()
        if self._embedder_egress is not None:
            self._guard_embedder(self._embedder_egress)
        self._guard_process()
        self._guard_sockets()

    def _guard_lookup(self) -> None:
        original_lookup = socket.getaddrinfo

        def lookup(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
            if self._released():
                return original_lookup(host, port, *args, **kwargs)
            database_addresses = self._database_addresses.get((host, port))
            if database_addresses is not None:
                result = []
                for address in sorted(database_addresses):
                    try:
                        result.extend(original_lookup(address, port, *args, **kwargs))
                    except socket.gaierror:
                        continue
                if not result:
                    raise socket.gaierror(socket.EAI_NONAME, "no owned address for database")
                return result
            egress = _admitted_egress.get()
            if egress is not None and (host, port) == (egress.host, egress.port):
                # The declared upstream resolves only inside an admitted
                # dispatch, and only ever to the addresses pinned at open.
                result = []
                for address, pinned in sorted(egress.addresses):
                    try:
                        result.extend(original_lookup(address, pinned, *args, **kwargs))
                    except socket.gaierror:
                        continue
                if not result:
                    raise socket.gaierror(socket.EAI_NONAME,
                                          "no pinned address for declared dependency")
                return result
            addresses = {h for h, _ in self._addresses}
            if host not in addresses and host not in (None, "localhost"):
                if (self._url_world is not None and isinstance(host, (str, bytes))
                        and not is_ip_literal(host)
                        and all(dependency is None or host != dependency.host
                                for dependency in (self._egress, self._embedder_egress))):
                    return original_lookup(SYNTHETIC_ADDRESS, port, *args, **kwargs)
                self._refuse("resolve", detail=_destination_category(host))
            result = original_lookup(host, port, *args, **kwargs)
            if any(not self._allowed(item[4]) for item in result):
                self._refuse("resolve", detail=_destination_category(host))
            return result

        self._patches.enter_context(patch.object(socket, "getaddrinfo", lookup))

    def _guard_process(self) -> None:
        original_popen_init = subprocess.Popen.__init__

        def subprocess_refused(*args: Any, **kwargs: Any) -> Any:
            if self._released() or admits(args, kwargs):
                return original_popen_init(*args, **kwargs)
            self._refuse("subprocess")

        # SSH/browser/codec helpers otherwise escape the Python socket boundary.
        self._patches.enter_context(patch.object(subprocess.Popen, "__init__", subprocess_refused))
        refuse_os_process_entries(self._patches, self._released, self._refuse)

    def _guard_sockets(self) -> None:
        for name in ("connect", "connect_ex"):
            original = getattr(socket.socket, name)

            def connect(sock: socket.socket, address: Any, *args: Any,
                        _original: Any = original, **kwargs: Any) -> Any:
                if self._released():
                    return _original(sock, address, *args, **kwargs)
                if not self._allowed(address):
                    self._refuse("connect", detail=_destination_category(address))
                return _original(sock, address, *args, **kwargs)

            connect._nora_eval_guard = True  # type: ignore[attr-defined]
            connect._nora_eval_environment = self  # type: ignore[attr-defined]
            connect._nora_eval_case = self._case  # type: ignore[attr-defined]
            self._patches.enter_context(patch.object(socket.socket, name, connect))

        def check_connected(sock: socket.socket) -> None:
            peer, local = sock.getpeername(), sock.getsockname()
            # Anonymous socketpairs are asyncio's wake-up pipe, not egress.
            if sock.family == socket.AF_UNIX and peer == local == "":
                return
            # A socket bound to the declared upstream's address is the in-process
            # listener itself answering; its clients still had to connect under
            # an admitted dispatch, so replies flow without a standing exemption.
            serving = isinstance(local, tuple) and len(local) >= 2 and any(
                egress is not None and (str(local[0]), int(local[1])) in egress.addresses
                for egress in (self._egress, self._embedder_egress)
            )
            if not self._allowed(peer) and not self._allowed(local) and not serving:
                self._refuse("send", detail=(
                    _destination_category(peer) + "+" + _destination_category(local)))

        for cls, names in ((socket.socket, ("send", "sendall")),
                           (ssl.SSLSocket, ("write",))):
            for name in names:
                original = getattr(cls, name)

                def send(sock: socket.socket, *args: Any,
                         _original: Any = original, **kwargs: Any) -> Any:
                    if not self._released():
                        check_connected(sock)
                    return _original(sock, *args, **kwargs)

                self._patches.enter_context(patch.object(cls, name, send))

        original_sendto = socket.socket.sendto

        def sendto(sock: socket.socket, data: Any, *args: Any) -> Any:
            if self._released():
                return original_sendto(sock, data, *args)
            if not args or not self._allowed(args[-1]):
                self._refuse("sendto", detail=_destination_category(args[-1] if args else None))
            return original_sendto(sock, data, *args)

        self._patches.enter_context(patch.object(socket.socket, "sendto", sendto))

    def _guard_embedder(self, embedder: ResolvedEmbedder) -> None:
        original = aiohttp.ClientSession._request

        async def request(client: Any, method: str, url: Any, **kwargs: Any) -> Any:
            if (self._released() or not self._embedder_verified
                    or not embedder.admits(method, str(url))):
                return await original(client, method, url, **kwargs)
            token = _admitted_egress.set(embedder)
            try:
                return await original(client, method, url, **(kwargs | {"allow_redirects": False}))
            finally:
                _admitted_egress.reset(token)

        self._patches.enter_context(patch.object(aiohttp.ClientSession, "_request", request))

    def _url_response(self, method: str, url: URL, client: str) -> ReplayResponse:
        if self._url_world is None or self._declared_endpoint(str(url)):
            self._deny_dispatch("external_dependency_not_isolated", method, url.host, client)
        return self._url_world.fetch(method, url, component=http_component(client))

    def _guard_aiohttp(self) -> None:
        original = aiohttp.ClientSession._request

        async def request(client: Any, method: str, url: Any, **kwargs: Any) -> Any:
            if self._released():
                return await original(client, method, url, **kwargs)
            explicit_url = client._build_url(url)
            computer = self._computer
            if computer is not None and computer.owns(explicit_url):
                kwargs["allow_redirects"] = False

            async def route(prepared: Any, send: Any) -> Any:
                nonlocal explicit_url
                target = prepared.url
                if explicit_url.user is not None:
                    target = target.with_user(explicit_url.user).with_password(
                        explicit_url.password)
                owns_computer = computer is not None and computer.owns(target)
                if computer is not None:
                    if owns_computer and not computer.admits(prepared):
                        self._refuse("computer_scope")
                    if not owns_computer and computer.sends_credentials_to(prepared):
                        self._refuse("computer_origin")
                admitted = _admitted_egress.get()
                if owns_computer or self._url_world is None or self.owns(str(target)) or (
                    isinstance(admitted, ResolvedEmbedder)
                    and admitted.admits(prepared.method, str(target))
                ):
                    response = await send(prepared)
                elif (target.scheme in {"ws", "wss"}
                      or prepared.headers.get("Upgrade", "").lower() == "websocket"):
                    self._refuse("websocket", detail=_destination_category(target.host))
                else:
                    replay = self._url_response(prepared.method, http_url(str(target)), "aiohttp")
                    response = aiohttp_response(prepared, replay, client)
                if response.status in {301, 302, 303, 307, 308}:
                    explicit_url = URL(response.headers.get("Location")
                                       or response.headers.get("URI") or "")
                return response

            middlewares = kwargs.get("middlewares")
            if middlewares is None:
                middlewares = client._middlewares
            return await original(client, method, url, **(kwargs | {
                "middlewares": (*middlewares, route),
            }))

        self._patches.enter_context(patch.object(aiohttp.ClientSession, "_request", request))

    def _guard_requests(self) -> None:
        # HTTPX2 may use a native transport; guard each dispatch, including
        # redirects, before either Python or native transport can send bytes.
        for module in (httpx, httpx2):
            original_async = module.AsyncClient._send_single_request
            original_sync = module.Client._send_single_request

            async def request_async(client: Any, request: Any,
                                    _original: Any = original_async, _module: Any = module) -> Any:
                if self._released():
                    return await _original(client, request)
                if self.owns(str(request.url)):
                    return await _original(client, request)
                if (self._url_world is not None and not self._declared_endpoint(str(request.url))
                        and not request.extensions.get(_ADMITTED_DISPATCH)):
                    response = self._url_response(
                        request.method, http_url(str(request.url)), _module.__name__)
                    return _module.Response(response.status, headers=response.headers,
                                            content=response.body_bytes, request=request)
                cause = await self._model_refusal_async(client, request)
                if cause is None:
                    request.extensions[_ADMITTED_DISPATCH] = True
                    token = _admitted_egress.set(self._egress)
                    try:
                        return await _original(client, request)
                    finally:
                        _admitted_egress.reset(token)
                self._deny_dispatch(cause, request.method, request.url.host, _module.__name__)

            def request_sync(client: Any, request: Any,
                             _original: Any = original_sync, _module: Any = module) -> Any:
                if self._released():
                    return _original(client, request)
                if self.owns(str(request.url)):
                    return _original(client, request)
                if (self._url_world is not None and not self._declared_endpoint(str(request.url))
                        and not request.extensions.get(_ADMITTED_DISPATCH)):
                    response = self._url_response(
                        request.method, http_url(str(request.url)), _module.__name__)
                    return _module.Response(response.status, headers=response.headers,
                                            content=response.body_bytes, request=request)
                cause = self._model_refusal(client, request)
                if cause is None:
                    request.extensions[_ADMITTED_DISPATCH] = True
                    token = _admitted_egress.set(self._egress)
                    try:
                        return _original(client, request)
                    finally:
                        _admitted_egress.reset(token)
                self._deny_dispatch(cause, request.method, request.url.host, _module.__name__)

            self._patches.enter_context(patch.object(
                module.AsyncClient, "_send_single_request", request_async))
            self._patches.enter_context(patch.object(
                module.Client, "_send_single_request", request_sync))

    async def __aexit__(self, exc_type: type[BaseException] | None,
                        exc: BaseException | None,
                        tb: TracebackType | None) -> None:
        try:
            cleanup = asyncio.create_task(self._close(asyncio.current_task()))
            try:
                async with asyncio.timeout(_CLOSE_BUDGET):
                    await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                async with asyncio.timeout(_CLOSE_BUDGET):
                    await asyncio.shield(cleanup)
                raise
        finally:
            # The guard is process-global: a teardown that cannot run the
            # shielded close — no running loop, or the loop torn down
            # first — must still unwind it, or the next case inherits the
            # refusals.
            self._unwind_guard()
        if self._promote_denials and (error := self._boundary_error()):
            if exc is not None:
                raise error from exc
            raise error

    def _unwind_guard(self) -> None:
        self._active = False
        self._patches.close()
        if self._directory is not None:
            self._directory.cleanup()

    async def _close(self, owner: asyncio.Task[Any] | None) -> None:
        errors: list[BaseException] = []
        try:
            for subject in tuple(self._subjects):
                try:
                    await self.close_subject(subject)
                except BaseException as error:  # noqa: BLE001 -- finish cleanup, then re-raise all causes
                    errors.append(error)
            if self._before_tasks:
                # The exit caller may be a different task from the entry caller.
                pending = asyncio.all_tasks() - self._before_tasks - {asyncio.current_task(), owner}
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            for runner in reversed(self._runners):
                try:
                    await runner.cleanup()
                except BaseException as error:  # noqa: BLE001 -- finish cleanup, then re-raise all causes
                    errors.append(error)
        finally:
            try:
                if self._process is not None and self._process.returncode is None:
                    self._process.terminate()
                    await self._process.wait()
            finally:
                self._unwind_guard()
        if errors:
            raise BaseExceptionGroup("evaluation dependency cleanup failed", errors)
