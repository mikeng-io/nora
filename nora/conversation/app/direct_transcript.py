"""Read use case for `GET /v1/graph/messages`: the signed-in person's direct line with Nora."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from nora.agent.egress import has_position, mask_coordinates
from nora.conversation.domain.direct_transcript import (
    DirectAccess,
    DirectRoomName,
    OwedTurn,
    OwedTurns,
    ShownAnswer,
    TranscriptRows,
)
from nora.conversation.domain.line_files import (
    FileKind,
    encode_file_key,
    file_id,
    kinds_of,
    line_digest,
    shown_type,
)
from nora.conversation.domain.portal_message import (
    answered_turn,
    files_kept,
    read_envelope,
    said_with_files,
)
from nora.documents.drawn import as_drawn
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    InvalidCursorError,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.domain.asked_about import (
    AboutKind,
    AboutNames,
    AboutNamesPartlyReadError,
    AboutReference,
    read_about,
)
from nora.domain.cards import Card, card_lines, card_texts, read_card
from nora.domain.lineage import PORTAL
from nora.domain.managed import Verdict
from nora.domain.management import Scope as AccessScope
from nora.domain.management import ScopeKind as AccessScopeKind
from nora.domain.media import MediaBlob, blobs_from_media_json, without_media_markers
from nora.domain.models import DeliveryStatus
from nora.domain.prompt import contains_source_span
from nora.domain.spoken import SpokenState, camera_on, spoken_state
from nora.domain.transcript_history import RecordHit
from nora.domain.values import now_utc

log = logging.getLogger("nora.conversation.direct_transcript")

DEFAULT_READ_TIMEOUT_SECONDS = 5.0

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "graph.messages"
_ANSWERS = "graph.messages.answers"
_ABOUT = "graph.messages.about"
_ORDER = "sent_at desc,id"
_MAX_MS = 2**62
#: How far the clocks of the processes that write a room's lines may differ.
_CLOCK_SLACK_MS = 60_000

TextScreen = Callable[[str], str | None]


@dataclass(frozen=True)
class Attachment:
    """A file held for a line: the key its bytes are read by, never the bytes, and what is shown
    of it. The name is as its sender gave it, None when it has none that may be shown."""

    id: str
    key: str
    sha256: str
    media_type: str
    kind: FileKind
    name: str | None
    size: int
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class ShownReply:
    """The line a person's portal line answers, by id, and the part it kept while that line is
    still shown and still says it."""

    message_id: str
    part: str | None


@dataclass(frozen=True)
class ShownAbout:
    """What a person's portal line was asked about, as sent, and what it is called now; no name
    when that cannot be told."""

    kind: AboutKind
    id: str
    name: str | None


@dataclass(frozen=True)
class ShownMessage:
    """One line of the viewer's direct room, shaped for release on Nora's v1 API."""

    id: str
    text: str | None
    said_at: datetime
    said_by: Literal["nora", "person"]
    platform: str
    attachments: tuple[Attachment, ...]
    reply_to: ShownReply | None = None
    #: On the person's own portal lines; None on every other line.
    answer: ShownAnswer | None = None
    about: ShownAbout | None = None
    #: On a portal line of hers that carries one.
    card: Card | None = None
    #: On a line of a live call.
    spoken: SpokenState | None = None
    #: Whether the camera was on while it was said; None where that is not known.
    camera: bool | None = None


def shown_text(hit: RecordHit, screen: TextScreen) -> str | None:
    """What the API shows of a line's text: "" for none, None when the line is not shown."""
    row = hit.row
    # Nora's line is shown once it was delivered; a pending or uncertain send is not yet said.
    if hit.deleted or (row.is_nora and row.delivery_status is not DeliveryStatus.SENT):
        return None
    # A file is shown as a file, not by the mark the record keeps of it among the words.
    said = said_with_files(row.raw_json) if hit.platform == PORTAL else None
    body = without_media_markers(row.body, (
        blob.sha256 for blob in blobs_from_media_json(row.media_json))) if said is None else said
    text = mask_coordinates(body) if body else ""
    return None if text and screen(text) else text


def _files(hit: RecordHit) -> tuple[MediaBlob, ...]:
    # A person's portal line keeps them as they were sent; what Nora has of them may be a copy.
    kept = files_kept(hit.row.raw_json) if hit.platform == PORTAL else None
    return blobs_from_media_json(hit.row.media_json) if kept is None else kept


