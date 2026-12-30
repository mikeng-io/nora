"""A bridge's own part of Nora's API: who may ask it, what it tells of its health, and the
`platform` contract over its reads, records and files (docs/design/api/contracts.md)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from aiohttp import web

from nora.domain.api import (
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    PartState,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    ServiceRegistration,
)
from nora.domain.operation_records import Effect, Ended, OperationRecords
from nora.domain.platform_state import NOT_SET_UP
from nora.obs.metrics import Metrics, api_operation_recorder, api_read_recorder
from nora.obs.tracing import current_trace_id, instrument_aiohttp_app
from nora.platform.bridge.contract import (
    CAPTURE,
    HAND_OVER,
    KIND_NAMES,
    SESSION,
    SIGN_IN,
    BridgeFiles,
    BridgeReads,
    platform_collections,
    platform_files,
    platform_operations,
)
from nora.web.v1 import (
    CollectionRoute,
    HealthPart,
    OperationRoute,
    build_part,
    measured_health_route,
)
from nora.web.v1.services import Services

log = logging.getLogger("nora.platform.bridge")

RECOGNISER_ENV = "NORA_BRIDGE_RECOGNISER"
#: The bearer several services share, from before each caller had a credential of its own.
SHARED_ENV = ("NORA_BRIDGE_API_TOKEN", "NORA_BRIDGE_TOKEN")
PROJECTION_RECOGNISER_ENV = "NORA_BRIDGE_PROJECTION_RECOGNISER"
OPERATOR_RECOGNISER_ENV = "NORA_BRIDGE_OPERATOR_RECOGNISER"
#: The capture's word for a journal that cannot be written or read.
JOURNAL_BROKEN = "journal_broken"

#: How long a bridge that is asked to stop waits for its acts. Docker kills it after 10 s, and the
#: rest of its stop needs some of them.
STOP_SECONDS = 5.0

_WORD = re.compile(r"[a-z][a-z0-9_]*")
_NAMES = {"signal": "Signal", "discord": "Discord", "whatsapp": "WhatsApp",
          "instagram": "Instagram messaging", "telegram": "Telegram"}
#: Nora herself: all of the contract, and how the bridge is.
NORA = ServiceRegistration(
    name="nora", contracts=frozenset({ContractName.PLATFORM, ContractName.SYSTEM}),
    kinds=frozenset(f"platform.{kind}" for kind in KIND_NAMES))
#: Who publishes which rooms are allowed: Nora's own accounts and the rooms' names, no more.
PROJECTION = ServiceRegistration(
    name="bridge-projection", contracts=frozenset({ContractName.PLATFORM}),
    collections=frozenset({"platform.own-accounts", "platform.rooms"}))


def bridge_services(
    nora: str = "", projection: str = "", operator: str = "", *,
    herself: ServiceRegistration = NORA, more: Iterable[tuple[ServiceRegistration, str]] = (),
) -> Services:
    """Whoever has a recogniser here; raises on a malformed or shared one, never on none.
    `herself` is what Nora may ask of a bridge that serves more than `platform`, and `more` who
    else may ask it."""
    return Services(
        [(who, recogniser) for who, recogniser in (
            (herself, nora), (PROJECTION, projection), *more) if recogniser],
        operator=operator or None)


def services_from_env(
    env: Mapping[str, str], *, herself: ServiceRegistration = NORA,
    more: Mapping[str, ServiceRegistration] | None = None,
) -> Services:
    """`bridge_services` of a bridge in a container of its own; `more` is by the name of each one's
    recogniser. A recogniser it cannot read, or a shared bearer that opens the contract too, stops
    its start: that is a setting to be put right, and nothing was captured yet."""
    try:
        services = bridge_services(
            *(env.get(name, "").strip() for name in (
                RECOGNISER_ENV, PROJECTION_RECOGNISER_ENV, OPERATOR_RECOGNISER_ENV)),
            herself=herself,
            more=[(who, env.get(name, "").strip()) for name, who in (more or {}).items()])
    except ValueError as exc:
        raise SystemExit(f"a bridge's recogniser is not one: {exc}") from exc
    for name in SHARED_ENV:
        if services.identify(f"Bearer {env.get(name, '').strip()}") is not None:
            raise SystemExit(f"{name} is the credential of one caller too: each needs its own")
    return services


def require_account_key(env: Mapping[str, str]) -> str:
    """Validate and return the opaque `NORA_BRIDGE_ACCOUNT_KEY` from the bridge environment."""
    account_key = env.get("NORA_BRIDGE_ACCOUNT_KEY", "")
    if (
        not account_key
        or account_key == "default"
        or not account_key.replace("-", "").replace("_", "").isalnum()
    ):
        raise SystemExit(
            "NORA_BRIDGE_ACCOUNT_KEY must be a set, opaque [a-z0-9_-] value")
    return account_key


def health_parts(
    *, session: str | None, sign_in: str | None = None, capture: str | None = None,
    hand_over: Mapping[str, Any] | None = None,
) -> tuple[HealthPart, ...]:
    """The four parts of a bridge's health, each well (None) or with the one word that says why
    not. Nora takes an ill capture for what a person must mend, so while the session is away only
    a broken journal is told, which its return does not mend."""
    def _part(name: str, reason: str | None, **more: Any) -> HealthPart:
        state = PartState.OK if reason is None else (
            PartState.DEGRADED if name == HAND_OVER else PartState.UNAVAILABLE)
        return HealthPart(id=name, state=state, reason=reason, **more)

    said = hand_over or {}
    refused = said.get("intake_refused")
    if refused is not None and not _WORD.fullmatch(refused):
        refused = "refused"
    return (
        _part(SESSION, session), _part(SIGN_IN, sign_in),
        _part(CAPTURE, None if session and capture != JOURNAL_BROKEN else capture),
        _part(HAND_OVER, refused, set_aside=said.get("set_aside"),
              set_aside_oldest_seconds=said.get("set_aside_oldest_seconds")))


@dataclass(frozen=True)
class Beside:
    """What a bridge serves of another contract than `platform`, as Discord's does of `voice`."""

    routes: Sequence[CollectionRoute[Any]] = ()
    operations: Sequence[OperationRoute] = ()


