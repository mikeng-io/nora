"""Nora's side of a platform bridge: what she sends, reads and asks of its health. What people
write arrives another way, and never through here."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Set
from dataclasses import replace
from typing import Any, TypeVar
from uuid import NAMESPACE_URL, uuid4, uuid5

import aiohttp

from nora.domain.actions import ActionOwner, NeverSentError
from nora.domain.identity import PlatformIdentity
from nora.domain.latch import DegradeLatch
from nora.domain.media import MediaBytes
from nora.domain.models import ConversationTarget, NormalizedMessage
from nora.domain.platform_state import ACCOUNT_LOST, ACCOUNT_UNREAD, NOT_SET_UP
from nora.domain.ports import (
    AdapterHealth,
    LinkPreview,
    Mention,
    OutboundAttachment,
    OutboundQuote,
    ReactionResult,
    Roster,
    SendResult,
    TextStyle,
)
from nora.domain.turn_deadline import seconds_left
from nora.domain.utf16 import utf16_len
from nora.platform.bridge.animation import as_played
from nora.platform.bridge.calls import (
    BridgeAccountGoneError,
    BridgeAwayError,
    BridgeCalls,
    BridgeEndpoint,
    BridgeNotSetUpError,
    BridgeUnavailableError,
    moment_ms,
)
from nora.platform.bridge.contract import (
    CAPTURE,
    HAND_OVER,
    MAX_TEXT_MARKS,
    RATE_LIMITED,
    SESSION,
    SIGN_IN,
    moment,
)
from nora.platform.bridge.wire import attachment_key_ok

__all__ = [
    "BridgeAccountGoneError", "BridgeAdapter", "BridgeEndpoint", "BridgeMediaSource",
    "BridgeNotSetUpError", "BridgeRoster", "BridgeUnavailableError", "bridge_not_ready",
]

log = logging.getLogger("nora.platform.bridge.client")
_Answer = TypeVar("_Answer")

#: What says that the act was not done and will not be.
_REFUSED = ("rejected", "unsupported", "denied")
#: What the bridge's door answers, without an outcome, to an operation it does not let in: of the
#: wrong shape or too large, or of a caller or a kind it does not know. Nothing was begun.
_TURNED_AWAY = (400, 401, 403, 404, 413)
#: How long an act may take before nobody waits for its end, and how often its record is asked
#: meanwhile. Signal gives a message with a file 60 seconds, Telegram 30 for each part.
_ACT_SECONDS, _ASK_AGAIN_SECONDS = 90.0, 1.0
#: How long an act waits for a bridge that is away, as at every release, and what it leaves of the
#: turn's time: a turn that ends in the middle of a send leaves the message in doubt.
_AWAY_SECONDS, _LEFT_SECONDS = 60.0, 10.0


def bridge_not_ready(exc: BaseException) -> bool:
    """Recognize only startup failures such as a pending platform login or refused connection."""
    if not isinstance(exc, BridgeUnavailableError):
        return False
    if exc.status == 503:
        return True
    cause = exc.__cause__
    return (isinstance(cause, aiohttp.ClientConnectorError)
            and isinstance(cause.os_error, ConnectionRefusedError))


async def _once_there(
    ask: Callable[[], Awaitable[_Answer]], *, over: type[Exception] = NeverSentError,
) -> _Answer:
    """What `ask` says, asked again while it fails with `over`, which had no effect."""
    left = seconds_left()
    wait = _AWAY_SECONDS if left is None else min(_AWAY_SECONDS, left - _LEFT_SECONDS)
    until = asyncio.get_running_loop().time() + wait
    while True:
        try:
            return await ask()
        except over:
            if asyncio.get_running_loop().time() + _ASK_AGAIN_SECONDS >= until:
                raise
        await asyncio.sleep(_ASK_AGAIN_SECONDS)


def _that_fit(mentions: Iterable[Mention], text: str) -> list[Mention]:
    """Without those a bridge refuses the whole message for: a wrong one costs the name, no more."""
    kept: list[Mention] = []
    end, limit = 0, utf16_len(text)
    for mention in sorted(mentions, key=lambda m: m.start):
        if mention.length < 1 or mention.start < end or mention.start + mention.length > limit:
            log.error("a mention does not fit its text; left out (start=%s, length=%s)",
                      mention.start, mention.length)
            continue
        kept.append(mention)
        end = mention.start + mention.length
    return kept


def file_key(name: str) -> str:
    """The key of a file that is sent with an act: the same each time the act is tried."""
    return str(uuid5(NAMESPACE_URL, f"nora:bridge-file:{name}"))


#: Where people write to a phone number, and how one is written. An id of digits is none.
_NUMBERED = frozenset({"signal", "whatsapp"})
_NUMBER = re.compile(r"\+[0-9]{8,15}")


class BridgeAdapter(DegradeLatch):
    """One per platform account in bridge mode. Its liveness latch is
    `DegradeLatch`'s; a `bind_owner` facade shares the root's latch."""

    latch_send_paths = ("send_via_bridge", "poll", "vote")

    def __init__(self, platform: str, endpoint: BridgeEndpoint,
                 owner: ActionOwner | None = None,
                 dm_recipients: Set[str] = frozenset(),
                 dm_gate: Callable[[str], Awaitable[bool]] | None = None,
                 was_up: Callable[[], Awaitable[bool]] | None = None) -> None:
        self.platform = platform
        self._was_up = was_up  # what Nora's own record says of this platform
        self._endpoint = endpoint
        self._owner = owner
        self._dm_recipients = dm_recipients
        self._dm_gate = dm_gate
        self._calls = BridgeCalls(endpoint)
        self._transport_owner: BridgeAdapter | None = None
        self._ordinal = 0
        self._unowned = uuid4().hex  # in the ids of acts that are nobody's work
        self._known: PlatformIdentity | None = None
        self._answers: str | None = None

    def answering(self, conversation_id: str) -> BridgeAdapter:
        """A facade that may write to the one private chat it answers, whoever that is: to give
        a code of a first account there, or say what became of it."""
        bound = self.bind_owner(self._owner)
        bound._answers = conversation_id
        return bound

    def bind_owner(self, owner: ActionOwner | None, *, after: int = 0) -> BridgeAdapter:
        """A facade with a durable action owner — how a fenced work identity
        reaches its sends. Owns its ordinal; borrows the root's transport.
        `after`: how many acts of the owner stand already and are not repeated."""
        bound = BridgeAdapter(self.platform, self._endpoint, owner,
                              dm_recipients=self._dm_recipients,
                              dm_gate=self._dm_gate)
        bound._ordinal = after
        bound._transport_owner = self._transport_owner or self
        bound._calls = bound._transport_owner._calls
        bound._answers = self._answers
        # One latch for the root and every facade: a work-bound or OTP send
        # can never pass a degraded root (platform-liveness.md).
        bound.share_latch(bound._transport_owner)
        return bound

    @property
    def action_owner(self) -> ActionOwner | None:
        """Return None when unbound so delivery can mint authority from its pending audit append."""
        return self._owner

    async def close(self) -> None:
        if self._transport_owner is None:
            await self._calls.close()

    async def link_again(
        self, attempt_id: str, *, first: bool = False,
    ) -> tuple[str, list[str] | None]:
        """How an attempt to link the account again stands, which this question begins or keeps
        going, and the rows of the code to scan while there is one. It is never logged.
        `first`: Nora has no account on record there."""
        outcome, item = await self._calls.submit(
            {"id": attempt_id, "kind": "relink", **({"first": True} if first else {})})
        if outcome == "complete":
            return "linked", None
        if outcome == "rejected":
            return str(item.get("reason") or "failed"), None
        linking = item.get("linking")
        if outcome != "pending" or not isinstance(linking, dict):
            raise BridgeUnavailableError(f"linking again is {outcome}")
        code = linking.get("code")
        rows = code if isinstance(code, list) and all(isinstance(r, str) for r in code) else None
        return str(linking.get("state") or ""), rows

    def _operation(self, kind: str, target: ConversationTarget, action_id: str,
                   **said: Any) -> dict[str, Any]:
        """An act in the words of the contract, with whose work it is."""
        owner = (self._owner.to_dict() if self._owner is not None
                 else {"kind": "live_invocation", "id": "app"})
        return {"id": action_id, "kind": kind, "authority": owner,
                "direct": target.conversation_type == "dm", "thread": target.thread or None,
                **said}

    async def _act(self, operation: Mapping[str, Any]) -> dict[str, Any]:
        """`complete`, one of `_REFUSED` or `uncertain`: its record ends it, never a second try."""
        async def ask() -> tuple[str, dict[str, Any]]:
            outcome, item = await self._calls.submit(operation)
            if outcome == "unavailable":  # not attempted: its platform is not signed in yet
                raise BridgeAwayError("the bridge could not begin")
            return outcome, item

        try:
            outcome, item = await _once_there(ask)
        except BridgeUnavailableError as exc:
            if isinstance(exc, NeverSentError) or exc.status in _TURNED_AWAY:
                return {"outcome": "rejected"}
            log.warning("an act may have been done, its record is asked: %s", exc)
            return await self._reconcile(operation["id"])
        if outcome == "complete" or outcome in _REFUSED:
            if item.get("reason") == "operation_conflict":
                # The record under the id is of another act, whose end says nothing of this one.
                log.warning("an act was refused: its id is spent on another; nothing was sent")
            return {**item, "outcome": outcome}
        return await self._reconcile(operation["id"])

    async def _reconcile(self, action_id: str) -> dict[str, Any]:
        """Ask on while the act is under way; a missing or another's record leaves it in doubt."""
        until = asyncio.get_running_loop().time() + _ACT_SECONDS
        while True:
            try:
                item = await self._calls.operation(action_id)
            except BridgeUnavailableError:
                item = None
            if item is None or (self._owner is not None and not self._mine(item)):
                return {"outcome": "uncertain"}
            if item.get("outcome") == "complete" or item.get("outcome") in _REFUSED:
                return item
            if (item.get("outcome") != "pending"
                    or asyncio.get_running_loop().time() >= until):
                return {"outcome": "uncertain"}
            await asyncio.sleep(_ASK_AGAIN_SECONDS)

    def _mine(self, item: Mapping[str, Any]) -> bool:
        authority, owner = item.get("authority"), self._owner
        return isinstance(authority, dict) and owner is not None and (
            authority.get("kind"), authority.get("id")) == (owner.kind, owner.id)

    # ---- PlatformAdapter -------------------------------------------------

    def set_aside(self) -> None:
        """Somebody paused or disconnected it in Nora: closed, and nothing about it is amiss."""
        self._known = None
        self.await_setup()

    async def _missing(self) -> str:
        """What `not_set_up` means here; unreadable is a fault, not to hide a lost account."""
        root = self._transport_owner or self
        if root._known is not None:
            return ACCOUNT_LOST
        if root._was_up is None:
            return NOT_SET_UP
        try:
            return ACCOUNT_LOST if await root._was_up() else NOT_SET_UP
        except Exception as exc:  # noqa: BLE001 — unknown is a fault here
            log.warning("%s: whether it was ever up cannot be read (%s)",
                        self.platform, type(exc).__name__)
            return ACCOUNT_UNREAD

    async def resolve_identity(self) -> PlatformIdentity:
        root = self._transport_owner or self
        try:
            accounts = await self._calls.own_accounts()
        except BridgeUnavailableError as exc:
            sign_in = None if isinstance(exc, NeverSentError) else await self._sign_in_reason()
            if sign_in == NOT_SET_UP:
                if (gone := await self._missing()) != NOT_SET_UP:
                    raise BridgeAccountGoneError(
                        "the bridge has no account any more", reason=gone) from exc
                raise BridgeNotSetUpError("the bridge is not set up") from exc
            if exc.status == 503 and sign_in == "token_refused":
                # A setting to be put right: no waiting cures it.
                raise BridgeUnavailableError(
                    "the platform refused the bridge's token", status=403) from exc
            if root._known is not None and (
                    exc.status == 503 or isinstance(exc, NeverSentError)):
                return root._known  # away or signing in: the act itself waits for that
            raise
        primary = accounts[0].get("id") if accounts else None
        if not isinstance(primary, str) or not primary.strip():
            raise BridgeUnavailableError("the bridge told no usable account of Nora's")
        root._known = PlatformIdentity(
            platform=self.platform, primary=primary,
            aliases=frozenset(str(form) for account in accounts
                              for form in account.get("accounts") or ()))
        return root._known

    async def _sign_in_reason(self) -> object:
        """Why the bridge says it is not signed in, None when it does not say."""
        try:
            sign_in = (await self._calls.health()).get(SIGN_IN, {})
        except BridgeUnavailableError:
            return None
        return sign_in.get("reason")

    async def own_name(self) -> str | None:
        """What Nora's account is called there, None when the bridge does not say."""
        try:
            accounts = await self._calls.own_accounts()
        except BridgeUnavailableError:
            return None
        name = accounts[0].get("name") if accounts else None
        return name if isinstance(name, str) else None

    async def own_address(self) -> str | None:
        """What a person needs to open a private chat with Nora: her number where the platform
        goes by one, else her public name. None when the bridge does not tell it now."""
        try:
            accounts = await self._calls.own_accounts()
        except BridgeUnavailableError:
            return None
        if len(accounts) != 1 or not isinstance(accounts[0], Mapping):
            return None  # nobody can say which of them is meant
        name, forms = accounts[0].get("name"), accounts[0].get("accounts")
        if self.platform not in _NUMBERED:
            return name if isinstance(name, str) and name else None
        numbers = [form for form in forms if isinstance(form, str) and _NUMBER.fullmatch(form)
                   ] if isinstance(forms, list) else []
        return numbers[0] if len(numbers) == 1 else None

    async def listen(self, *, on_message: Callable[[NormalizedMessage],
                                                   Awaitable[None]]) -> None:
        # Inbound is owned by the stream reader, not the adapter; idle so
        # adapter supervision has a task to keep alive.
        await asyncio.Event().wait()

    def _next_action_id(self, op: str) -> str:
        # Work-bound owners mint deterministic ids so a fenced retry replays
        # the SAME reservation; unbound live sends get unique ids.
        self._ordinal += 1
        if self._owner is not None:
            # Action ids reach logs, spans and URLs; a one-time code's owner is its challenge.
            name = (f"otp-{hashlib.sha256(self._owner.id.encode()).hexdigest()[:32]}"
                    if self._owner.kind == "otp_challenge" else self._owner.id)
            return f"{name}:{op}:{self._ordinal - 1}"
        return f"live:{self.platform}:{self._unowned}:{self._ordinal - 1}"

    async def send(self, *, target: ConversationTarget, text: str,
                   mentions: tuple[Mention, ...] = (),
                   styles: tuple[TextStyle, ...] = (),
                   preview: LinkPreview | None = None,
                   attachments: tuple[OutboundAttachment, ...] = (),
                   quote: OutboundQuote | None = None) -> SendResult:
        return await self.send_via_bridge(
            target, text, mentions=mentions, styles=styles, preview=preview,
            attachments=attachments, quote=quote)

    async def _recipient_allowed(self, target: ConversationTarget) -> bool:
        """Refuse an unadmitted 1:1 here, because the bridge has no policy file."""
        if target.conversation_type != "dm" or target.conversation_id == self._answers:
            return True
        if self._dm_gate is None:
            return not self._dm_recipients or target.conversation_id in self._dm_recipients
        try:
            gate = self._dm_gate  # A lookup alone sends nothing, whatever it fails with.
            return await _once_there(lambda: gate(target.conversation_id), over=Exception)
        except Exception as error:  # noqa: BLE001 — raising would read as an uncertain act
            log.error("recipient check failed; nothing sent: error=%s", type(error).__name__)
            return False

    async def send_via_bridge(self, target: ConversationTarget, text: str,
                              *, mentions: tuple[Mention, ...] = (),
                              styles: tuple[TextStyle, ...] = (),
                              preview: LinkPreview | None = None,
                              attachments: tuple[OutboundAttachment, ...] = (),
                              quote: OutboundQuote | None = None) -> SendResult:
        """Keep target and text positional for wrappers delegating platform sends."""
        if not await self._recipient_allowed(target):
            return SendResult(ok=False)
        played = await as_played(self.platform, attachments)
        if played is None:
            return SendResult(ok=False)
        # Upload custody keys before minting the action ID because each key consumes a send ordinal.
        # Retries must reproduce that order and reject changed bytes.
        keys = []
        for i, a in enumerate(played):
            key = file_key(f"{self.platform}:out-{self._next_action_id('send')}-{i}")
            try:
                await _once_there(functools.partial(self._calls.put_file, key, a.content))
            except BridgeUnavailableError as exc:
                # Nothing was asked to be sent yet.
                log.warning("a file for a message was not taken; nothing sent: %s", exc)
                return SendResult(ok=False)
            keys.append({"key": key, "name": a.filename, "media_type": a.media_type,
                         **({"animated": True} if a.animated else {})})
        item = await self._act(self._operation(
            "send", target, self._next_action_id("send"), subject=target.conversation_id,
            text=text,
            mentions=[{"start": m.start, "length": m.length, "account": m.recipient,
                       "handle": m.handle} for m in _that_fit(mentions, text)[:MAX_TEXT_MARKS]],
            styles=[{"start": s.start, "length": s.length, "style": s.style.value.lower()}
                    for s in styles[:MAX_TEXT_MARKS]],
            preview=vars(preview) if preview else None, attachments=keys,
            quote=None if quote is None else {
                "id": quote.platform_message_id, "account": quote.author_id,
                "sent_at": moment(quote.ts).isoformat()}))
        outcome = item.get("outcome")
        if outcome == "complete":
            # The platform's own handle for the sent message lands on the message row, so a later
            # reaction, edit or quote naming it resolves.
            return self._sent(item)
        if outcome in _REFUSED:
            limited = item.get("reason") == RATE_LIMITED
            wait = item.get("retry_after_seconds")
            return SendResult(ok=False, retryable=limited, retry_after=(
                float(wait) if limited and isinstance(wait, int | float) else None))
        # The send may have landed. The flag keeps the ambiguity REACHABLE — `Deliverer` records
        # it as such and nothing retries blindly.
        return SendResult(ok=False, uncertain=True)

    @staticmethod
    def _sent(item: Mapping[str, Any]) -> SendResult:
        refs = tuple(str(ref) for ref in item.get("messages") or () if ref)
        return SendResult(ok=True, timestamp=moment_ms(item.get("sent_at")),
                          platform_message_id=refs[0] if refs else None,
                          platform_message_ids=refs)

    async def poll(self, *, target: ConversationTarget, question: str,
                   options: tuple[str, ...], multiple: bool) -> SendResult:
        """Create a native poll; the bridge records its definition once the platform confirms."""
        return await self._settled("poll", target, subject=target.conversation_id,
                                   question=question, options=list(options), multiple=multiple)

    async def vote(self, *, target: ConversationTarget, poll: str,
                   options: tuple[str, ...]) -> SendResult:
        """Replace Nora's selection on a recorded poll, named by the bridge's own object refs."""
        return await self._settled("vote", target, room=target.conversation_id, subject=poll,
                                   options=list(options))

    async def _settled(self, kind: str, target: ConversationTarget, **said: Any) -> SendResult:
        """Read a lost answer back by id; an unsupported kind is refused before any effect."""
        if not await self._recipient_allowed(target):
            return SendResult(ok=False)
        item = await self._act(self._operation(kind, target, self._next_action_id(kind), **said))
        outcome = item.get("outcome")
        if outcome == "complete":
            return self._sent(item)
        return SendResult(ok=False, supported=outcome != "unsupported",
                          uncertain=outcome not in _REFUSED)

    async def react(self, *, target: ConversationTarget, emoji: str,
                    to_author: str, to_timestamp: int,
                    to_message_id: str = "", remove: bool = False
                    ) -> ReactionResult:
        item = await self._act(self._operation(
            "react", target, self._next_action_id("react"), room=target.conversation_id,
            subject=to_message_id or None, account=to_author,
            sent_at=moment(to_timestamp).isoformat() if to_timestamp else None,
            emoji=emoji, remove=remove))
        return ReactionResult(ok=item.get("outcome") == "complete",
                              supported=item.get("outcome") != "unsupported")

    async def health(self) -> AdapterHealth:
        try:
            parts = await self._calls.health()
        except BridgeUnavailableError as exc:
            return AdapterHealth(platform=self.platform, connected=False, detail=str(exc))

        if (parts.get(SIGN_IN, {}).get("reason") == NOT_SET_UP
                and (gone := await self._missing()) != NOT_SET_UP):
            # Lost while she runs: told like an account that was signed out.
            return AdapterHealth(platform=self.platform, connected=False, degraded=True,
                                 signed_out=True, detail=gone)

        def _is(name: str, *states: str) -> bool:
            return parts.get(name, {}).get("state") in states

        hand_over = parts.get(HAND_OVER, {})
        aside, oldest = hand_over.get("set_aside"), hand_over.get("set_aside_oldest_seconds")
        ill = (str(parts[name].get("reason") or name)
               for name in (SIGN_IN, SESSION, CAPTURE, HAND_OVER)
               if name in parts and not _is(name, "ok"))
        return AdapterHealth(
            platform=self.platform, connected=_is(SESSION, "ok", "degraded"),
            degraded=_is(SESSION, "degraded") or _is(HAND_OVER, "degraded", "unavailable")
            or _is(CAPTURE, "degraded", "unavailable"),
            detail=next(ill, ""), signed_out=_is(SIGN_IN, "unavailable"),
            set_aside=aside if type(aside) is int else None,
            set_aside_oldest_seconds=(float(oldest) if isinstance(oldest, int | float)
                                      and not isinstance(oldest, bool) else None))