def _unnamed(hit: RecordHit) -> bool:
    """Whether a line has files that cannot be listed, because it is registered nowhere."""
    return line_digest(hit.graph_id) is None and bool(_files(hit))


def shown_files(hit: RecordHit, screen: TextScreen) -> tuple[Attachment, ...]:
    """What the API shows of a shown line's files, in the order they were sent."""
    row, line, files = hit.row, line_digest(hit.graph_id), _files(hit)
    if line is None:
        return ()
    kinds = kinds_of(row.body or "")
    return tuple(
        Attachment(
            id=file_id(line, position), key=encode_file_key(line, position, blob.sha256),
            sha256=blob.sha256, media_type=shown_type(blob.media_type),
            kind=kinds(blob), size=blob.size, width=blob.width, height=blob.height,
            name=None if not blob.filename or screen(blob.filename)
            else mask_coordinates(blob.filename),
        )
        for position, blob in enumerate(files, start=1)
    )


def shown_card(hit: RecordHit, screen: TextScreen) -> Card | None:
    """The card of a portal line of hers whose words are shown, unless the screen stops it or it
    names a position: a number on a chart has no words to withhold it with."""
    if hit.platform != PORTAL or not hit.row.is_nora or not shown_text(hit, screen):
        return None
    card = read_card(hit.row.raw_json)
    if card is None:
        return None
    said, lines = card_texts(card.spec), card_lines(card.spec)
    for text in dict.fromkeys((said, as_drawn(said))):
        kind = screen(text)
        if kind == "coordinate":  # numbers of two lines beside each other; positions follow below
            kind = screen(mask_coordinates(text))
        if kind:
            return None
    return None if has_position((lines, as_drawn(lines))) else card


def shown_cards(hits: Iterable[RecordHit], screen: TextScreen) -> dict[int, Card]:
    """The cards of the lines that show one, by line."""
    return {hit.row.id: card for hit in hits
            if '"card"' in (hit.row.raw_json or "") and (card := shown_card(hit, screen))}


def _kept(part: str | None, said: str | None) -> str | None:
    """`part` while the line is shown and still says it, else None."""
    return part if part is not None and said and contains_source_span(part, said) else None


def _answer(turn: OwedTurn | None, answering: frozenset[int]) -> ShownAnswer:
    """Where a line's answer stands, by its newest turn and the turns her shown lines answer."""
    if turn is None:
        return ShownAnswer("unknown")
    if not turn.ended:
        return ShownAnswer("working", turn.step) if turn.working else ShownAnswer(
            "waiting", waits_for="model" if turn.lacks_model else None)
    return ShownAnswer("answered" if turn.id in answering else "ended")


@dataclass(frozen=True)
class _Place:
    ts: int
    row_id: int


class _NotVisible(Exception):  # noqa: N818 — becomes the `nothing_found` answer
    """The viewer is not allowed `direct`, or lost it during the read."""


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """Access could not be decided, or the walk cannot advance."""


def _ms(raw: object) -> int:
    if type(raw) is not int or not -_MAX_MS <= raw <= _MAX_MS:
        raise InvalidCursorError("invalid message cursor")
    return raw


def encode_message_cursor(place: _Place) -> str:
    """Encode a place in the walk: the last row read, by time and id."""
    return encode_cursor({"v": 1, "t": place.ts, "id": place.row_id})


def decode_message_cursor(token: str) -> _Place:
    """Decode an opaque message cursor into its place in a walk or raise."""
    data = decode_cursor(token)
    if set(data) != {"v", "t", "id"} or type(data["v"]) is not int or data["v"] != 1:
        raise InvalidCursorError("invalid message cursor")
    place = _Place(ts=_ms(data["t"]), row_id=_ms(data["id"]))
    if place.row_id < 1:
        raise InvalidCursorError("invalid message cursor")
    return place


