"""Sends people's link notices as one-time codes are sent: a fixed text through every delivery
guard, to the exact account and nowhere else, from the process that holds its platform, in the
room's own slot: a busy room is told later."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from typing import Any

from nora.domain.audience import LINK_NOTICE
from nora.domain.managed import ManagedAccount
from nora.domain.models import ConversationTarget
from nora.domain.room_hold import HoldLost
from nora.engagement.stages import deliver
from nora.people import LinkNotices, link_notices
from nora.persons import direct_account_target

log = logging.getLogger("nora.app.link_notices")


class _Heard:
    """A platform for one notice, which remembers whether it said that it took nothing."""

    def __init__(self, adapter: Any) -> None:
        self._adapter = adapter
        self.took_nothing = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._adapter, name)

    @property
    def bind_owner(self) -> Any:
        """The adapter's own binding, still heard here; None for one that has none."""
        bind = getattr(self._adapter, "bind_owner", None)
        return None if bind is None else self._bound

    def _bound(self, owner: Any) -> _Heard:
        self._adapter = self._adapter.bind_owner(owner)
        return self

    async def send(self, **message: Any) -> Any:
        result = await self._adapter.send(**message)
        self.took_nothing = not result.ok and result.retryable and not result.uncertain
        return result


class DirectNotices:
    """`LinkNoticeDelivery` over the platforms this process holds and can write to privately."""

    def __init__(
        self, *, adapters: Mapping[str, Any], records: Any, doctrine_store: Any, canary: str,
        metrics: Any, slots: Any,
    ) -> None:
        self._adapters = adapters
        self._records = records
        self._doctrine_store = doctrine_store
        self._canary = canary
        self._metrics = metrics
        self._slots = slots

    async def reaches(self, account: ManagedAccount) -> bool:
        adapter = self._adapters.get(account.platform)
        if adapter is None or direct_account_target(account.bound_account()) is None:
            return False
        try:
            return bool((await adapter.health()).connected)
        except Exception as error:  # noqa: BLE001 — a platform that cannot say is not there
            log.warning("a platform could not say whether it is there: %s", type(error).__name__)
            return False

    async def deliver(self, account: ManagedAccount, text: str) -> bool:
        target = direct_account_target(account.bound_account())
        if target is None:
            return False
        key = (target.platform, target.conversation_id)
        hold = await self._slots.try_acquire(key)
        if hold is None:
            return False
        try:
            sent: bool = await hold.run(self._say(account, target, text))
        except HoldLost:
            sent = hold.spoke  # what reached the platform may have arrived
        finally:
            await self._slots.release_and_dispatch(key)
        return sent

    async def _say(self, account: ManagedAccount, target: ConversationTarget, text: str) -> bool:
        adapter = _Heard(self._adapters[account.platform])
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
            if await handle.deliverer.deliver(text, source=LINK_NOTICE):
                return True
            # A send that timed out is a plain failure here, and may still have arrived.
            return (handle.deliverer.last_outcome in ("send_failed", "send_uncertain")
                    and not adapter.took_nothing)
        except Exception as error:  # noqa: BLE001 — an error may quote the account
            log.error("link notice send failed: %s", type(error).__name__)
            return False


def notice_sender(cfg: Any, deps: Any) -> LinkNotices:
    """The sender of link notices over a running Nora's own parts."""
    return link_notices(deps.managed_services, DirectNotices(
        adapters=deps.registry.adapters, records=deps.audit,
        doctrine_store=deps.doctrine_store, canary=cfg.doctrine.canary, metrics=deps.metrics,
        slots=deps.slots))
