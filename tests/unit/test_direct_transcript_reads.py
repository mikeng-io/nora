"""The direct-line read's own rules: one access question, the owners it reads by, what Nora's
lines show, when the answer says it is incomplete, and every way it fails closed."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from nora.conversation.app.asked_about import about_names, about_reader
from nora.conversation.app.direct_transcript import DirectTranscriptReads, ShownAbout
from nora.conversation.domain.direct_transcript import OwedTurn, ShownAnswer
from nora.conversation.domain.line_files import decode_file_key
from nora.domain.api import InvalidCursorError, ReadOutcome, encode_cursor
from nora.domain.asked_about import AboutReference
from nora.domain.lineage import PORTAL
from nora.domain.managed import CheckResult, Verdict
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import DeliveryStatus, TranscriptRow
from nora.domain.spoken import spoken_envelope
from nora.domain.transcript_history import RecordHit
from tests.fakes import SkippedTime

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
ROW_ABOUT = AboutReference("row", "claim:1")
TS = int(NOW.timestamp() * 1000) - 60_000
PNG = '[{"sha256": "' + "a" * 64 + '", "media_type": "image/png", "size": 3}]'


def line_of(row_id: int) -> str:
    return f"{row_id:064x}"


def hit(row_id: int, body: str, *, nora: bool = False, media_json: str | None = None,
        status: DeliveryStatus = DeliveryStatus.SENT) -> RecordHit:
    """One line of the direct room as the transcript reader returns it."""
    return RecordHit("signal", "+85200000001", TranscriptRow(
        id=row_id, sender_id="nora" if nora else "+85200000001", sender_name=None,
        ts=TS + row_id, body=body, is_nora=nora, delivery_status=status,
        raw_json=None, person_id=None if nora else "alice", media_json=media_json,
    ), graph_id=f"item:{line_of(row_id)}")


class FakeTranscriptRows:
    """`direct_rows` over fixed hits, newest by `(ts, id)` first, cut at the query's end."""

    def __init__(self, hits: tuple[RecordHit, ...], *, more: bool | None = None,
                 unowned: bool = False, error: Exception | None = None,
                 block: asyncio.Event | None = None) -> None:
        self.hits, self.more, self.unowned = hits, more, unowned
        self.error, self.block = error, block
        self.owners: list[frozenset[str]] = []
        self.portal: list[bool] = []
        self.turns_asked: list[tuple[frozenset[int], int]] = []

    async def turn_lines(self, owners: frozenset[str], turns: frozenset[int], *, since_ms: int):
        self.turns_asked.append((turns, since_ms))
        return tuple(h for h in self.hits if h.row.is_nora and h.row.ts >= since_ms
                     and any(f'"turn:{turn}:' in (h.row.raw_json or "") for turn in turns))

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
        screen=lambda text: "held" if "screened" in text else None, clock=lambda: NOW, **kw,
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
    assert read.payload is not None and read.payload.complete is False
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


async def test_a_line_with_only_a_file_carries_a_key_that_names_the_line() -> None:
    read = await _reads(FakeTranscriptRows((hit(1, "", media_json=PNG),))).list_messages(
        "alice", room="accounts")

    assert read.payload is not None
    [line] = read.payload.items
    [file] = line.attachments
    assert line.text is None and decode_file_key(file.key) == (line_of(1), 1, "a" * 64)
    assert decode_file_key("a" * 64) is None


async def test_a_files_id_is_the_one_every_list_of_files_gives_it_and_never_a_number() -> None:
    read = await _reads(FakeTranscriptRows((hit(1, "", media_json=PNG),))).list_messages(
        "alice", room="accounts")

    assert read.payload is not None
    assert read.payload.items[0].attachments[0].id == encode_cursor(
        {"v": 1, "a": line_of(1), "n": 1})
    assert decode_file_key(encode_cursor({"v": 1, "l": 1, "n": 1, "h": "a" * 64})) is None


