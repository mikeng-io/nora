"""Tell each room, in fixed words and with no model, that Nora now recognises people in pictures.

People are told, not asked: nobody is learned or named before this reached a room they may view.
Only what the platform confirms counts, and only for the people read just before the send."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from nora.access import IdentityAccess
from nora.agent.room import Room
from nora.app.proactive_fire import FireRoom
from nora.doctrine.loader import DoctrineStore
from nora.domain.audience import RECOGNITION_NOTICE
from nora.domain.managed import Verdict
from nora.domain.models import ConversationTarget, DeliveryStatus
from nora.domain.ports import PlatformAdapter, RosterSource
from nora.domain.recognition import NoticeAttempt, notice_outcome
from nora.engagement.stages import deliver
from nora.infra.sql.recognition_notice import SqlRecognitionNotice
from nora.policy import Conversation, Policy

log = logging.getLogger("nora.app.recognition_notice")

TICK_SECONDS = 300.0
#: At most one notice per room in this long, whatever became of the last one.
_ROOM_LIMIT = timedelta(days=1)
#: Longer than any bridge call lives, so a send missing from its ledger by then never left.
_LEDGER_GRACE = timedelta(minutes=10)

_ENGLISH = (
    "I can now recognise the people here in pictures. "
    "I learn by myself from posts I already read, so nobody has to do anything. "
    "Matching faces happens on the machine I run on, and what I learn of them stays there. "
    "As before, the whole picture still goes to the AI model that describes it. "
    "To turn this off for yourself, which deletes what I learned of your face, "
    "open the You page: {you}"
)
_CANTONESE = (
    "我而家會認得相入面嘅大家。"
    "我會自己喺本來就有睇嘅帖文度學，大家乜都唔使做。"  # noqa: RUF001 — Chinese punctuation
    "認樣只會喺運行我嗰部機度做，我學到嘅樣唔會傳去任何地方。"  # noqa: RUF001 — same
    "成張相就同以前一樣，仍然會傳去負責描述相片嘅 AI 模型。"  # noqa: RUF001 — same
    "唔想我認得你，可以喺「You」頁熄咗佢，我學到你個樣嘅資料會一齊刪除：{you}"  # noqa: RUF001 — same
)


def notice_text(*, language: str, portal_url: str) -> str:
    """The whole notice. `language` is the deployment's BCP 47 tag: Chinese gets Cantonese in
    Traditional characters, anything else English."""
    chinese = language.split("-")[0].lower() in ("yue", "zh")
    return (_CANTONESE if chinese else _ENGLISH).format(you=f"{portal_url}/you")


class MembershipUnreadableError(RuntimeError):
    """Who may view a room could not be read in full."""


@dataclass(frozen=True)
class _Waiting:
    """The untold people last seen in a room, and when somebody was last added to them."""

    people: frozenset[str]
    since: datetime


class _LinkedRecords:
    """The record store one notice is sent through: its outbound line and the attempt's link to
    that line are stored in one transaction."""

    def __init__(self, records: Any, notices: SqlRecognitionNotice, attempt: NoticeAttempt) -> None:
        self._records = records
        self._notices = notices
        self._attempt = attempt

    def __getattr__(self, name: str) -> Any:
        return getattr(self._records, name)

    async def append(self, **line: Any) -> int:
        async def link(conn: Any, row_id: int) -> None:
            await self._notices.link_line(conn, self._attempt, row_id)

        return int(await self._records.append(**line, tx_hook=link))


class RecognitionNotifier:
    """Sends the notice in rooms open to unprompted speech where somebody has not been told."""

    def __init__(
        self, *, notices: SqlRecognitionNotice, access: IdentityAccess, policy: Policy,
        rosters: Mapping[str, RosterSource], adapters: Mapping[str, PlatformAdapter],
        is_live: Callable[[str], bool], records: Any, doctrine_store: DoctrineStore,
        canary: str, metrics: Any, content_checks: bool, text: str, quiet: timedelta,
        clock: Callable[[], datetime],
    ) -> None:
        self._notices = notices
        self._access = access
        self._policy = policy
        self._rosters = rosters
        self._adapters = adapters
        self._is_live = is_live
        self._records = records
        self._doctrine_store = doctrine_store
        self._canary = canary
        self._metrics = metrics
        self._content_checks = content_checks
        self._text = text
        self._quiet = quiet
        self._clock = clock
        self._waiting: dict[tuple[str, str], _Waiting] = {}

    async def run(self) -> None:
        """Tick for the life of the process."""
        while True:
            try:
                await self.tick()
            except Exception as error:  # noqa: BLE001 — SQL errors quote the ids written
                log.error("recognition notice tick failed: %s", type(error).__name__)
            await asyncio.sleep(TICK_SECONDS)

    async def tick(self) -> None:
        """Settle what is still open, then look at each room once, home rooms first: whoever is
        told there causes no notice in the unit's other rooms."""
        for attempt in await self._notices.open_attempts():
            await self._settle(attempt)
        rooms = sorted(self._policy.rooms(), key=lambda r: (
            not r.home_room, r.platform, r.primary_id))
        for room in rooms:
            try:
                await self._room(room)
            except Exception as error:  # noqa: BLE001 — an unread room is told nothing this time
                log.warning("recognition notice: a room was left out: %s", type(error).__name__)

    async def _settle(
        self, attempt: NoticeAttempt, delivery: DeliveryStatus | None = None,
    ) -> bool:
        """Close the attempt if there is proof of what became of it; True when told."""
        evidence = await self._notices.evidence(attempt)
        bridged = hasattr(self._adapters.get(attempt.platform), "bind_owner")
        now = self._clock()
        outcome = notice_outcome(
            evidence, delivery=delivery,
            ledgered=bridged and now - attempt.read_at >= _LEDGER_GRACE)
        if outcome == "open":
            return False
        await self._notices.settle(
            attempt.id, told_at=(evidence.ledger_at or now) if outcome == "told" else None)
        return outcome == "told"

    async def _room(self, room: Conversation) -> None:
        key = (room.platform, room.primary_id)
        adapter = self._adapters.get(room.platform)
        # Speaking unprompted is granted room by room (`Conversation.proactive`), never assumed.
        if not (room.unit and room.proactive) or adapter is None or not self._is_live(
                room.platform):
            return
        now = self._clock()
        if await self._notices.attempted_since(*key, now - _ROOM_LIMIT):
            return
        nora = await adapter.resolve_identity()
        read_at = self._clock()
        viewers, newly = await self._untold(room, nora.aliases)
        if not newly:
            self._waiting.pop(key, None)
            return
        waiting = self._waiting.get(key)
        # ponytail: people joining less than the quiet time apart for ever would postpone it for
        # ever. Bound the wait if a room that busy exists.
        since = now if waiting is None or newly - waiting.people else waiting.since
        self._waiting[key] = _Waiting(newly, since)
        if now - since < self._quiet:
            return
        del self._waiting[key]
        await self._send(NoticeAttempt(
            uuid.uuid4(), room.unit, *key, tuple(sorted(viewers)), read_at,
        ), adapter, nora.primary)

    async def _untold(
        self, room: Conversation, nora: frozenset[str],
    ) -> tuple[frozenset[str], frozenset[str]]:
        """The viewers in the room now not told in its unit, and those who call for a notice."""
        view = await Room(
            platform=room.platform, conversation_id=room.primary_id, access=self._access,
            roster_source=self._rosters.get(room.platform), self_ids=nora,
        ).members()
        if not view.available:
            raise MembershipUnreadableError("roster unavailable")
        # An uncertain send is never repeated for the people in it.
        uncertain = {
            person for attempt in await self._notices.open_attempts()
            if attempt.unit == room.unit for person in attempt.viewers
        }
        viewers, newly = set(), set()
        for person in view.people:
            ids = await self._access.identity_ids(person.person_id)
            if not ids:
                raise MembershipUnreadableError("a person's ids are unavailable")
            if room.unit in await self._notices.told(ids) or not await self._may(
                    room, ids[0], "view"):
                continue
            viewers.add(ids[0])
            if uncertain.isdisjoint(ids):
                newly.add(ids[0])
        if newly:
            for person in view.people:
                if await self._may(room, person.person_id, "speak"):
                    return frozenset(viewers), frozenset(newly)
        # Where nobody present may speak, Nora answers nobody, so she does not speak there.
        return frozenset(), frozenset()

    async def _may(self, room: Conversation, person_id: str, action: str) -> bool:
        check = await self._access.permitted(
            platform=room.platform, conversation_id=room.primary_id, person_id=person_id,
            permit=action)
        if check.verdict not in (Verdict.ALLOWED, Verdict.DENIED):
            raise MembershipUnreadableError("access unavailable")
        return check.allowed

    async def _send(
        self, attempt: NoticeAttempt, adapter: PlatformAdapter, nora_sender_id: str,
    ) -> None:
        # Stored first, so a restart in the middle of the send can still settle it.
        await self._notices.begin_attempt(attempt)
        target = ConversationTarget(attempt.platform, attempt.conversation_id, "group")
        handle = deliver.build(
            store=_LinkedRecords(self._records, self._notices, attempt),
            adapter=adapter, target=target,
            doctrine=self._doctrine_store.get(), canary=self._canary, tag_id=attempt.tag_id,
            nora_sender_id=nora_sender_id, conversation_id=attempt.conversation_id,
            budgets={"message_send": 1}, terminal=frozenset(), metrics=self._metrics,
            audience=RECOGNITION_NOTICE, composer=None, content_checks=self._content_checks,
        )
        await handle.deliverer.deliver(self._text, source=RECOGNITION_NOTICE, fulfils=False)
        outcome = handle.deliverer.last_outcome
        told = await self._settle(attempt, {
            "sent": DeliveryStatus.SENT, "send_uncertain": DeliveryStatus.UNCERTAIN,
        }.get(outcome, DeliveryStatus.FAILED))
        log.info("recognition notice on %s: %s (%s)", attempt.platform,
                 "told" if told else "not confirmed", outcome)


