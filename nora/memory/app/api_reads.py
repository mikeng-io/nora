"""What every person-facing graph read on Nora's v1 API shares: one fail-closed answer, one
text screen, and the active names of the people it shows."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypeVar

from nora.agent.egress import mask_coordinates
from nora.domain.api import NamedRoom, Read, ReadOutcome, Scope, ScopeKind
from nora.domain.lineage import split_room
from nora.domain.managed import PersonLifecycle
from nora.domain.managed_ports import BindingStore

log = logging.getLogger("nora.memory.api_reads")

T = TypeVar("T")

DEFAULT_READ_TIMEOUT_SECONDS = 5.0
SELF_SCOPE = Scope(kind=ScopeKind.SELF)

TextScreen = Callable[[str], str | None]
RoomKey = tuple[str, str]
RoomLabel = Callable[[str, str], str]
PrimaryRoom = Callable[[str, str], str]


class NotVisible(Exception):  # noqa: N818 — becomes the `nothing_found` answer
    """Absent, unknown or not the viewer's to see: one answer for all three."""


class Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """Authority could not be reached or changed while the read was in flight."""


@dataclass(frozen=True)
class ActivePerson:
    """An active person named on an answer, by canonical id and screened display name."""

    id: str
    name: str | None


def now_utc() -> datetime:
    return datetime.now(UTC)


def to_utc(value: object) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
        return value.astimezone(UTC)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    raise ValueError(f"unsupported timestamp value: {type(value).__name__}")


class ReleaseGuard:
    """Shape one read's answer and the text and names it releases."""

    def __init__(
        self,
        *,
        source: str,
        bindings: BindingStore,
        screen: TextScreen,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._source = source
        self._bindings = bindings
        self._screen = screen
        self._clock = clock

    def read_clock(self) -> datetime:
        return self._clock()

    async def answer(
        self, work: Callable[[], Awaitable[T]], *, complete: Callable[[], bool] = lambda: True,
    ) -> Read[T]:
        """`complete` says, once `work` is done, whether a bound stopped what it read."""
        observed_at = self._clock()
        try:
            payload = await work()
        except NotVisible:
            return Read(
                outcome=ReadOutcome.NOTHING_FOUND,
                payload=None,
                observed_at=observed_at,
                source=self._source,
                scope=SELF_SCOPE,
            )
        except Exception as exc:  # noqa: BLE001 — fail closed; never log unit, viewer or text
            log.error("%s read failed: error=%s", self._source, type(exc).__name__)
            return Read(
                outcome=ReadOutcome.UNAVAILABLE,
                payload=None,
                observed_at=observed_at,
                source=self._source,
                scope=SELF_SCOPE,
                failed_sources=(self._source,),
                complete=False,
            )
        return Read(
            outcome=ReadOutcome.OK,
            payload=payload,
            observed_at=observed_at,
            source=self._source,
            scope=SELF_SCOPE,
            complete=complete(),
        )

    def safe_text(self, raw: str) -> str | None:
        """Mask coordinates whatever the content-check setting, then the reply and canary screen."""
        masked = mask_coordinates(raw)
        return None if self._screen(masked) else masked

    def room(
        self, origin_room: str | None, rooms: Collection[RoomKey], label: RoomLabel | None,
        primary_room: PrimaryRoom | None = None,
    ) -> NamedRoom | None:
        """The room a row came from, only when it is one of the viewer's `rooms`."""
        if not origin_room:
            return None
        platform, conversation_id = split_room(origin_room)
        if platform is None or (platform, conversation_id) not in rooms:
            return None
        named = NamedRoom.of((platform, conversation_id), label, primary_room)
        return NamedRoom(named.id, self.safe_text(named.name) if named.name else None)

    async def active_people(self, raw_ids: Iterable[str]) -> dict[str, ActivePerson]:
        """Each raw id that resolves to an active, published person, under its canonical id."""
        people: dict[str, ActivePerson] = {}
        for raw_id in dict.fromkeys(raw_ids):
            if not raw_id:
                continue
            canonical = await self._bindings.canonical_person(raw_id)
            if canonical is None:
                continue
            person = await self._bindings.person(canonical)
            if person is None or person.lifecycle is not PersonLifecycle.ACTIVE:
                continue
            if await self._bindings.identity_held(canonical) is not False:
                continue
            name = self.safe_text(person.display_name) if person.display_name else None
            if name is None and person.display_name:
                continue
            people[raw_id] = ActivePerson(id=canonical, name=name)
        return people