async def test_a_file_whose_line_is_registered_nowhere_makes_the_page_incomplete() -> None:
    held = dataclasses.replace(hit(1, "hello", media_json=PNG), graph_id=None)
    read = await _reads(FakeTranscriptRows((held,))).list_messages("alice", room="accounts")

    assert read.payload is not None and (read.complete, read.payload.complete) == (False, False)
    assert [(m.text, m.attachments) for m in read.payload.items] == [("hello", ())]


@pytest.mark.parametrize(("media_type", "body", "kind"), [
    ("audio/aac", f"[voice note {'a' * 6}]", "voice"), ("audio/x-m4a", "", "audio"),
    ("video/quicktime", "", "video"), ("text/html", "", "file"),
])
async def test_what_a_phone_records_is_listed_as_what_it_is(
    media_type: str, body: str, kind: str,
) -> None:
    sent = hit(1, body, media_json=PNG.replace("image/png", media_type))
    read = await _reads(FakeTranscriptRows((sent,))).list_messages("alice", room="accounts")

    assert read.payload is not None
    assert read.payload.items[0].attachments[0].kind == kind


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


# --- where a portal line's answer stands ----------------------------------------


def portal_hit(row_id: int, *, nora: bool = False, handle: str | None = None,
               fulfils: bool | None = None, body: str | None = None,
               deleted: bool = False) -> RecordHit:
    """A line of the portal room: the person's, or hers under a turn's `handle`."""
    raw = {} if handle is None else {"message_id": handle}
    if fulfils is not None:
        raw["fulfils"] = fulfils
    return RecordHit(PORTAL, "alice", TranscriptRow(
        id=row_id, sender_id="nora" if nora else "alice", sender_name=None, ts=TS + row_id,
        body=body or f"line {row_id}", is_nora=nora, delivery_status=DeliveryStatus.SENT,
        raw_json=json.dumps(raw), person_id=None if nora else "alice",
    ), deleted=deleted)


class FakeOwedTurns:
    """`newest` over fixed turns by line id; records what it was asked."""

    def __init__(self, turns: dict[int, OwedTurn] | None = None) -> None:
        self.turns = turns or {}
        self.asked: list[tuple[frozenset[str], frozenset[int]]] = []

    async def newest(self, owners: frozenset[str], line_ids: frozenset[int]):
        self.asked.append((owners, line_ids))
        return {row_id: turn for row_id, turn in self.turns.items() if row_id in line_ids}


async def _answers(*hits: RecordHit, turns: FakeOwedTurns | None, room="portal", **kw):
    read = await _reads(FakeTranscriptRows(hits), FakeDirectAccess(former=("old",)),
                        turns=turns).list_messages("alice", room=room, **kw)
    assert read.payload is not None
    return read, {int(m.id): m.answer and m.answer.state for m in read.payload.items}


async def test_without_a_turn_reader_the_persons_portal_lines_are_unknown_and_the_page_partial():
    read, answers = await _answers(portal_hit(1), portal_hit(2, nora=True), turns=None)

    assert read.outcome is ReadOutcome.OK and answers == {1: "unknown", 2: None}
    assert read.complete is False and read.failed_sources == ("graph.messages.answers",)


async def test_her_lines_and_account_lines_have_no_answer_and_ask_nothing() -> None:
    turns = FakeOwedTurns()

    _, portal = await _answers(portal_hit(2, nora=True, handle="turn:9:0"), turns=turns)
    read, accounts = await _answers(hit(3, "hello"), hit(4, "reply", nora=True), turns=turns,
                                    room="accounts")

    assert portal == {2: None} and accounts == {3: None, 4: None}
    assert turns.asked == [] and read.complete


async def test_the_turns_are_asked_once_by_every_id_of_the_person_for_their_lines_only() -> None:
    turns = FakeOwedTurns()

    await _answers(portal_hit(1), portal_hit(2, nora=True), portal_hit(3), turns=turns)

    assert turns.asked == [(frozenset({"alice", "old"}), frozenset({1, 3}))]


