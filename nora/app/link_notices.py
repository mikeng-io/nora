"""Sends people's link notices as one-time codes are sent: a fixed text through every delivery
guard, to the exact account and nowhere else, from the process that holds its platform."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from typing import Any

from nora.domain.audience import LINK_NOTICE
from nora.domain.managed import ManagedAccount
from nora.engagement.stages import deliver
from nora.people import LinkNotices, link_notices
from nora.persons import direct_account_target

log = logging.getLogger("nora.app.link_notices")


class DirectNotices:
    """`LinkNoticeDelivery` over the platforms this process holds and can write to privately."""

    def __init__(
        self, *, adapters: Mapping[str, Any], records: Any, doctrine_store: Any, canary: str,
        metrics: Any,
    ) -> None:
        self._adapters = adapters
        self._records = records
        self._doctrine_store = doctrine_store
        self._canary = canary
        self._metrics = metrics

    def holds(self, account: ManagedAccount) -> bool:
        return (account.platform in self._adapters
                and direct_account_target(account.bound_account()) is not None)

    async def deliver(self, account: ManagedAccount, text: str) -> bool:
        target = direct_account_target(account.bound_account())
        if target is None:
            return False
        adapter = self._adapters[account.platform]
        try:
            identity = await adapter.resolve_identity()
            handle = deliver.build(
                store=self._records, adapter=adapter, target=target,
                doctrine=self._doctrine_store.get(), canary=self._canary,
                tag_id=f"link-{uuid.uuid4()}", nora_sender_id=identity.primary,
                conversation_id=target.conversation_id,
                # One message, no tools: nothing here is a model turn.
                budgets={"message_send": 1}, terminal=frozenset(),
                metrics=self._metrics, audience=LINK_NOTICE, composer=None,
            )
            return bool(await handle.deliverer.deliver(text, source=LINK_NOTICE))
        except Exception as error:  # noqa: BLE001 — an error may quote the account
            log.error("link notice send failed: %s", type(error).__name__)
            return False


def notice_sender(cfg: Any, deps: Any) -> LinkNotices:
    """The sender of link notices over a running Nora's own parts."""
    return link_notices(deps.managed_services, DirectNotices(
        adapters=deps.registry.adapters, records=deps.audit,
        doctrine_store=deps.doctrine_store, canary=cfg.doctrine.canary, metrics=deps.metrics))
