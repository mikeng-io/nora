"""What Nora owes the holders of a link in a private chat: that a code was brought, and that the
link is done. The stored request is the debt; whoever holds an account's platform claims a
notice once and sends it, so the door that opened the request need not reach any platform.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Protocol

from nora.domain.account_linking import LinkState, PendingLink
from nora.domain.managed import (
    ManagedAccount,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
)
from nora.domain.managed_ports import BindingStore, LinkRequestStore
from nora.domain.management import LinkSide
from nora.people.domain.links import ShownAccount, shown_account

log = logging.getLogger("nora.people.link_notices")

_KIND = "link_notice"
#: A notice nobody could send within this long after its request was opened is not owed.
_OWED_FOR = timedelta(days=1)
_PLATFORM_NAMES = {"signal": "Signal", "whatsapp": "WhatsApp", "discord": "Discord",
                   "telegram": "Telegram"}


class LinkNoticeDelivery(Protocol):
    """Private delivery of a fixed notice to one exact account."""

    def holds(self, account: ManagedAccount) -> bool:
        """Whether this process can write to `account` privately."""
        ...

    async def deliver(self, account: ManagedAccount, text: str) -> bool:
        """Send `text` to `account` alone; False when the platform did not take it."""
        ...


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _named(account: ShownAccount) -> str:
    platform = _PLATFORM_NAMES.get(account.platform, account.platform)
    return f"{platform} account" + (f" «{account.label}»" if account.label else "")


def notice_text(link: PendingLink, other: ShownAccount) -> str | None:
    """What a holder is told of `link` as it stands, or None when nothing is owed. It approves
    nothing and carries no code."""
    if link.state is LinkState.COMMITTED:
        return (f"This account and the {_named(other)} are now one identity with Nora. They hold "
                "whatever either could do, and share one private conversation with her.")
    if link.state is not LinkState.PENDING:
        return None
    return (f"A link code brought this account together with the {_named(other)}. If both holders "
            "approve, they become one identity, holding whatever either may do, with one private "
            "conversation with Nora that both can ask about. Approve or refuse it in the portal. "
            f"It lapses at {link.expires_at.astimezone(UTC):%H:%M} UTC. If this was not you, "
            "refuse it.")


class LinkNotices:
    """Claims and sends what is owed on the platforms `delivery` holds."""

    def __init__(
        self, bindings: BindingStore, links: LinkRequestStore, delivery: LinkNoticeDelivery,
        *, clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._bindings = bindings
        self._links = links
        self._delivery = delivery
        self._clock = clock
        self._failing = False

    async def send_forever(
        self, *, interval_seconds: float,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Send what is owed every `interval_seconds` until cancelled."""
        while True:
            try:
                await self.send_owed()
                self._failing = False
            except Exception as error:  # noqa: BLE001 — the next tick tries again
                if not self._failing:
                    log.error("link notices unavailable: %s", type(error).__name__)
                self._failing = True
            await sleep(interval_seconds)

    async def send_owed(self) -> None:
        """Send each notice owed now, once."""
        now = self._clock()
        for opened in await self._links.opened_since(now - _OWED_FOR):
            link = opened.expire(now)
            for side in LinkSide:
                await self._send(link, side)

    async def _send(self, link: PendingLink, side: LinkSide) -> None:
        other = LinkSide.RECEIVING if side is LinkSide.INITIATING else LinkSide.INITIATING
        account = await self._bindings.record_for(account=link.pair.account(side))
        with_whom = await self._bindings.record_for(account=link.pair.account(other))
        if account is None or with_whom is None or not self._delivery.holds(account):
            return
        holder = (link.surviving_person if link.state is LinkState.COMMITTED
                  else link.owners[side])
        if account.person_id != holder:
            return  # the account changed hands: whoever holds it now is not told
        text = notice_text(
            link, shown_account(with_whom.platform, with_whom.label, with_whom.identifiers))
        if text is None or not await self._claim(link, side):
            return
        if not await self._delivery.deliver(account, text):
            log.warning("a link notice was not sent")

    async def _claim(self, link: PendingLink, side: LinkSide) -> bool:
        """Whether this process is the one to send it. One that dies after claiming leaves it
        unsent, never sent twice."""
        record = OperationRecord(
            f"link-notice:{link.request_id}:{side.value}:{link.state.value}", _KIND,
            OperationJournalState.COMPLETE, MappingProxyType({}), outcome="complete")
        async with self._bindings.mutation():
            if await self._bindings.operation(record.operation_id) is not None:
                return False
            written = await self._bindings.record_operation(record)
            return written.status is OutcomeStatus.COMPLETE