@pytest.mark.parametrize(("turn", "hers", "state"), [
    (OwedTurn(7, working=False, ended=False), (), "waiting"),
    (OwedTurn(7, working=True, ended=False), (), "working"),
    (OwedTurn(7, working=False, ended=True), (portal_hit(2, nora=True, handle="turn:7:0"),),
     "answered"),
    (OwedTurn(7, working=False, ended=True),
     (portal_hit(2, nora=True, handle="turn:7:0", fulfils=False),), "ended"),
    (OwedTurn(7, working=False, ended=True), (portal_hit(2, nora=True, handle="turn:8:0"),),
     "ended"),
    (OwedTurn(7, working=False, ended=True),
     (portal_hit(2, nora=True, handle="turn:7:0", deleted=True),), "ended"),
    (OwedTurn(7, working=False, ended=True),
     (portal_hit(2, nora=True, handle="turn:7:0", body="screened words"),), "ended"),
    (None, (), "unknown"),
], ids=["waiting", "working", "answered", "heads-up", "another-turns-line", "deleted-line",
        "screened-line", "no-turn"])
async def test_a_portal_lines_answer_follows_its_newest_turn_and_her_lines(turn, hers, state):
    turns = FakeOwedTurns({} if turn is None else {1: turn})

    _, answers = await _answers(portal_hit(1), *hers, turns=turns)

    assert answers[1] == state


async def test_only_an_answer_she_works_on_has_a_step() -> None:
    lines = {1: OwedTurn(7, working=True, ended=False, step="looking"),
             2: OwedTurn(8, working=False, ended=False, step="looking"),
             3: OwedTurn(9, working=False, ended=True, step="writing")}
    read = await _reads(FakeTranscriptRows(tuple(map(portal_hit, lines))),
                        turns=FakeOwedTurns(lines)).list_messages("alice", room="portal")

    assert read.payload is not None and {m.id: m.answer for m in read.payload.items} == {
        "1": ShownAnswer("working", "looking"), "2": ShownAnswer("waiting"),
        "3": ShownAnswer("ended")}


async def test_a_line_of_a_call_is_marked_and_owed_an_answer_only_for_a_request() -> None:
    aloud = [replace(line, row=replace(line.row, raw_json=json.dumps(
        spoken_envelope("c", n, camera=camera)))) for n, (line, camera) in enumerate(
            ((portal_hit(1), True), (portal_hit(2), None)), start=1)]
    read, answers = await _answers(
        *aloud, portal_hit(3), turns=FakeOwedTurns({2: OwedTurn(7, working=True, ended=False)}))

    assert answers == {1: None, 2: "working", 3: "unknown"}
    assert read.payload is not None
    assert {int(m.id): m.spoken for m in read.payload.items} == {1: "open", 2: "open", 3: None}
    assert {int(m.id): m.camera for m in read.payload.items} == {1: True, 2: None, 3: None}


async def test_an_answer_past_the_page_is_found_and_no_cursor_changes_a_state() -> None:
    """The state is read from her lines of the turn, wherever they lie, so neither a page's edge nor
    a cursor a caller makes up tells when a turn ended."""
    turns = FakeOwedTurns({1: OwedTurn(7, working=False, ended=True),
                           2: OwedTurn(8, working=False, ended=True)})
    rows = FakeTranscriptRows((portal_hit(1), portal_hit(2), portal_hit(9, nora=True,
                                                                       handle="turn:7:0")))
    reads = _reads(rows, turns=turns)

    seen = []
    for offset in range(3, 12):
        cursor = encode_cursor({"v": 1, "t": TS + offset, "id": 1})
        read = await reads.list_messages("alice", room="portal", cursor=cursor)
        assert read.payload is not None
        seen.append({m.id: m.answer.state for m in read.payload.items if m.said_by == "person"})

    assert seen == [{"1": "answered", "2": "ended"}] * 9
    # A line of hers is looked for from the oldest line asked about, a minute of clocks apart.
    assert set(rows.turns_asked) == {(frozenset({7, 8}), TS + 1 - 60_000)}


