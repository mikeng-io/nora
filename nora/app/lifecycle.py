"""The production dependency shutdown shared by the daemon and isolated subjects."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AsyncExitStack
from typing import Any, TypeVar

log = logging.getLogger(__name__)

CloseFn = Callable[[], Awaitable[None]]
_T = TypeVar("_T")


def _push_close_order(
    stack: AsyncExitStack,
    *,
    record_store: Any = None,
    managed_session: Any = None,
    blobs: Any = None,
    model_clients: Iterable[Any] = (),
    client: Any = None,
    computer_close: CloseFn | None = None,
    discord_control: Any = None,
    adapter_closes: Iterable[CloseFn] = (),
    bridge_redis: Any = None,
    bridge_stop: Callable[[], None] | None = None,
    health_runner: Any = None,
    api_runner: Any = None,
    usage: Any = None,
    audit_log: Any = None,
    background: Any = None,
    subagent_backend: Any = None,
) -> None:
    """Push every closable onto `stack` in the one close order (see `StartupOwner`)."""
    if record_store is not None:
        stack.push_async_callback(record_store.aclose)
    if usage is not None:  # once nothing is left that could still end a call
        stack.push_async_callback(usage.close)
    if audit_log is not None:
        stack.push_async_callback(audit_log.close)
    if managed_session is not None:
        stack.push_async_callback(managed_session.close)
    blob_close = getattr(blobs, "aclose", None)
    if blob_close is not None:
        stack.push_async_callback(blob_close)
    for model_client in reversed(tuple(model_clients)):
        stack.push_async_callback(model_client.close)
    if client is not None:
        stack.push_async_callback(client.close)
    if computer_close is not None:
        stack.push_async_callback(computer_close)
    if discord_control is not None:
        stack.push_async_callback(discord_control.close)
    for close in reversed(tuple(adapter_closes)):
        stack.push_async_callback(close)
    if bridge_redis is not None:
        stack.push_async_callback(bridge_redis.aclose)
    if bridge_stop is not None:
        stack.callback(bridge_stop)
    if api_runner is not None:
        stack.push_async_callback(api_runner.cleanup)
    if health_runner is not None:
        stack.push_async_callback(health_runner.cleanup)
    if background is not None:
        stack.push_async_callback(background.cancel_all)
    if subagent_backend is not None:
        stack.push_async_callback(subagent_backend.shutdown)


async def close_dependencies(
    deps: Any,
    *,
    health_runner: Any = None,
    api_runner: Any = None,
) -> None:
    """Close in dependency order, unwinding remaining owners after a failure."""
    async with AsyncExitStack() as closing:
        _push_close_order(
            closing,
            record_store=deps.record_store,
            managed_session=getattr(deps, "managed_session", None),
            blobs=getattr(deps, "blobs", None),
            model_clients=deps.model_clients,
            client=deps.client,
            computer_close=(
                deps.computer_lifecycle.close
                if deps.computer_lifecycle is not None
                else None
            ),
            discord_control=getattr(deps, "discord_control", None),
            adapter_closes=tuple(
                close
                for adapter in deps.registry.adapters.values()
                if (close := getattr(adapter, "close", None)) is not None
            ),
            bridge_redis=(
                deps.bridge_runtime.redis if deps.bridge_runtime is not None else None
            ),
            bridge_stop=(
                deps.bridge_runtime.stop if deps.bridge_runtime is not None else None
            ),
            health_runner=health_runner,
            api_runner=api_runner,
            usage=getattr(deps, "usage", None),
            audit_log=getattr(deps, "audit_log", None),
            background=deps.background,
            subagent_backend=deps.subagent_backend,
        )


class StartupOwner:
    """Register each acquisition before the next await so startup can unwind safely."""

    @classmethod
    async def run(
        cls, build: Callable[..., Awaitable[_T]], /, *args: Any, **kwargs: Any
    ) -> _T:
        """Unwind failure or cancellation and propagate the original error."""
        owner = cls()
        try:
            return await build(*args, owner=owner, **kwargs)
        except BaseException:
            try:
                await owner.aclose()
            except BaseException:
                log.exception("startup unwind failed alongside the build failure")
            raise

    def __init__(self) -> None:
        self._record_store: Any = None
        self._managed_session: Any = None
        self._blobs: Any = None
        self._model_clients: list[Any] | None = None
        self._client: Any = None
        self._computer_close: CloseFn | None = None
        self._discord_control: Any = None
        self._adapter_closes: list[CloseFn] = []
        self._bridge_redis: Any = None
        self._bridge_stop: Callable[[], None] | None = None
        self._background: Any = None
        self._subagent_backend: Any = None

    def own_record_store(self, record_store: Any) -> None:
        self._record_store = record_store

    def own_managed(self, session: Any) -> None:
        self._managed_session = session

    def own_blobs(self, blobs: Any) -> None:
        self._blobs = blobs

    def own_client(self, client: Any) -> None:
        self._client = client

    def own_model_clients(self, clients: list[Any]) -> None:
        # The list object, not a copy: the model lane and the media
        # describers append routed clients as later steps build them.
        self._model_clients = clients

    def own_computer(self, close: CloseFn) -> None:
        self._computer_close = close

    def own_discord_control(self, control: Any) -> None:
        self._discord_control = control

    def own_adapter(self, close: CloseFn) -> None:
        self._adapter_closes.append(close)

    def own_bridge(self, *, redis: Any, stop: Callable[[], None] | None = None) -> None:
        self._bridge_redis = redis
        self._bridge_stop = stop

    def own_background(self, background: Any) -> None:
        self._background = background

    def own_subagent(self, subagent_backend: Any) -> None:
        self._subagent_backend = subagent_backend

    async def aclose(self) -> None:
        """Unwind every registered resource in normal shutdown order."""
        async with AsyncExitStack() as closing:
            _push_close_order(
                closing,
                record_store=self._record_store,
                managed_session=self._managed_session,
                blobs=self._blobs,
                model_clients=self._model_clients or (),
                client=self._client,
                computer_close=self._computer_close,
                discord_control=self._discord_control,
                adapter_closes=self._adapter_closes,
                bridge_redis=self._bridge_redis,
                bridge_stop=self._bridge_stop,
                background=self._background,
                subagent_backend=self._subagent_backend,
            )
