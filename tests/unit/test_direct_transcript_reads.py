"""The direct-room read's own rules: what Nora's lines show, and every way it fails closed."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from nora.conversation import DirectScope
from nora.conversation.app.direct_transcript import DirectTranscriptReads
from nora.domain.api import InvalidCursorError, ReadOutcome, encode_cursor
from nora.domain.models import DeliveryStatus, TranscriptRow
from nora.domain.transcript_history import RecordHit, RecordQuery
from nora.testing.managed import FakeBindingStore

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
TS = int(NOW.timestamp() * 1000) - 60_000
SCOPE = DirectScope(unit="u1", rooms=(("signal", "+85200000001"),),
                    aliases=frozenset({"+85200000001"}))
PNG = '[{"sha256": "' + "a" * 64 + '", "media_type": "image/png", "size": 3}]'


def hit(row_id: int, body: str, *, nora: bool = False, media_json: str | None = None,
        status: DeliveryStatus = DeliveryStatus.SENT) -> RecordHit:
    """One line of the direct room as the transcript reader returns it."""
    return RecordHit("signal", "+85200000001", TranscriptRow(
        id=row_id, sender_id="nora" if nora else "+85200000001", sender_name=None,
        ts=TS + row_id, body=body, is_nora=nora, delivery_status=status,
        raw_json=None, person_id=None if nora else "alice", media_json=media_json,
    ))


class FakeTranscriptRows:
    """`context_rows` over fixed hits, newest by `(ts, id)` first, cut at the query's end."""

    def __init__(self, hits: tuple[RecordHit, ...], *, more: bool | None = None,
                 error: Exception | None = None, block: asyncio.Event | None = None) -> None:
        self.hits, self.more, self.error, self.block = hits, more, error, block
        self.calls: list[tuple[RecordQuery, str | None, frozenset[str] | None, bool]] = []

    async def context_rows(self, q: RecordQuery, *, as_of_ms: int, unit: str | None = None,
                           wake_rooms: frozenset[str] | None = None, direct: bool = False):
        self.calls.append((q, unit, wake_rooms, direct))
        if self.block is not None:
            await self.block.wait()
        if self.error is not None:
            raise self.error
        kept = sorted((h for h in self.hits if h.row.ts < q.end_ms),
                      key=lambda h: (h.row.ts, h.row.id), reverse=True)
        more = len(kept) > q.limit if self.more is None else self.more
        return tuple(reversed(kept[:q.limit])), more, frozenset()


def _reads(rows: FakeTranscriptRows, scopes=None, **kw) -> DirectTranscriptReads:
    queue = list(scopes) if scopes is not None else None

    async def _scope(viewer: str) -> DirectScope | None:
        return queue.pop(0) if queue is not None else SCOPE

    return DirectTranscriptReads(scope=_scope, rows=rows, bindings=FakeBindingStore(),
                                 screen=lambda _text: None, clock=lambda: NOW, **kw)


async def test_the_read_asks_noras_own_direct_projection_over_the_whole_scope() -> None:
    rows = FakeTranscriptRows((hit(1, "hello"),))

    await _reads(rows).list_messages("alice")

    q, unit, aliases, direct = rows.calls[0]
    assert (q.rooms, unit, aliases, direct) == (SCOPE.rooms, "u1", SCOPE.aliases, True)


@pytest.mark.parametrize(("status", "shown"), [
    (DeliveryStatus.SENT, True),
    (DeliveryStatus.PENDING, False),
    (DeliveryStatus.UNCERTAIN, False),
    (DeliveryStatus.FAILED, False),
])
async def test_a_nora_line_shows_only_once_delivered(status: DeliveryStatus, shown: bool) -> None:
    rows = FakeTranscriptRows((hit(1, "hello"), hit(2, "reply", nora=True, status=status)))

    read = await _reads(rows).list_messages("alice")

    assert read.payload is not None
    assert [m.text for m in read.payload.items] == (["reply", "hello"] if shown else ["hello"])


async def test_a_line_with_only_an_attachment_carries_its_key() -> None:
    read = await _reads(FakeTranscriptRows((hit(1, "", media_json=PNG),))).list_messages("alice")

    assert read.payload is not None
    [line] = read.payload.items
    assert line.text is None and [a.key for a in line.attachments] == ["a" * 64]


async def test_a_scope_that_changes_during_the_read_is_unavailable() -> None:
    moved = DirectScope(unit="u1", rooms=(("signal", "+85200000009"),),
                        aliases=frozenset({"+85200000009"}))

    read = await _reads(FakeTranscriptRows((hit(1, "hello"),)),
                        scopes=[SCOPE, moved]).list_messages("alice")

    assert read.outcome is ReadOutcome.UNAVAILABLE


async def test_a_walk_that_cannot_advance_is_unavailable_not_an_empty_page() -> None:
    read = await _reads(FakeTranscriptRows((), more=True)).list_messages("alice")

    assert read.outcome is ReadOutcome.UNAVAILABLE


async def test_a_reader_error_is_unavailable() -> None:
    rows = FakeTranscriptRows((), error=ConnectionError("database down"))

    read = await _reads(rows).list_messages("alice")

    assert read.outcome is ReadOutcome.UNAVAILABLE and not read.complete


async def test_a_read_past_its_timeout_is_unavailable() -> None:
    rows = FakeTranscriptRows((hit(1, "hello"),), block=asyncio.Event())

    read = await _reads(rows, read_timeout=0.01).list_messages("alice")

    assert read.outcome is ReadOutcome.UNAVAILABLE


@pytest.mark.parametrize("payload", [
    {"v": 1, "s": TS, "t": TS, "id": 3},
    {"v": 1, "t": TS, "id": 0},
    {"v": 2, "t": TS, "id": 3},
    {"v": 1, "t": "now", "id": 3},
])
async def test_a_cursor_naming_anything_but_a_place_is_refused(payload: dict) -> None:
    with pytest.raises(InvalidCursorError):
        await _reads(FakeTranscriptRows(())).list_messages("alice", cursor=encode_cursor(payload))


async def test_a_cursor_from_this_read_round_trips() -> None:
    rows = FakeTranscriptRows(tuple(hit(n, f"line {n}") for n in range(1, 4)))
    reads = _reads(rows)

    first = await reads.list_messages("alice", limit=2)
    assert first.payload is not None and first.payload.next_cursor is not None
    rest = await reads.list_messages("alice", cursor=first.payload.next_cursor, limit=2)

    assert rest.payload is not None
    assert [m.text for m in rest.payload.items] == ["line 1"]