class BridgeMediaSource:
    """The `MediaSource` whose bytes live in bridge custody: `ref.platform_id` is the key the
    bridge holds them under since it captured the message."""

    def __init__(self, platform: str, endpoint: BridgeEndpoint) -> None:
        self.platform = platform
        self._endpoint = endpoint

    async def fetch(self, *, ref: Any) -> MediaBytes:
        if not attachment_key_ok(ref.platform_id):
            # No bridge holds bytes under such a key, and it could name another path of the bridge.
            return MediaBytes(available=False, reason="absent")
        try:
            async with BridgeCalls(self._endpoint) as calls:
                data = await calls.get_file(ref.platform_id)
        except BridgeUnavailableError as exc:
            return MediaBytes(available=False, reason=(
                "bridge_unreachable" if exc.status is None else f"bridge_{exc.status}"))
        if data is None:
            return MediaBytes(available=False, reason="absent")
        return MediaBytes(available=True, data=data)


class BridgeRoster:
    """Who can read a room, as its bridge tells it whole. Fails closed: a room the bridge does not
    know, a page that is missing and a member it cannot name are all unavailable."""

    def __init__(self, platform: str, endpoint: BridgeEndpoint) -> None:
        self.platform = platform
        self._endpoint = endpoint

    async def roster(self, *, conversation_id: str) -> Roster:
        async with BridgeCalls(self._endpoint) as calls:
            members, rooms = await asyncio.gather(
                calls.all_of("members", room=conversation_id),
                calls.all_of("rooms", room=conversation_id))
        room = rooms.items[0] if rooms is not None and rooms.items else {}
        server = room.get("server") or {}
        unread = Roster(available=False, room_name=str(room.get("name") or ""),
                        server_name=str(server.get("name") or ""))
        if members is None or not members.found:
            log.warning("%s roster is unavailable", self.platform)
            return unread
        forms = [member.get("accounts") for member in members.items]
        if any(not isinstance(ids, list) or not ids
               or any(not isinstance(i, str) or not i for i in ids) for ids in forms) or (
                self.platform in ("discord", "instagram") and not forms):  # she is in it at least
            return unread
        if self.platform == "discord" and not all(
                isinstance(member.get("in_room"), bool) for member in members.items):
            return unread  # Its list is the whole server's, and nobody says who is in the channel.
        return replace(
            unread, available=True, members=tuple(frozenset(ids or ()) for ids in forms),
            outside=frozenset(i for member in members.items if member.get("in_room") is False
                              for i in member["accounts"]),
            member_names={str(member["id"]): tuple(member["names"]) for member in members.items
                          if member.get("names")})
