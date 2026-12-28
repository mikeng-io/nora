"""The private chat's side of a first account: a code for whoever asks while somebody waits, and
undoing a claim. It runs before anything of a message is recorded, so no step reaches a model or a
transcript. The code is sent as a one-time code is: hidden in every record, and capped."""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError

from nora.app.link_notices import DirectNotices
from nora.app.otp import in_words
from nora.domain.first_account import PrivateChat
from nora.domain.identity import Identifier
from nora.domain.link_commands import link_command
from nora.domain.managed import OutcomeStatus
from nora.domain.models import NormalizedMessage
from nora.domain.whatsapp_jid import lid_form, parse_jid, phone_form
from nora.infra.sql.otp import SqlOtpStore
from nora.people import (
    NOT_UNDONE_TEXT,
    UNDONE_TEXT,
    HolderLinkService,
    OfferedCode,
    holder_links,
    offer_text,
)
from nora.platform.signal.parser import extract_envelope, sender_identifiers

log = logging.getLogger("nora.app.first_account_chat")

#: The kind of the one id by which a message of these platforms names its sender.
_SENDER_KIND = {"telegram": "user_id", "discord": "user_id", "instagram": "fbid"}


def _whatsapp(message: NormalizedMessage) -> frozenset[Identifier]:
    """The number and the LID, each where the bridge told it."""
    found: set[Identifier] = set()
    for field, kind, form in (
            ("sender_phone", "phone", phone_form), ("sender_lid", "lid", lid_form)):
        said = message.raw.get(field)
        if isinstance(said, str) and said:
            jid = parse_jid(said)
            user = form(jid.user if jid is not None else said)
            if user.lstrip("+").isdigit():
                found.add(Identifier("whatsapp", kind, user))
    return frozenset(found)


def private_chat(message: NormalizedMessage) -> PrivateChat | None:
    """The chat of a private message under every id its platform proved; None for one that
    names nobody."""
    if message.platform == "signal":
        held = sender_identifiers(extract_envelope(message.raw) or {})
    elif message.platform == "whatsapp":
        held = _whatsapp(message)
    else:
        kind = _SENDER_KIND.get(message.platform)
        held = frozenset() if kind is None or not message.sender_id else frozenset(
            {Identifier(message.platform, kind, message.sender_id)})
    return PrivateChat(message.platform, message.conversation_id, held,
                       message.sender_name) if held else None


@dataclass(frozen=True)
class FirstAccountWiring:
    """The link service with its first accounts, and the chat's side of them; neither with files."""

    holder: HolderLinkService | None = None
    step: Callable[[NormalizedMessage], Awaitable[bool]] | None = None


def first_accounts(
    cfg: Any, services: Any, engine: Any, *, adapters: Mapping[str, Any], records: Any,
    doctrine_store: Any, metrics: Any, slots: Any,
) -> FirstAccountWiring:
    """Claiming a first account in the process that holds the platforms."""
    if cfg.identity.backend != "managed":
        return FirstAccountWiring()
    holder = holder_links(services, engine=engine, code_key=(
        cfg.credentials.get(cfg.otp.secret_env, "").strip().encode()))
    chat = FirstAccountChat(
        holder, codes=SqlOtpStore(engine), max_per_hour=cfg.otp.max_per_hour,
        max_per_day=cfg.otp.max_per_day, notices=DirectNotices(
            adapters=adapters, records=records, doctrine_store=doctrine_store,
            canary=cfg.doctrine.canary, metrics=metrics, slots=slots))
    return FirstAccountWiring(holder, chat.step)


class FirstAccountChat:
    """Answers the two commands; everything else, and both while they mean nothing, goes on."""

    def __init__(
        self, holder: HolderLinkService, *, codes: SqlOtpStore, notices: DirectNotices,
        max_per_hour: int, max_per_day: int,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._holder = holder
        self._codes = codes
        self._notices = notices
        self._limits: Mapping[timedelta, int] = {
            timedelta(hours=1): max_per_hour, timedelta(days=1): max_per_day}
        self._clock = clock

    async def step(self, message: NormalizedMessage) -> bool:
        """Whether the message was a step of a first account, and so ends here."""
        command, first = link_command(message), self._holder.first
        chat = None if command is None or first is None else private_chat(message)
        if chat is None or first is None:
            return False
        # One message that is handed over twice is one step.
        event = uuid.uuid5(uuid.NAMESPACE_URL, "nora:first-account:" + "\x1f".join((
            message.platform, message.conversation_id, message.message_id,
            str(message.timestamp))))
        if command == "unlink":
            return await self._undone(chat, event)
        offers = await first.offers(chat)
        if offers:
            await self._answer(chat, offers, event)
        return bool(offers)

    async def _undone(self, chat: PrivateChat, event: uuid.UUID) -> bool:
        undone = await self._holder.undo_claim(chat, asked_by=f"first-account:{event}")
        if undone is None:
            return False
        # An unfinished one has taken the account away already; what is left goes on by itself.
        gone = undone.status in (OutcomeStatus.COMPLETE, OutcomeStatus.INCOMPLETE)
        if not await self._notices.say_in(
                chat.platform, chat.conversation_id, UNDONE_TEXT if gone else NOT_UNDONE_TEXT):
            log.warning("the answer to an undone claim was not sent")
        return True

    async def _answer(
        self, chat: PrivateChat, offers: tuple[OfferedCode, ...], event: uuid.UUID,
    ) -> None:
        """Send the codes once for one message, and not past what a chat may be sent."""
        now, until = self._clock(), min(offer.until for offer in offers)
        chat_key = hashlib.sha256(f"{chat.platform}\x1f{chat.conversation_id}".encode()).hexdigest()
        try:
            recorded = await self._codes.issue(
                # The caps are the chat's own: nobody's sign-in codes are counted against it.
                challenge_id=event, person_id=f"first-account:{chat_key[:32]}", purpose="adopt",
                platform=chat.platform, issued_at=now, expires_at=until,
                code_hash=hashlib.sha256(
                    "".join(offer.code for offer in offers).encode()).hexdigest(),
                limits=[(now - since, cap) for since, cap in self._limits.items()])
        except IntegrityError:
            return  # this very message was answered
        if not recorded:
            log.warning("a chat asked for a first account's code too often; it is not answered")
            return
        lifetime = in_words(until - now)
        if not await self._notices.say_code(
                chat.platform, chat.conversation_id, offer_text(offers, lifetime),
                hidden=offer_text(offers, lifetime, hidden=True), challenge_id=event):
            log.warning("a first account's code was not sent")