@pytest.mark.parametrize("handle", ["turn:7:0", "turn:²:0"], ids=["fails", "malformed"])
async def test_her_lines_that_cannot_be_read_leave_the_answers_unknown(handle: str) -> None:
    class Rows(FakeTranscriptRows):
        async def turn_lines(self, owners, turns, *, since_ms):
            if handle == "turn:7:0":
                raise RuntimeError("no such read")
            return (portal_hit(2, nora=True, handle=handle),)

    read = await _reads(Rows((portal_hit(1),)), turns=FakeOwedTurns(
        {1: OwedTurn(7, working=False, ended=True)})).list_messages("alice", room="portal")

    assert read.outcome is ReadOutcome.OK and read.payload is not None
    assert [m.answer for m in read.payload.items] == [ShownAnswer("unknown")]
    assert read.complete is False and read.failed_sources == ("graph.messages.answers",)


async def test_no_line_of_hers_is_asked_for_while_no_turn_has_ended() -> None:
    rows = FakeTranscriptRows((portal_hit(1),))
    reads = _reads(rows, turns=FakeOwedTurns({1: OwedTurn(7, working=True, ended=False)}))

    await reads.list_messages("alice", room="portal")

    assert rows.turns_asked == []



def about_hit(row_id: int, kind: str, key: str, *, nora: bool = False) -> RecordHit:
    held = portal_hit(row_id, nora=nora)
    return replace(held, row=replace(held.row, raw_json=json.dumps(
        {"digest": "d", "about": {"kind": kind, "id": key}})))


async def _abouts(names, *hits: RecordHit, **kw):
    read = await _reads(FakeTranscriptRows(hits), turns=FakeOwedTurns(), about_names=names,
                        **kw).list_messages("alice", room="portal")
    assert read.payload is not None
    return read, {int(m.id): m.about for m in read.payload.items}


async def test_the_names_of_a_page_are_asked_once_for_the_viewer_and_a_missing_one_is_null():
    asked = []

    async def names(viewer, about):
        asked.append((viewer, about))
        return {ROW_ABOUT: "Fixture supper"}

    read, about = await _abouts(
        names, about_hit(1, "row", "claim:1"), about_hit(2, "thread", "t"), portal_hit(3),
        about_hit(4, "row", "claim:1", nora=True))

    assert asked == [("alice", frozenset({ROW_ABOUT, AboutReference("thread", "t")}))]
    assert about == {1: ShownAbout("row", "claim:1", "Fixture supper"),
                     2: ShownAbout("thread", "t", None), 3: None, 4: None}
    assert read.complete and read.failed_sources == ()


async def _fails(_viewer, _about):
    raise ConnectionError("alice claim:1")


async def _hangs(_viewer, _about):
    await asyncio.Event().wait()


@pytest.mark.parametrize("names", [None, _fails, _hangs])
async def test_names_that_cannot_be_read_leave_the_lines_and_make_the_page_partial(names, caplog):
    with SkippedTime():
        read, about = await _abouts(names, about_hit(1, "row", "claim:1"), read_timeout=1.0)

    assert read.outcome is ReadOutcome.OK and about == {1: ShownAbout("row", "claim:1", None)}
    assert not read.complete and read.failed_sources == ("graph.messages.about",)
    assert "claim:1" not in caplog.text and "alice" not in caplog.text


async def test_a_page_about_nothing_asks_for_no_name():
    read, about = await _abouts(_fails, portal_hit(1))

    assert read.complete and about == {1: None}


@pytest.mark.parametrize("hangs", [False, True])
async def test_one_kind_that_cannot_be_read_costs_only_its_own_names(hangs):
    async def rows(_viewer, about, _room=None):
        return dict.fromkeys(about, "Tea")

    async def places(*_):
        if hangs:
            await asyncio.Event().wait()
        raise ConnectionError("away")

    names = about_names({"row": rows, "place": places}, seconds=0.05)
    read, about = await _abouts(
        names, about_hit(1, "row", "claim:1"), about_hit(2, "place", "place:1"))

    assert {n: shown.name for n, shown in about.items()} == {1: "Tea", 2: None}
    assert not read.complete and read.failed_sources == ("graph.messages.about",)


async def test_a_kind_with_no_owner_wired_fails():
    with pytest.raises(LookupError):
        await about_names({})("alice", frozenset({ROW_ABOUT}))
    with pytest.raises(LookupError):
        await about_reader({})("alice", "alice", ROW_ABOUT)
