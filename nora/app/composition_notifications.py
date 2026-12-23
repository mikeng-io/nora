"""Notifications' wiring: what the public door reads and stores, and the sender that Nora runs.
The door is given the public key alone; the private half is loaded only where notices are sent."""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import unquote

from nora.app.startup import StartupError
from nora.config import Config
from nora.conversation import (
    DeviceNotices,
    DeviceNotifications,
    DirectChangeAudience,
    SqlNotifiedDevices,
    WebPush,
    load_private_key,
)
from nora.domain.managed_ports import BindingStore
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.people import KratosSessionAuthority, SessionAuthority, live_session_ids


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


def device_notices(
    cfg: Config, engine: Any, access: Any, policy: Any, managed: Any, metrics: Any,
) -> DeviceNotices | None:
    """The sender, or None while notifications are off. A private key that is missing or not the
    public key's stops the start."""
    settings, ory = cfg.api.notifications, cfg.identity.managed
    if not settings.enabled:
        return None
    if managed.services is None or managed.session is None:
        raise StartupError('[api.notifications] needs [identity] backend = "managed"')
    try:
        key = load_private_key(cfg.credentials.get(settings.private_key_env, ""),
                               public=settings.public_key)
    except ValueError as exc:
        raise StartupError(f"[api.notifications] {settings.private_key_env}: {exc}") from None
    sessions = KratosSessionAuthority(
        public=KratosPublicClient(managed.session, ory.kratos_public_url,
                                  timeout_seconds=ory.timeout_seconds),
        admin=KratosClient(managed.session, ory.kratos_admin_url,
                           timeout_seconds=ory.timeout_seconds,
                           api_key=cfg.credentials.get(ory.kratos_admin_key_env) or None))

    def _primary_unit() -> str | None:
        address = policy.registry.primary_unit()
        return None if address is None else unquote(address.key)

    return DeviceNotices(
        notices=SqlNotifiedDevices(engine),
        push=WebPush(key=key, contact=cfg.api.public.portal_origin),
        live_sessions=_live(managed.services.bindings, sessions),
        audience=DirectChangeAudience(access, _primary_unit),
        public_key=settings.public_key, metrics=metrics)