def about(platform: str) -> str:
    """What a bridge's document says it is."""
    return (f"The bridge that holds Nora's account on {_NAMES[platform]}, to Nora herself and to "
            "whoever publishes which rooms are allowed.")


def bridge_part(
    platform: str, *, services: Services, reads: BridgeReads, records: OperationRecords,
    effect: Effect, offers: frozenset[str], files: BridgeFiles,
    health: Callable[[], Awaitable[Sequence[HealthPart]]], metrics: Metrics | None,
    beside: Beside | None = None,
) -> web.Application:
    """What one bridge serves. A bridge that knows no caller is live, not ready, and answers
    nobody."""
    source, more = f"{platform}-bridge", beside or Beside()

    async def _measure() -> tuple[datetime, Sequence[HealthPart]]:
        parts = await health()
        return datetime.now(UTC), parts

    async def _live(_request: web.Request) -> web.Response:
        return web.json_response({"live": True})

    async def _ready(_request: web.Request) -> web.Response:
        if any(name == NORA.name for name in services.names):
            return web.json_response({"ready": True})
        return web.json_response(
            {"ready": False, "reason": f"{RECOGNISER_ENV} is not set, so Nora cannot be told "
                                       "from anybody else"}, status=503)

    async def _metrics(_request: web.Request) -> web.Response:
        if metrics is None:
            return web.Response(status=503, text="metrics unavailable")
        return web.Response(text=metrics.render(),
                            headers={"Content-Type": "text/plain; version=0.0.4"})

    app = build_part(
        services=services, about=about(platform),
        health=measured_health_route(_measure, source=source),
        routes=(*platform_collections(reads, source=source), *more.routes),
        operations=(platform_operations(records, effect, offers=offers), *more.operations),
        blobs=(platform_files(files),),
        record=api_read_recorder(metrics) if metrics is not None else lambda *_: None,
        record_operation=None if metrics is None else api_operation_recorder(metrics),
        trace_id=current_trace_id,
        root={"/live": _live, "/ready": _ready, "/metrics": _metrics})
    instrument_aiohttp_app(app, known=lambda request: services.identify(
        request.headers.get("Authorization")) is not None)
    return app


class _NotSetUp:
    """A platform that nothing was given for: every read, record, file and act is unavailable,
    never «nobody», «nothing» or a thing it cannot do."""

    def __init__(self, source: str) -> None:
        self._source = source

    async def own_accounts(self) -> None:
        return None

    async def rooms(self, _query: Any) -> None:
        return None

    async def members(self, _query: Any) -> None:
        return None

    async def activity(self, _query: Any) -> None:
        return None

    async def file(self, _caller: Any, _key: str) -> Read[Any]:
        return await self.get(None)

    async def take(self, _caller: Any, _key: Any, _sha256: str, _pieces: Any) -> Read[Any]:
        return await self.get(None)

    async def get(self, _request: ReadRequest | None) -> Read[Any]:
        return Read(
            outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=datetime.now(UTC),
            source=self._source, scope=Scope(kind=ScopeKind.INSTALLATION),
            failed_sources=(self._source,), complete=False)

    async def submit(self, _request: OperationRequest, *, effect: Effect) -> OperationAnswer[Any]:
        return OperationAnswer(
            outcome=OperationOutcome.UNAVAILABLE, payload=None, observed_at=datetime.now(UTC),
            source=self._source, scope=Scope(kind=ScopeKind.INSTALLATION),
            failed_sources=(self._source,), complete=False)


async def _no_effect(_request: OperationRequest) -> Ended:
    return Ended(OperationOutcome.UNAVAILABLE)


def not_set_up_part(platform: str, *, services: Services) -> web.Application:
    """What a bridge serves while it waits for its credential or account: its health says so, and
    every act is unavailable, so whoever asks asks again."""
    nothing = _NotSetUp(f"{platform}-bridge")

    async def _health() -> Sequence[HealthPart]:
        return health_parts(session=NOT_SET_UP, sign_in=NOT_SET_UP)

    return bridge_part(
        platform, services=services, reads=nothing, records=nothing, effect=_no_effect,
        offers=KIND_NAMES, files=BridgeFiles(nothing.file, nothing.take),
        health=_health, metrics=Metrics())


async def serve_not_set_up(platform: str, *, services: Services, port: int) -> None:
    """Serve `not_set_up_part` until cancelled. No client of the platform, journal, queue or
    database is started."""
    runner = web.AppRunner(not_set_up_part(platform, services=services), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()  # noqa: S104 — private nora network
        log.info("%s-bridge is not set up and waits, serving :%d", platform, port)
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


class ActsUnderWay(Protocol):
    async def settled(self) -> None: ...


async def end_serving(runner: web.AppRunner, acts: ActsUnderWay) -> None:
    """Take no call in any more and wait for the acts under way. One that takes longer than
    `STOP_SECONDS` is cut off with its record begun, so it is in doubt and never repeated."""
    try:
        async with asyncio.timeout(STOP_SECONDS):
            await runner.cleanup()
            await acts.settled()
    except TimeoutError:
        log.warning("stopping in the middle of an act; what became of it is in doubt")
