"""Notifications' wiring: what the public door reads and stores, and the sender that Nora runs.
The door is given the public key alone; the private half is loaded only where notices are sent."""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import unquote

from nora.app.startup import StartupError
from nora.config import Config
from nora.conversation import (
    DeviceNotices,
    DeviceNotifications,
    DeviceSweep,
    DirectChangeAudience,
    LookedAt,
    SqlNotifiedDevices,
    SqlOpenPortals,
    WebPush,
)
from nora.domain.managed_ports import BindingStore
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.people import KratosSessionAuthority, SessionAuthority, live_session_ids

log = logging.getLogger("nora.app.composition_notifications")


def _live(
    bindings: BindingStore, sessions: SessionAuthority,
) -> Callable[[str], Awaitable[frozenset[str] | None]]:
    return functools.partial(live_session_ids, bindings=bindings, sessions=sessions)


def device_notifications(
    cfg: Config, engine: Any, *, bindings: BindingStore, sessions: SessionAuthority,
) -> DeviceNotifications:
    """What the door serves of a person's own devices."""
    settings = cfg.api.notifications
    return DeviceNotifications(
        devices=SqlNotifiedDevices(engine), live_sessions=_live(bindings, sessions),
        public_key=settings.public_key if settings.enabled else None)


def open_portals(cfg: Config, engine: Any) -> LookedAt | None:
    """What stores who looks at the portal, only while somebody may be notified."""
    return LookedAt(SqlOpenPortals(engine)) if cfg.api.notifications.enabled else None


def forget_devices(engine: Any) -> Callable[[str, str | None], Awaitable[None]]:
    """Forget the device of a session Nora ended, or of all of a person's. A failure undoes no
    end: the device is not told any more, and the next sweep forgets it."""
    devices = SqlNotifiedDevices(engine)

    async def _forget(person_id: str, session_id: str | None) -> None:
        try:
            await devices.forget_sessions(person_id, session_id)
        except Exception as exc:  # noqa: BLE001 — names no person
            log.error("device of an ended session not forgotten: error=%s", type(exc).__name__)

    return _forget


def device_loops(
    cfg: Config, engine: Any, access: Any, policy: Any, managed: Any, metrics: Any,
) -> tuple[DeviceSweep | DeviceNotices, ...]:
    """The sweep, and the sender while notifications are on and its private key is the public
    key's. Without managed identity nobody has a device."""
    settings, ory = cfg.api.notifications, cfg.identity.managed
    if managed.services is None or managed.session is None:
        if settings.enabled:
            raise StartupError('[api.notifications] needs [identity] backend = "managed"')
        return ()
    sessions = KratosSessionAuthority(
        public=KratosPublicClient(managed.session, ory.kratos_public_url,
                                  timeout_seconds=ory.timeout_seconds),
        admin=KratosClient(managed.session, ory.kratos_admin_url,
                           timeout_seconds=ory.timeout_seconds,
                           api_key=cfg.credentials.get(ory.kratos_admin_key_env) or None))
    live, stored = _live(managed.services.bindings, sessions), SqlNotifiedDevices(engine)
    sweep = DeviceSweep(stored=stored, live_sessions=live, metrics=metrics,
                        public_key=settings.public_key if settings.enabled else None)
    try:
        key = cfg.api.signing_key(cfg.credentials)
    except ValueError as exc:
        log.error("no device is told that Nora wrote: %s", exc)
        return (sweep,)
    if key is None:
        return (sweep,)

    def _primary_unit() -> str | None:
        address = policy.registry.primary_unit()
        return None if address is None else unquote(address.key)

    return (sweep, DeviceNotices(
        notices=stored, push=WebPush(key=key, contact=cfg.api.public.portal_origin),
        live_sessions=live, audience=DirectChangeAudience(access, _primary_unit),
        public_key=settings.public_key, metrics=metrics))
