"""The direct-line read's own rules: one access question, the owners it reads by, what Nora's
lines show, when the answer says it is incomplete, and every way it fails closed."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from nora.conversation.app.direct_transcript import DirectTranscriptReads
from nora.domain.api import InvalidCursorError, ReadOutcome, encode_cursor
from nora.domain.managed import CheckResult, Verdict
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import DeliveryStatus, TranscriptRow
from nora.domain.transcript_history import RecordHit

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
TS = int(NOW.timestamp() * 1000) - 60_000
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
    """`direct_rows` over fixed hits, newest by `(ts, id)` first, cut at the query's end."""

    def __init__(self, hits: tuple[RecordHit, ...], *, more: bool | None = None,
                 unowned: bool = False, error: Exception | None = None,
                 block: asyncio.Event | None = None) -> None:
        self.hits, self.more, self.unowned = hits, more, unowned
        self.error, self.block = error, block
        self.owners: list[frozenset[str]] = []
        self.portal: list[bool] = []

    async def direct_rows(self, owners: frozenset[str], *, portal: bool, end_ms: int,
                          as_of_ms: int, limit: int):
        self.owners.append(owners)
        self.portal.append(portal)
        if self.block is not None:
            await self.block.wait()
        if self.error is not None:
            raise self.error
        kept = sorted((h for h in self.hits if h.row.ts < end_ms),
                      key=lambda h: (h.row.ts, h.row.id), reverse=True)
        more = len(kept) > limit if self.more is None else self.more
        return tuple(reversed(kept[:limit])), more, self.unowned


class FakeDirectAccess:
    """Answers `direct` with the next queued verdict (the last one repeats)."""

    def __init__(self, *verdicts: Verdict, former: tuple[str, ...] = (),
                 error: Exception | None = None) -> None:
        self.verdicts = list(verdicts or (Verdict.ALLOWED,))
        self.former, self.error = former, error
        self.asked: list[tuple[Scope, str, str]] = []

    async def check(self, *, scope: Scope, person_id: str, permit: str) -> CheckResult:
        self.asked.append((scope, person_id, permit))
        if self.error is not None:
            raise self.error
        verdict = self.verdicts.pop(0) if len(self.verdicts) > 1 else self.verdicts[0]
        return CheckResult(verdict)

    async def former_persons(self, person_id: str) -> tuple[str, ...]:
        return self.former


def _reads(rows: FakeTranscriptRows, access: FakeDirectAccess | None = None,
           primary: str | None = "u1", **kw) -> DirectTranscriptReads:
    return DirectTranscriptReads(
        access=access or FakeDirectAccess(), primary_unit=lambda: primary, rows=rows,
        screen=lambda _text: None, clock=lambda: NOW, **kw,
    )


async def test_the_read_asks_direct_on_the_primary_unit_and_reads_by_every_id_of_the_viewer():
    rows, access = FakeTranscriptRows((hit(1, "hello"),)), FakeDirectAccess(former=("old",))

    read = await _reads(rows, access).list_messages("alice", room="accounts")

    assert read.outcome is ReadOutcome.OK
    assert rows.owners == [frozenset({"alice", "old"})]
    assert access.asked == [(Scope(ScopeKind.UNIT, "u1"), "alice", "direct")] * 2


@pytest.mark.parametrize("verdicts", [
    (Verdict.DENIED,), (Verdict.ALLOWED, Verdict.DENIED),
], ids=["denied", "lost-before-release"])
async def test_without_direct_nothing_is_shown(verdicts) -> None:
    read = await _reads(FakeTranscriptRows((hit(1, "hello"),)),
                        FakeDirectAccess(*verdicts)).list_messages("alice", room="accounts")

    assert read.outcome is ReadOutcome.NOTHING_FOUND and read.payload is None


async def test_without_a_primary_unit_nothing_is_shown() -> None:
    read = await _reads(FakeTranscriptRows((hit(1, "hello"),)), primary=None).list_messages(
        "a", room="accounts")

    assert read.outcome is ReadOutcome.NOTHING_FOUND


@pytest.mark.parametrize("access", [
    FakeDirectAccess(Verdict.UNAVAILABLE),
    FakeDirectAccess(Verdict.UNKNOWN_SCOPE),
    FakeDirectAccess(Verdict.ALLOWED, Verdict.UNAVAILABLE),
    FakeDirectAccess(error=ConnectionError("access store down")),
], ids=["unavailable", "unknown-scope", "unavailable-before-release", "raises"])
async def test_access_that_cannot_be_read_is_unavailable(access) -> None:
    read = await _reads(FakeTranscriptRows((hit(1, "hello"),)), access).list_messages(
        "alice", room="accounts")

    assert read.outcome is ReadOutcome.UNAVAILABLE and read.payload is None


