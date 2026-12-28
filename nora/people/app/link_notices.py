"""What Nora owes in a private chat: to the holders of a link that a code was brought and that it
is done, and after a first account was claimed to its chat and to the others who manage. The
stored record is the debt, and whoever holds the platform sends it. A notice the platform refused
is tried again; one that went out, or may have, is never sent twice.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Protocol

from nora.domain.account_linking import LinkState, PendingLink
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.managed_ports import BindingStore, LinkRequestStore
from nora.domain.management import LinkSide
from nora.people.app.first_account import FirstAccounts
from nora.people.domain.first_account import CLAIMED_TEXT, plain_name, told_managers_text
from nora.people.domain.links import ShownAccount, shown_account

log = logging.getLogger("nora.people.link_notices")

_KIND = "link_notice"
_SENDING, _SENT, _UNSENT = "sending", "sent", "unsent"
#: How long a notice the platform refused waits: twice as long each time, up to the last.
_FIRST_WAIT, _LONGEST_WAIT = timedelta(seconds=5), timedelta(minutes=10)
#: A notice nobody could send within this long after its request was opened is not owed.
_OWED_FOR = timedelta(days=1)
_PLATFORM_NAMES = {"signal": "Signal", "whatsapp": "WhatsApp", "discord": "Discord",
                   "telegram": "Telegram"}


class LinkNoticeDelivery(Protocol):
    """Private delivery of a fixed notice to one exact account."""

    async def reaches(self, account: ManagedAccount, conversation_id: str | None = None) -> bool:
        """Whether this process holds the platform of `account`, it answers now, and the account
        can be written to there: at its own address, or in the private chat named."""
        ...

    async def deliver(self, account: ManagedAccount, text: str) -> bool:
        """Send `text` to `account` alone; False only when it certainly did not go out."""
        ...

    async def told_in(self, account: ManagedAccount, conversation_id: str, text: str) -> bool:
        """The same in the private chat a claimed account wrote from, whatever it may do."""
        ...


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _named(account: ShownAccount) -> str:
    platform = _PLATFORM_NAMES.get(account.platform, account.platform)
    return f"{platform} account" + (f" «{account.label}»" if account.label else "")


def notice_text(link: PendingLink, side: LinkSide, other: ShownAccount) -> str | None:
    """What the holder of `side` is told of `link` as it stands, or None when nothing is owed.
    It approves nothing and carries no code."""
    stays = link.owners[side] == link.surviving_person
    whose = "this account" if stays else f"the {_named(other)}"
    if link.state is LinkState.COMMITTED:
        lost = "" if stays else (" The sessions, passkeys and second factors that this account's "
                                 "own identity had have ended.")
        return (f"This account and the {_named(other)} are now one identity with Nora: that of "
                f"{whose}. They hold whatever either could do, and share one private "
                f"conversation with her.{lost}")
    if link.state is not LinkState.PENDING:
        return None
    lost = "" if stays else ("The sessions, passkeys and second factors of this account's own "
                             "identity then end. ")
    return (f"A link code brought this account together with the {_named(other)}. If both "
            f"holders approve, they become one identity: that of {whose}. It holds whatever "
            "either may do, with one private conversation with Nora that both can ask about. "
            f"{lost}Approve or refuse it in the portal. "
            f"It lapses at {link.expires_at.astimezone(UTC):%H:%M} UTC. If this was not you, "
            "refuse it.")


class LinkNotices:
    """Claims and sends what is owed on the platforms `delivery` holds."""

    def __init__(
        self, bindings: BindingStore, links: LinkRequestStore, delivery: LinkNoticeDelivery,
        *, clock: Callable[[], datetime] = _now_utc, first: FirstAccounts | None = None,
        managers: Callable[[], Awaitable[frozenset[str]]] | None = None,
    ) -> None:
        """`first` and `managers`: the claims of first accounts, and who else is told of one."""
        self._bindings = bindings
        self._links = links
        self._delivery = delivery
        self._first = first
        self._managers = managers
        self._clock = clock
        self._failing = False
        #: The notices the platform refused here: when each is tried again, and the wait after.
        self._waiting: dict[str, tuple[datetime, timedelta]] = {}
        #: What was logged as told to nobody, once for each notice.
        self._untold: set[str] = set()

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
            if not link.by_code or link.state not in (LinkState.PENDING, LinkState.COMMITTED):
                continue
            for side in LinkSide:
                key = f"link-notice:{link.request_id}:{side.value}:{link.state.value}"
                if await self._is_owed(key, now):
                    await self._send(link, side, key, now)
        if self._first is not None:
            await self._first.end_lapsed()
            await self._tell_of_claims(self._first, now)

    async def _is_owed(self, key: str, now: datetime) -> bool:
        held = await self._bindings.operation(key)
        return ((held is None or held.outcome == _UNSENT)
                and self._waiting.get(key, (now, _FIRST_WAIT))[0] <= now)

    async def _tell_of_claims(self, first: FirstAccounts, now: datetime) -> None:
        """Tell the claimed chat, and in private everybody else who manages, once each."""
        claims = await self._bindings.claims()
        rooms = {claim.snapshot["account_id"]: claim.snapshot["conversation"] for claim in claims}
        for claim in claims:
            if claim.recorded_at is None or claim.recorded_at < now - _OWED_FOR:
                continue
            said, key = claim.snapshot, f"first-account-notice:{claim.operation_id}"
            account = await self._bindings.account_record(said["account_id"])
            if (account is not None and account.state is AccountState.BOUND
                    and account.person_id == said["person_id"] and await self._is_owed(key, now)):
                await self._tell(account, CLAIMED_TEXT, key, now, said["conversation"])
            if self._managers is None:
                continue
            who, shown = await self._bindings.person(said["person_id"]), first.shown(claim)
            text = told_managers_text(
                plain_name(None if who is None else who.display_name),
                _PLATFORM_NAMES.get(shown.platform, shown.platform), shown.digits)
            for manager in sorted(await self._managers() - {said["person_id"]}):
                if await self._is_owed(f"{key}:{manager}", now):
                    await self._tell_manager(manager, text, f"{key}:{manager}", now, rooms)

    async def _tell_manager(
        self, person_id: str, text: str, key: str, now: datetime, rooms: Mapping[str, str],
    ) -> None:
        """On the first of their accounts that can be reached now, or say that there is none."""
        if await self._bindings.person_lifecycle(person_id) is not PersonLifecycle.ACTIVE:
            return
        accounts = sorted(await self._bindings.bound_accounts((person_id,)),
                          key=lambda one: (one.platform, one.account_id))
        chats = {one.account_id: rooms.get(one.account_id) or _own_chat(one) for one in accounts}
        ways = [(one, None) for one in accounts] + [
            (one, room) for one in accounts if (room := chats[one.account_id]) is not None]
        for account, room in ways:
            if await self._delivery.reaches(account, room):
                await self._tell(account, text, key, now, room)
                return
        if key not in self._untold:
            self._untold.add(key)
            log.warning("somebody who manages has no chat where Nora can tell them that a first "
                        "account was claimed")

    async def _tell(
        self, account: ManagedAccount, text: str, key: str, now: datetime, room: str | None,
    ) -> None:
        await self._deliver(key, now, lambda: (
            self._delivery.deliver(account, text) if room is None
            else self._delivery.told_in(account, room, text)))

    async def _send(self, link: PendingLink, side: LinkSide, key: str, now: datetime) -> None:
        other = LinkSide.RECEIVING if side is LinkSide.INITIATING else LinkSide.INITIATING
        account = await self._bindings.record_for(account=link.pair.account(side))
        with_whom = await self._bindings.record_for(account=link.pair.account(other))
        if account is None or with_whom is None or not await self._delivery.reaches(account):
            return
        holder = (link.surviving_person if link.state is LinkState.COMMITTED
                  else link.owners[side])
        if account.person_id != holder:
            return  # the account changed hands: whoever holds it now is not told
        text = notice_text(
            link, side, shown_account(with_whom.platform, with_whom.label, with_whom.identifiers))
        if text is not None:
            await self._deliver(key, now, lambda: self._delivery.deliver(account, text))

    async def _deliver(
        self, key: str, now: datetime, deliver: Callable[[], Awaitable[bool]],
    ) -> None:
        """Claim the notice, send it, and say how that ended."""
        if not await self._begin(key):
            return
        sent = await deliver()
        await self._bindings.update_operation(_record(key, _SENT if sent else _UNSENT))
        if sent:
            self._waiting.pop(key, None)
            return
        _, wait = self._waiting.get(key, (now, _FIRST_WAIT))
        self._waiting[key] = now + wait, min(wait * 2, _LONGEST_WAIT)
        log.warning("a link notice was not sent; it is tried again")

    async def _begin(self, key: str) -> bool:
        """Whether this process sends it now."""
        # One that dies before the platform answers leaves it claimed: it may have gone out.
        async with self._bindings.mutation():
            held = await self._bindings.operation(key)
            if held is None:
                written = await self._bindings.record_operation(_record(key, _SENDING))
            elif held.outcome == _UNSENT:
                written = await self._bindings.update_operation(_record(key, _SENDING))
            else:
                return False
            return written.status is OutcomeStatus.COMPLETE


def _own_chat(account: ManagedAccount) -> str | None:
    """The private chat with an account where its own id names it, as on Telegram."""
    return next((one.value for one in account.identifiers if one.platform == "telegram"), None)


def _record(key: str, outcome: str) -> OperationRecord:
    return OperationRecord(
        key, _KIND, OperationJournalState.COMPLETE, MappingProxyType({}), outcome=outcome)