class DirectTranscriptReads:
    """Page one of a person's two direct rooms, newest first: their portal room, or every account
    of theirs as one transcript.
    A line is theirs when they held its address as it was written; nothing else is asked."""

    def __init__(
        self,
        *,
        access: DirectAccess,
        primary_unit: Callable[[], str | None],
        rows: TranscriptRows,
        screen: TextScreen,
        turns: OwedTurns | None = None,
        about_names: AboutNames | None = None,
        clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        if read_timeout <= 0:
            raise ValueError("read_timeout must be positive")
        self._access = access
        self._primary_unit = primary_unit
        self._rows = rows
        self._screen = screen
        self._turns = turns
        self._about_names = about_names
        self._clock = clock
        self._read_timeout = read_timeout

    async def _allowed(self, viewer: str) -> None:
        unit = self._primary_unit()
        if unit is None:
            raise _NotVisible
        result = await self._access.check(
            scope=AccessScope(AccessScopeKind.UNIT, unit), person_id=viewer, permit="direct",
        )
        # Only an allow or a deny decides; anything else is an access question left open.
        if result.verdict is Verdict.DENIED:
            raise _NotVisible
        if result.verdict is not Verdict.ALLOWED:
            raise _Unsettled

    def _shown(self, hit: RecordHit, replies: dict[int, ShownReply],
               answers: Mapping[int, ShownAnswer], about: Mapping[int, ShownAbout],
               cards: Mapping[int, Card]) -> ShownMessage | None:
        row = hit.row
        if (text := shown_text(hit, self._screen)) is None:
            return None
        attachments = shown_files(hit, self._screen)
        if not text and not attachments:
            return None
        return ShownMessage(
            id=str(row.id),
            text=text or None,
            said_at=datetime.fromtimestamp(row.ts / 1000, tz=UTC),
            said_by="nora" if row.is_nora else "person",
            platform=hit.platform,
            attachments=attachments,
            reply_to=replies.get(row.id),
            answer=answers.get(row.id),
            about=about.get(row.id),
            card=cards.get(row.id),
            spoken=spoken_state(row.raw_json) if hit.platform == PORTAL else None,
            camera=camera_on(row.raw_json) if hit.platform == PORTAL else None,
        )

    async def _replies(
        self, owners: frozenset[str], hits: list[RecordHit], as_of: int,
    ) -> dict[int, ShownReply]:
        """The person's portal lines' references; one read by ids, only when a part was kept."""
        refs = {h.row.id: ref for h in hits if h.platform == PORTAL and not h.row.is_nora
                and (ref := read_envelope(h.row.raw_json)[1]) is not None}
        parted = frozenset(ref.row_id for ref in refs.values() if ref.part is not None)
        lines = {h.row.id: shown_text(h, self._screen)
                 for h in (await self._rows.direct_lines(owners, parted, as_of_ms=as_of)
                           if parted else ())}
        return {row_id: ShownReply(str(ref.row_id), _kept(ref.part, lines.get(ref.row_id)))
                for row_id, ref in refs.items()}

    async def _about(
        self, viewer: str, hits: list[RecordHit],
    ) -> tuple[dict[int, ShownAbout], bool]:
        """What the person's portal lines were asked about, and whether its names were read."""
        refs = {h.row.id: ref for h in hits if h.platform == PORTAL and not h.row.is_nora
                and (ref := read_about(h.row.raw_json)) is not None}
        if not refs:
            return {}, True
        names: Mapping[AboutReference, str] = {}
        read = False
        if self._about_names is not None:
            try:
                # In half the page's time, so that a slow one leaves the lines standing.
                async with asyncio.timeout(self._read_timeout / 2):
                    names = await self._about_names(viewer, frozenset(refs.values()))
                read = True
            except AboutNamesPartlyReadError as exc:
                names = exc.found
                log.warning("%s partly read: error=%s", _ABOUT, type(exc.__cause__).__name__)
            except Exception as exc:  # noqa: BLE001 — the lines stand; never log what was asked
                log.warning("%s read failed: error=%s", _ABOUT, type(exc).__name__)
        shown = {row_id: ShownAbout(ref.kind, ref.id, names.get(ref))
                 for row_id, ref in refs.items()}
        return shown, read

    async def _answers(
        self, owners: frozenset[str], hits: list[RecordHit],
    ) -> tuple[dict[int, ShownAnswer], bool]:
        """The person's portal lines' answers, and whether their turns and her lines were read."""
        said = {h.row.id: h.row.ts for h in hits if h.platform == PORTAL and not h.row.is_nora}
        # What was said in a call was answered there; only a request it made has a turn.
        aloud = {h.row.id for h in hits if spoken_state(h.row.raw_json) is not None}
        mine = frozenset(said)
        if not mine:
            return {}, True
        turns: Mapping[int, OwedTurn] | None = None
        answering: frozenset[int] = frozenset()
        if self._turns is not None:
            try:
                found = await self._turns.newest(owners, mine)
                if ended := {row_id: turn.id for row_id, turn in found.items() if turn.ended}:
                    hers = await self._rows.turn_lines(
                        owners, frozenset(ended.values()),
                        since_ms=min(said[row_id] for row_id in ended) - _CLOCK_SLACK_MS)
                    # A line no longer shown answers nothing: `answered` would tell of it.
                    answering = frozenset(
                        turn for h in hers if (text := shown_text(h, self._screen)) is not None
                        and (text or shown_files(h, self._screen))
                        and (turn := answered_turn(h.row.raw_json)) is not None)
                turns = found
            except Exception as exc:  # noqa: BLE001 — the lines stand; never log whose turns
                log.warning("%s read failed: error=%s", _ANSWERS, type(exc).__name__)
        if turns is None:
            return dict.fromkeys(mine, ShownAnswer("unknown")), False
        return {row_id: _answer(turns.get(row_id), answering)
                for row_id in mine if row_id in turns or row_id not in aloud}, True

    async def list_messages(
        self, viewer: str, *, room: DirectRoomName, cursor: str | None = None,
        limit: int = DEFAULT_PAGE_LIMIT,
    ) -> Read[Page[ShownMessage]]:
        """The next `limit` lines older than `cursor`, each as it is now. The page is incomplete
        while a line of the viewer's has no recorded owner or its files cannot be named, the read
        also while their portal lines' answers, or the names they were asked about, are unread."""
        place = decode_message_cursor(cursor) if cursor is not None else None
        observed_at = self._clock()

        async def _work() -> tuple[Page[ShownMessage], bool, tuple[str, ...]]:
            await self._allowed(viewer)
            owners = frozenset({viewer, *await self._access.former_persons(viewer)})
            as_of = int(observed_at.timestamp() * 1000)
            end = min(place.ts, as_of) + 1 if place else as_of + 1
            # Same-millisecond rows the last page already released come back first; the slack
            # leaves room for them before this page's own rows.
            hits, more, unowned = await self._rows.direct_rows(
                owners, portal=room == "portal",
                end_ms=end, as_of_ms=as_of, limit=limit + MAX_PAGE_LIMIT,
            )
            older = sorted(
                (h for h in hits
                 if place is None or (h.row.ts, h.row.id) < (place.ts, place.row_id)),
                key=lambda h: (h.row.ts, h.row.id), reverse=True,
            )
            taken = older[:limit]
            has_more = more or len(older) > limit
            if has_more and not taken:
                raise _Unsettled
            replies = await self._replies(owners, taken, as_of)
            answers, answered = await self._answers(owners, taken)
            about, named = await self._about(viewer, taken)
            # In a thread: a page of the largest cards takes long enough to hold up the door.
            cards = await asyncio.to_thread(shown_cards, taken, self._screen)
            await self._allowed(viewer)
            last = taken[-1].row if taken else None
            missing = unowned or any(_unnamed(h) for h in taken)
            return Page(
                items=tuple(s for h in taken
                            if (s := self._shown(h, replies, answers, about, cards)) is not None),
                order=_ORDER,
                next_cursor=(encode_message_cursor(_Place(last.ts, last.id))
                             if has_more and last is not None else None),
                complete=not missing,
            ), missing, (*(() if answered else (_ANSWERS,)), *(() if named else (_ABOUT,)))

        try:
            payload, missing, failed = await asyncio.wait_for(
                _work(), timeout=self._read_timeout)
        except _NotVisible:
            return Read(
                outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed_at,
                source=_SOURCE, scope=_SELF_SCOPE,
            )
        except Exception as exc:  # noqa: BLE001 — fail closed; never log viewer, room or text
            log.error("%s read failed: error=%s", _SOURCE, type(exc).__name__)
            return Read(
                outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,), complete=False,
            )
        return Read(
            outcome=ReadOutcome.OK, payload=payload, observed_at=observed_at,
            source=_SOURCE, scope=_SELF_SCOPE, failed_sources=failed,
            complete=not failed and not missing,
        )
