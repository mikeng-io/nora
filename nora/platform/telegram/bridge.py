"""The telegram bridge: the only reader of Nora's bot, its capture, queueing and action API.

An update is confirmed by the next `getUpdates` only once it is journaled or refused. While
nobody can say which rooms are allowed it is held, and a broken journal stops the reading. The
rest of the contract is docs/design/platform/telegram.md."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, get_args

from aiohttp import web

from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.memory import EffectRecorder
from nora.platform.bridge import telemetry as bt
from nora.platform.bridge.admission import AdmissionList, unknown_reason
from nora.platform.bridge.clearing import clearing_of
from nora.platform.bridge.contract import (
    NoSuchThingError,
    OwnAccountItem,
    PlatformActivityItem,
    PlatformActivityQuery,
    PlatformMemberItem,
    PlatformMembersQuery,
    PlatformRoomItem,
    PlatformRoomsQuery,
)
from nora.platform.bridge.custody import Custody
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.intake import IntakeSettings
from nora.platform.bridge.journal import Journal, JournalError, until_writable
from nora.platform.bridge.operations import BridgeActionRecords, platform_effect
from nora.platform.bridge.projection import projected_room_unit
from nora.platform.bridge.queue import StreamProducer, stream_name
from nora.platform.bridge.rehydrate import message_to_dict
from nora.platform.bridge.service import (
    DurableActionService,
    JournalCaptureSink,
    JournalPublisher,
    admits_command,
    admitted,
)
from nora.platform.bridge.serving import JOURNAL_BROKEN, bridge_part, health_parts
from nora.web.v1 import HealthPart
from nora.web.v1.services import Services

from .bot_api import BotApi, BotApiRefusedError, BotApiUncertainError, BotApiUnreachableError
from .parser import ALLOWED_UPDATES, PLATFORM, BotSelf, Captured, parse_update
from .send import TelegramExecutor

log = logging.getLogger("nora.platform.telegram.bridge")

OFFERS = frozenset({"send"})

#: How long one `getUpdates` holds the request open, and the client's budget around it.
LONG_POLL_SECONDS = 25
_POLL_BUDGET_SECONDS = LONG_POLL_SECONDS + 15
_LOCK_RETRY_SECONDS = 5.0
_ADMISSION_RETRY_SECONDS = 5.0
_MAX_BACKOFF_SECONDS = 60.0

ReadingState = Literal[
    "starting", "standby", "reading", "called", "unreachable", "token_refused",
    "conflict", "journal_broken", "admission_unavailable",
]
READING_STATES: frozenset[str] = frozenset(get_args(ReadingState))

UpdateOutcome = Literal["captured", "denied", "refused", "uncaptured"]
UPDATE_OUTCOMES: frozenset[str] = frozenset(get_args(UpdateOutcome))


@dataclass(frozen=True)
class TelegramBridgeConfig:
    account_key: str
    services: Services  # who may ask this bridge
    bot_token: str = field(repr=False)  # the bot's whole Telegram credential
    api_base: str
    port: int
    redis_url: str = field(repr=False)
    database_url: str = field(repr=False)
    journal_path: Path
    projection_dir: Path
    correlation_key: bytes = field(repr=False)
    key_version: int
    intake: IntakeSettings | None = None  # set: handed over through `intake`, not Redis

    def __repr__(self) -> str:
        return f"TelegramBridgeConfig(account_key={self.account_key!r})"

    @property
    def stream(self) -> str:
        return stream_name(PLATFORM, self.account_key)

    @property
    def lock_path(self) -> Path:
        return self.journal_path.with_suffix(".lock")


class ReaderLock:
    """An exclusive `flock` beside the journal: held by the one copy allowed to read."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._fd: int | None = None

    def try_acquire(self) -> bool:
        if self._fd is not None:
            return True
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None