@pytest.mark.parametrize("hits", [(), (hit(1, "hello"),)], ids=["only-line", "beside-others"])
async def test_an_unowned_line_of_the_viewers_makes_the_answer_incomplete(hits) -> None:
    read = await _reads(FakeTranscriptRows(hits, unowned=True)).list_messages(
        "alice", room="accounts")

    assert read.outcome is ReadOutcome.OK and read.complete is False
    assert read.payload is not None and read.payload.complete
    assert [m.text for m in read.payload.items] == [h.row.body for h in hits]


@pytest.mark.parametrize(("status", "shown"), [
    (DeliveryStatus.SENT, True),
    (DeliveryStatus.PENDING, False),
    (DeliveryStatus.UNCERTAIN, False),
    (DeliveryStatus.FAILED, False),
])
async def test_a_nora_line_shows_only_once_delivered(status: DeliveryStatus, shown: bool) -> None:
    rows = FakeTranscriptRows((hit(1, "hello"), hit(2, "reply", nora=True, status=status)))

    read = await _reads(rows).list_messages("alice", room="accounts")

    assert read.payload is not None
    assert [m.text for m in read.payload.items] == (["reply", "hello"] if shown else ["hello"])


async def test_a_line_with_only_an_attachment_carries_its_key() -> None:
    read = await _reads(FakeTranscriptRows((hit(1, "", media_json=PNG),))).list_messages(
        "alice", room="accounts")

    assert read.payload is not None
    [line] = read.payload.items
    assert line.text is None and [a.key for a in line.attachments] == ["a" * 64]


async def test_a_walk_that_cannot_advance_is_unavailable_not_an_empty_page() -> None:
    read = await _reads(FakeTranscriptRows((), more=True)).list_messages("alice", room="accounts")

    assert read.outcome is ReadOutcome.UNAVAILABLE


async def test_a_reader_error_is_unavailable() -> None:
    rows = FakeTranscriptRows((), error=ConnectionError("database down"))

    read = await _reads(rows).list_messages("alice", room="accounts")

    assert read.outcome is ReadOutcome.UNAVAILABLE and not read.complete


async def test_a_failed_read_logs_no_person_address_or_text(caplog) -> None:
    rows = FakeTranscriptRows((hit(1, "private words"),), error=ConnectionError("+85200000001"))
    caplog.set_level("DEBUG")

    await _reads(rows, FakeDirectAccess(former=("old-id",))).list_messages("alice", room="accounts")

    logged = " ".join(r.getMessage() for r in caplog.records)
    assert logged and not any(
        secret in logged for secret in ("alice", "old-id", "+85200000001", "private words"))


async def test_a_read_past_its_timeout_is_unavailable() -> None:
    rows = FakeTranscriptRows((hit(1, "hello"),), block=asyncio.Event())

    read = await _reads(rows, read_timeout=0.01).list_messages("alice", room="accounts")

    assert read.outcome is ReadOutcome.UNAVAILABLE


@pytest.mark.parametrize("payload", [
    {"v": 1, "s": TS, "t": TS, "id": 3},
    {"v": 1, "t": TS, "id": 0},
    {"v": 2, "t": TS, "id": 3},
    {"v": 1, "t": "now", "id": 3},
])
async def test_a_cursor_naming_anything_but_a_place_is_refused(payload: dict) -> None:
    with pytest.raises(InvalidCursorError):
        await _reads(FakeTranscriptRows(())).list_messages(
            "alice", room="accounts", cursor=encode_cursor(payload))


async def test_a_cursor_from_this_read_round_trips() -> None:
    rows = FakeTranscriptRows(tuple(hit(n, f"line {n}") for n in range(1, 4)))
    reads = _reads(rows)

    first = await reads.list_messages("alice", room="accounts", limit=2)
    assert first.payload is not None and first.payload.next_cursor is not None
    rest = await reads.list_messages(
        "alice", room="accounts", cursor=first.payload.next_cursor, limit=2)

    assert rest.payload is not None
    assert [m.text for m in rest.payload.items] == ["line 1"]


@pytest.mark.parametrize(("room", "portal"), [("portal", True), ("accounts", False)])
async def test_the_read_asks_for_the_room_that_was_named(room, portal: bool) -> None:
    rows = FakeTranscriptRows((hit(1, "hello"),))
    await _reads(rows).list_messages("alice", room=room)
    assert rows.portal == [portal]