def build_recognition_notifier(
    cfg: Any, engine: Any, room: FireRoom, *, is_live: Callable[[str], bool],
    doctrine_store: DoctrineStore, metrics: Any, clock: Callable[[], datetime],
) -> RecognitionNotifier | None:
    """The notifier, or None where nobody may be told: recognition or its notice is off, there
    is no page to turn it off on, or the matcher is not local and the words would be false."""
    recognition = cfg.media.recognition
    if not (recognition.enabled and recognition.notice_enabled):
        return None
    if not cfg.documents.public_url:
        log.error("recognition notice refused: [documents] public_url is not set, so nobody "
                  "could turn recognition off")
        return None
    if not recognition.matcher_is_local:
        log.error("recognition notice refused: [media.recognition] url is not on this machine, "
                  "so the notice would be false")
        return None
    return RecognitionNotifier(
        notices=SqlRecognitionNotice(engine), access=room.access, policy=room.policy,
        rosters=room.rosters, adapters=room.adapters, is_live=is_live, records=room.records,
        doctrine_store=doctrine_store, canary=cfg.doctrine.canary, metrics=metrics,
        content_checks=cfg.content_checks.enabled,
        text=notice_text(language=cfg.doctrine.language_hint,
                         portal_url=cfg.documents.public_url),
        quiet=timedelta(seconds=recognition.notice_quiet_seconds), clock=clock,
    )