class TelegramBridge:
    def __init__(
        self, cfg: TelegramBridgeConfig, *, api: BotApi, redis_client: Any,
        store: SqlBridgeStore, metrics: Any | None = None,
        effects: EffectRecorder | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not cfg.account_key or cfg.account_key == "default":
            raise ValueError("account_key must be a set, opaque value")
        self.cfg = cfg
        self.api = api
        self.redis = redis_client
        self.store = store
        self._metrics = metrics
        self._admission_list = AdmissionList(cfg.projection_dir / f"{PLATFORM}.json")
        self._sleep = sleep
        self.journal = Journal(cfg.journal_path)
        self.lock = ReaderLock(cfg.lock_path)
        self.producer = (cfg.intake.producer(cfg.journal_path) if cfg.intake is not None
                         else StreamProducer(redis_client, cfg.stream))
        self._publisher = JournalPublisher(
            journal=self.journal, producer=self.producer, metrics=metrics)
        self.clearing = clearing_of(
            journal=self.journal, journal_path=cfg.journal_path, publisher=self._publisher,
            producer=self.producer, store=store)
        # No receipt: reactions are not offered on Telegram, so no intent is ever frozen.
        self._sink = JournalCaptureSink(
            journal=self.journal, publisher=self._publisher, metrics=metrics,
            hold=False)  # Telegram itself keeps an update that is not confirmed
        self._executor = TelegramExecutor(api)
        self._actions = DurableActionService(
            store=store, platform=PLATFORM, account_key=cfg.account_key,
            execute=self._executor, receipt_intents=frozenset,
            ops=OFFERS, metrics=metrics, effects=effects,
            room_unit=self._projected_unit)
        self.records = BridgeActionRecords(self._actions, source=f"{PLATFORM}-bridge")
        self.me: BotSelf | None = None
        self.privacy_mode: bool | None = None
        self.state: ReadingState = "starting"
        self.conflict: str = ""
        self.offset: int | None = None

    # ---- admission ---------------------------------------------------------

    def load_projection(self) -> dict[str, Any] | None:
        """What policy admits, or None while nobody can say: unknown, never a refusal."""
        proj = self._admission_list.read()
        return None if unknown_reason(proj) else proj

    async def _admission(self) -> dict[str, Any]:
        """Wait until a list decides: confirming the update meanwhile would lose it."""
        while (proj := self.load_projection()) is None:
            if self.state != "admission_unavailable":
                log.error("nobody can say which telegram rooms are allowed; holding the update")
            self.state = "admission_unavailable"
            await self._sleep(_ADMISSION_RETRY_SECONDS)
        if self.state == "admission_unavailable":
            self.state = "reading"
        return proj

    def _projected_unit(self, room: str) -> str | None:
        return projected_room_unit(
            self._admission_list.path, self.load_projection() or {}, room)

    def _count(self, outcome: UpdateOutcome, reason: str = "") -> None:
        if self._metrics is not None:
            self._metrics.inc("nora_telegram_updates_total", outcome=outcome, reason=reason)

    # ---- reading -----------------------------------------------------------

    async def _own_journal(self) -> None:
        """Hold the lock until `close`: even recovery may truncate what another copy appends."""
        while True:
            try:
                if self.lock.try_acquire():
                    return
                self.state = "standby"
            except OSError:
                self.state = "journal_broken"  # the lock lies beside it
            await self._sleep(_LOCK_RETRY_SECONDS)

    async def capture(self) -> None:
        """Read until stopped. Returns when reading must stop for good in this process."""
        await self._own_journal()
        with contextlib.suppress(JournalError):
            self.journal.probe()  # a broken one is told while Telegram is still away
        if not await self.identify():
            return
        while True:
            try:
                self.journal.probe()
                await self._read()
                return
            except JournalError as exc:
                self.state = "journal_broken"
                log.error("telegram journal cannot append; reading waits for it: %s", exc)
            await until_writable(self.journal, self._sleep)  # Telegram keeps what is not confirmed

    async def identify(self) -> bool:
        """Read who the bot is, for as long as that takes; False for a token Telegram refuses.
        From then on Telegram may call this bridge, unless it reads instead."""
        backoff = 1.0
        while True:
            try:
                me = await self.api.call("getMe", timeout=15)
            except BotApiRefusedError as exc:
                if exc.code in (401, 404):
                    self.state = "token_refused"
                    log.error("telegram refused the bot token (%s); not reading", exc.code)
                    return False
                me = None
            except (BotApiUnreachableError, BotApiUncertainError):
                me = None
            if (isinstance(me, dict) and isinstance(me.get("id"), int)
                    and isinstance(me.get("username"), str)):
                names = {me["username"], *(me.get("active_usernames") or ())}
                self.me = BotSelf(me["id"], frozenset(str(n).lower() for n in names if n),
                                  me["username"] or None)
                self.privacy_mode = not bool(me.get("can_read_all_group_messages"))
                self.state = "called"
                return True
            self.state = "unreachable"
            await self._sleep(backoff)
            backoff = min(backoff * 2, _MAX_BACKOFF_SECONDS)

    async def _read(self) -> None:
        backoff = 1.0
        self.state = "reading"
        while True:
            params: dict[str, Any] = {"timeout": LONG_POLL_SECONDS,
                                      "allowed_updates": list(ALLOWED_UPDATES)}
            if self.offset is not None:
                params["offset"] = self.offset
            try:
                updates = await self.api.call(
                    "getUpdates", params, timeout=_POLL_BUDGET_SECONDS)
            except BotApiRefusedError as exc:
                if exc.code == 409:
                    self.state = "conflict"
                    self.conflict = ("webhook" if "webhook" in exc.description.lower()
                                     else "second_reader")
                    log.error("telegram capture stopped: %s holds the bot's updates",
                              self.conflict)
                    return
                if exc.code == 401:
                    self.state = "token_refused"
                    log.error("telegram refused the bot token; reading stopped")
                    return
                updates = None
            except (BotApiUnreachableError, BotApiUncertainError):
                updates = None
            if not isinstance(updates, list):
                self.state = "unreachable"
                await self._sleep(backoff)
                backoff = min(backoff * 2, _MAX_BACKOFF_SECONDS)
                continue
            self.state = "reading"
            backoff = 1.0
            if not updates:
                # Everything before the offset is confirmed. Drop it: after a quiet week
                # Telegram picks the next id at random, and a lower one would be skipped.
                self.offset = None
            for update in sorted(updates, key=_update_id):
                await self.handle(update)
                uid = _update_id(update)
                if uid >= 0:
                    # Confirmed by the NEXT getUpdates: only after the line above returned.
                    self.offset = uid + 1

    async def handle(
        self, update: Any, *, keep: Callable[[Envelope], Awaitable[object]] | None = None,
    ) -> None:
        """Journal one admitted message, or `keep` it; leave nothing at all for anything else."""
        if self.me is None:
            raise RuntimeError("handle() before the bot's identity was read")
        parsed = parse_update(update, self.me)
        if not isinstance(parsed, Captured):
            self._count(parsed.outcome, parsed.reason)
            return
        msg = parsed.message
        proj = await self._admission()
        if not admitted(proj, conversation_id=msg.conversation_id, sender_id=msg.sender_id,
                        conversation_type=msg.conversation_type) and not admits_command(
                            proj, self._admission_list.first_account, msg):
            self._count("denied", "admission")
            return
        with bt.producer_span(PLATFORM, kind="message") as carrier:
            now = int(time.time() * 1000)
            source = canonical_source_key(
                PLATFORM, self.cfg.account_key, msg.conversation_id, "message", msg.message_id)
            await (keep or self._sink.capture)(Envelope(
                platform=PLATFORM, account_key=self.cfg.account_key, kind="message",
                source_key=source,
                event_id=event_id(source, key=self.cfg.correlation_key,
                                  key_version=self.cfg.key_version),
                conversation_id=msg.conversation_id,
                conversation_type=msg.conversation_type,
                sender_id=msg.sender_id, sender_name=msg.sender_name,
                sent_ms=msg.timestamp or None, received_ms=now, queued_ms=now,
                time_quality="upstream" if msg.timestamp else "bridge_local",
                message=message_to_dict(msg), trace=dict(carrier),
                admission_rev=int(proj.get("revision") or 0)))
        self._count("captured")

    async def publish(self) -> None:
        await self._own_journal()
        await self._publisher.run()

    async def keep_clearing(self) -> None:
        await self._own_journal()
        await self.clearing.run()

    def stop_publishing(self) -> None:
        self._publisher.stop()

    # ---- its part of Nora's API --------------------------------------------

    def routes(self) -> web.Application:
        return bridge_part(
            PLATFORM, services=self.cfg.services, reads=self,
            records=self.records,
            effect=platform_effect(self._executor), offers=OFFERS,
            files=Custody(None, source=f"{PLATFORM}-bridge").files(), health=self.health,
            metrics=self._metrics)

    async def health(self) -> tuple[HealthPart, ...]:
        """The session, the token, the reading and the hand-over, each answered on its own."""
        reading, refused = self.state in ("reading", "called"), self.state == "token_refused"
        away = self.state in ("starting", "unreachable") or refused
        unmet = self.state == "journal_broken" and self.me is None
        return health_parts(
            session=self.state if away else "starting" if unmet else None,
            sign_in="token_refused" if refused else None,
            capture=JOURNAL_BROKEN if self.journal.broken else (
                None if reading else self.conflict or self.state),
            hand_over=self._publisher.report())

    async def own_accounts(self) -> Sequence[OwnAccountItem] | None:
        if self.me is None or self.state == "token_refused":  # signed out: nobody's account now
            return None
        own = str(self.me.user_id)
        return [OwnAccountItem(id=own, name=self.me.username, accounts=[own])]

    async def rooms(self, query: PlatformRoomsQuery) -> Sequence[PlatformRoomItem] | None:
        """A group's title. A chat the bot cannot see is no room of its."""
        chat_id = query.room or ""
        if not chat_id.removeprefix("-").isdecimal():
            raise NoSuchThingError("no such chat")
        try:
            chat = await self.api.call("getChat", {"chat_id": int(chat_id)}, timeout=10)
        except BotApiRefusedError as exc:
            if exc.code in (400, 403):
                raise NoSuchThingError("no such chat") from exc
            return None
        except (BotApiUnreachableError, BotApiUncertainError):
            return None
        title = chat.get("title") if isinstance(chat, dict) else None
        return [PlatformRoomItem(id=chat_id, name=title if isinstance(title, str) else None)]

    async def members(self, query: PlatformMembersQuery) -> Sequence[PlatformMemberItem] | None:
        """Never known: a bot cannot list who is in a group."""
        return None

    async def activity(self, query: PlatformActivityQuery) -> Sequence[PlatformActivityItem] | None:
        return None

    async def close(self) -> None:
        self.stop_publishing()
        self.lock.release()
        with contextlib.suppress(Exception):
            await self.api.close()


def _update_id(update: Any) -> int:
    uid = update.get("update_id") if isinstance(update, dict) else None
    return uid if isinstance(uid, int) and not isinstance(uid, bool) else -1
