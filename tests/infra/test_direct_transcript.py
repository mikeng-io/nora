"""`graph` `messages` against Postgres: a person's direct lines across their accounts, read by
the owner each line recorded when it was written.

Never another person's line, never a hidden, unsent or undelivered one; a walk stays stable while
a message arrives; an unowned line of the viewer's makes the answer incomplete. Placeholders.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.egress import LOCATION_WITHHELD
from nora.conversation.app.direct_transcript import DirectTranscriptReads
from nora.domain.api import ReadOutcome
from nora.domain.models import DeliveryStatus, EditTarget, NormalizedMessage
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.persons import load_persons
from nora.policy import load_policy

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
T0 = int(NOW.timestamp() * 1000) - 3_600_000

ADA_SIGNAL = ("signal", "+85200000001")
ADA_WA = ("whatsapp", "85200000011@s.whatsapp.net")
ADA_LID = ("whatsapp", "100000000011@lid")
BEN_SIGNAL = ("signal", "+85200000002")
BEN_WA = ("whatsapp", "85200000012@s.whatsapp.net")
GROUP = ("signal", "GROUP-1")

POLICY = '''
default = "deny"

[dm]
persons = ["p1", "p2"]

[units.u1]
workspace = "default"
primary = true

[[conversations]]
platform = "signal"
id = "+85200000001"
label = "Ada on Signal"
persons = ["p1"]
unit = "u1"

[[conversations]]
platform = "whatsapp"
id = "85200000011@s.whatsapp.net"
also_ids = ["100000000011@lid"]
label = "Ada on WhatsApp"
persons = ["p1"]
unit = "u1"

[[conversations]]
platform = "signal"
id = "+85200000002"
label = "Ben on Signal"
persons = ["p2"]
unit = "u1"

[[conversations]]
platform = "whatsapp"
id = "85200000012@s.whatsapp.net"
label = "Ben on WhatsApp"
persons = ["p2"]
unit = "u1"

[[conversations]]
platform = "signal"
id = "GROUP-1"
label = "Both of them"
persons = ["p1", "p2"]
unit = "u1"
'''

IDENTITY = '''
[persons.p1]
name = "Ada"
[[persons.p1.signal]]
phone = "+85200000001"
[[persons.p1.whatsapp]]
phone = "+85200000011"
lid = "100000000011"

[persons.p2]
name = "Ben"
[[persons.p2.signal]]
phone = "+85200000002"
[[persons.p2.whatsapp]]
phone = "+85200000012"
'''


@dataclass
class _Clock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
async def engine(clean_pg_url):
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


def file_world(tmp_path, policy: str = POLICY, identity: str = IDENTITY):
    """The file-backend policy and the identity access over it."""
    (tmp_path / "policy.toml").write_text(policy)
    (tmp_path / "identity.toml").write_text(identity)
    loaded = load_policy(tmp_path / "policy.toml")
    return loaded, IdentityAccess.for_files(load_persons(tmp_path / "identity.toml"), loaded)


@pytest.fixture
def world(tmp_path):
    return file_world(tmp_path)


def _reads(engine, access, clock: _Clock, screen=lambda _text: None) -> DirectTranscriptReads:
    return DirectTranscriptReads(
        access=access, primary_unit=lambda: "u1", rows=SqlTranscriptHistory(engine),
        screen=screen, clock=clock,
    )


class _Revisions:
    def current(self) -> dict[str, str]:
        return {}


def record_store(engine, world, *, owned: bool = True, metrics=None,
                 resolver=None) -> SqlRecordStore:
    """The record store ingest and every sender write through, with the owner resolver the
    composition root injects (none when `owned` is False: a line written before it)."""
    policy, access = world
    registration = SqlItemRegistration(RegistrationScope(policy, None, access=access), _Revisions())
    return SqlRecordStore(engine, registration=registration, metrics=metrics,
                          direct_owner=(resolver or access.direct_owner) if owned else None)


@pytest.fixture
def store(engine, world) -> SqlRecordStore:
    return record_store(engine, world)


async def say(store: SqlRecordStore, room: tuple[str, str], *, person: str | None, ts: int,
              body: str, nora: bool = False, kind: str = "dm", known: datetime | None = None,
              sender: str | None = None,
              status: DeliveryStatus = DeliveryStatus.SENT) -> int:
    message = NormalizedMessage(room[0], room[1], kind,
                                "nora" if nora else sender or room[1], None, ts, body, {})
    row_id = await store.append(message=message, is_nora=nora, person_id=person,
                                delivery_status=status)
    # Known when it was said, so a walk started at NOW holds it.
    async with store._engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == row_id).values(
            created_at=(known or datetime.fromtimestamp(ts / 1000, tz=UTC)).isoformat()))
    return row_id


@pytest.fixture
async def said(store):
    """Ada and Ben each talk with Nora on two accounts; both also talk in a group."""
    ids = {}
    ids["ada_sig"] = await say(store, ADA_SIGNAL, person="p1", ts=T0 + 1_000, body="ada one")
    ids["nora_ada_sig"] = await say(store, ADA_SIGNAL, person=None, ts=T0 + 2_000,
                                    body="nora to ada", nora=True)
    ids["ada_wa"] = await say(store, ADA_WA, person="p1", ts=T0 + 3_000, body="ada two")
    ids["nora_ada_wa"] = await say(store, ADA_WA, person=None, ts=T0 + 4_000,
                                   body="nora to ada again", nora=True)
    ids["ben_sig"] = await say(store, BEN_SIGNAL, person="p2", ts=T0 + 1_500, body="ben one")
    ids["ben_wa"] = await say(store, BEN_WA, person="p2", ts=T0 + 3_500, body="ben two")
    ids["group"] = await say(store, GROUP, person="p1", ts=T0 + 5_000,
                             body="ada in the group", kind="group")
    return ids


async def walk(reads: DirectTranscriptReads, viewer: str, limit: int) -> list[list[str]]:
    pages, cursor = [], None
    for _ in range(20):
        read = await reads.list_messages(viewer, room="accounts", cursor=cursor, limit=limit)
        assert read.outcome is ReadOutcome.OK, read
        pages.append([m.text for m in read.payload.items])
        cursor = read.payload.next_cursor
        if cursor is None:
            assert read.payload.complete
            return pages
    raise AssertionError("the walk never ended")


async def test_each_person_reads_only_their_own_direct_lines_across_both_accounts(
    engine, world, said,
):
    reads = _reads(engine, world[1], _Clock())

    ada = await reads.list_messages("p1", room="accounts")
    ben = await reads.list_messages("p2", room="accounts")

    assert [(m.text, m.platform, m.said_by, m.person_id) for m in ada.payload.items] == [
        ("nora to ada again", "whatsapp", "nora", None),
        ("ada two", "whatsapp", "person", "p1"),
        ("nora to ada", "signal", "nora", None),
        ("ada one", "signal", "person", "p1"),
    ]
    assert [m.text for m in ben.payload.items] == ["ben two", "ben one"]
    assert ada.complete and ben.complete and ada.payload.complete


async def test_the_portal_room_and_the_accounts_are_never_read_as_one(engine, world, said):
    async def owner(platform: str, address: str) -> str | None:
        return address if platform == "portal" else await world[1].direct_owner(platform, address)

    store = record_store(engine, world, resolver=owner)
    await say(store, ("portal", "p1"), person="p1", ts=T0 + 2_500, body="ada in the portal")
    await say(store, ("portal", "p1"), person=None, ts=T0 + 2_600, body="nora there", nora=True)
    await say(store, ("portal", "p2"), person="p2", ts=T0 + 2_700, body="ben in the portal")
    unowned = record_store(engine, world, owned=False)
    await say(unowned, ("portal", "p2"), person="p2", ts=T0 + 2_800, body="nobody owns this")
    reads = _reads(engine, world[1], _Clock())

    portal = await reads.list_messages("p1", room="portal")
    accounts = await reads.list_messages("p1", room="accounts")

    assert [m.text for m in portal.payload.items] == ["nora there", "ada in the portal"]
    assert [m.text for m in accounts.payload.items] == [
        "nora to ada again", "ada two", "nora to ada", "ada one"]
    # An unowned line makes only its own room incomplete.
    assert not (await reads.list_messages("p2", room="portal")).complete
    assert (await reads.list_messages("p2", room="accounts")).complete
    await say(unowned, ADA_SIGNAL, person="p1", ts=T0 + 2_900, body="nor this")
    assert (await reads.list_messages("p1", room="portal")).complete
    assert not (await reads.list_messages("p1", room="accounts")).complete


async def test_a_hidden_or_unsent_message_never_appears(engine, world, store, said):
    assert await store.hide_message(message_id=said["ada_wa"], now_ms=T0 + 9_000)
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO message_delete (message_id, sender_id, ts) VALUES (:id, 's', :ts)"
        ), {"id": said["ada_sig"], "ts": T0 + 9_000})

    pages = await walk(_reads(engine, world[1], _Clock()), "p1", limit=1)

    assert [text for page in pages for text in page] == ["nora to ada again", "nora to ada"]


@pytest.mark.parametrize("status", [DeliveryStatus.PENDING, DeliveryStatus.UNCERTAIN,
                                    DeliveryStatus.FAILED])
async def test_an_undelivered_nora_line_never_appears(engine, world, store, said, status):
    await say(store, ADA_SIGNAL, person=None, ts=T0 + 6_000, body="not yet said", nora=True,
              status=status)

    read = await _reads(engine, world[1], _Clock()).list_messages("p1", room="accounts")

    assert "not yet said" not in [m.text for m in read.payload.items]


async def test_an_edited_line_reads_as_its_current_text(engine, world, store, said):
    await store.append_edit(message_id=said["ada_sig"], message=NormalizedMessage(
        *ADA_SIGNAL, "dm", ADA_SIGNAL[1], None, T0 + 7_000, "ada one, edited", {},
        edit_of=EditTarget(sent_ts=T0 + 1_000),
    ))

    # The edit is recorded at the wall clock, so the read is taken after it.
    later = _Clock(datetime.now(UTC) + timedelta(minutes=1))
    read = await _reads(engine, world[1], later).list_messages("p1", room="accounts")

    assert read.payload.items[-1].text == "ada one, edited"


async def test_the_text_screen_withholds_a_line_and_coordinates_are_masked(
    engine, world, store, said,
):
    await say(store, ADA_SIGNAL, person="p1", ts=T0 + 6_000, body="at 22.3193, 114.1694")
    await say(store, ADA_SIGNAL, person="p1", ts=T0 + 6_500, body="CANARY-LINE")

    read = await _reads(engine, world[1], _Clock(),
                        screen=lambda text: "canary" if "CANARY" in text else None,
                        ).list_messages("p1", room="accounts")

    texts = [m.text for m in read.payload.items]
    assert texts[0] == f"at {LOCATION_WITHHELD}" and "CANARY-LINE" not in texts


async def test_paging_is_stable_while_a_new_message_arrives(engine, world, store, said):
    clock = _Clock()
    reads = _reads(engine, world[1], clock)
    first = await reads.list_messages("p1", room="accounts", limit=2)
    clock.now = NOW + timedelta(minutes=1)
    await say(store, ADA_SIGNAL, person="p1", ts=int(clock.now.timestamp() * 1000),
              body="ada arrives mid-walk", known=clock.now)

    second = await reads.list_messages(
        "p1", room="accounts", cursor=first.payload.next_cursor, limit=2)
    fresh = await reads.list_messages("p1", room="accounts", limit=1)

    assert [m.text for m in first.payload.items] == ["nora to ada again", "ada two"]
    assert [m.text for m in second.payload.items] == ["nora to ada", "ada one"]
    assert second.payload.next_cursor is None and second.payload.complete
    assert [m.text for m in fresh.payload.items] == ["ada arrives mid-walk"]


async def test_rows_sharing_a_millisecond_are_neither_repeated_nor_skipped(engine, world, store):
    for n in range(5):
        await say(store, ADA_SIGNAL if n % 2 else ADA_WA, person="p1", ts=T0, body=f"tie {n}")

    pages = await walk(_reads(engine, world[1], _Clock()), "p1", limit=2)

    assert sorted(text for page in pages for text in page) == [f"tie {n}" for n in range(5)]
    assert [len(page) for page in pages] == [2, 2, 1]


async def test_a_line_unsent_mid_walk_is_gone_from_the_next_page(engine, world, said):
    reads = _reads(engine, world[1], _Clock())
    first = await reads.list_messages("p1", room="accounts", limit=2)
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO message_delete (message_id, sender_id, ts) VALUES (:id, 's', :ts)"
        ), {"id": said["ada_sig"], "ts": T0 + 9_000})

    second = await reads.list_messages(
        "p1", room="accounts", cursor=first.payload.next_cursor, limit=2)

    assert [m.text for m in second.payload.items] == ["nora to ada"]


async def test_a_person_no_longer_allowed_direct_finds_nothing(engine, said, tmp_path):
    _, access = file_world(tmp_path, POLICY.replace(
        'persons = ["p1", "p2"]\n\n[units', 'persons = ["p2"]\n\n[units'))

    read = await _reads(engine, access, _Clock()).list_messages("p1", room="accounts")

    assert read.outcome is ReadOutcome.NOTHING_FOUND and read.payload is None


@pytest.mark.parametrize("only", [True, False], ids=["only-line", "beside-owned-lines"])
async def test_the_viewers_own_unowned_line_is_not_shown_and_the_answer_is_incomplete(
    engine, world, store, only,
):
    if not only:
        await say(store, ADA_SIGNAL, person="p1", ts=T0 + 1_000, body="ada owned")
    await say(record_store(engine, world, owned=False), ADA_SIGNAL, person="p1", ts=T0 + 2_000,
              body="ada before owners")

    read = await _reads(engine, world[1], _Clock()).list_messages("p1", room="accounts")

    assert read.outcome is ReadOutcome.OK and read.complete is False
    assert [m.text for m in read.payload.items] == ([] if only else ["ada owned"])


@pytest.mark.parametrize(("person", "nora"), [(None, True), ("p2", False), (None, False)],
                         ids=["nora", "someone-else", "unresolved-author"])
async def test_an_unowned_line_nobody_can_place_on_the_viewer_changes_nothing(
    engine, world, said, person, nora,
):
    reads = _reads(engine, world[1], _Clock())
    before = await reads.list_messages("p1", room="accounts")
    await say(record_store(engine, world, owned=False), ADA_SIGNAL, person=person,
              ts=T0 + 2_500, body="an earlier holder's line", nora=nora, sender="+85299999999")

    after = await reads.list_messages("p1", room="accounts")

    assert after == before


async def test_an_address_moved_to_another_person_leaves_its_earlier_lines_with_their_owner(
    engine, world, said, tmp_path,
):
    moved = tmp_path / "moved"
    moved.mkdir()
    after = file_world(moved, identity=IDENTITY.replace(
        '[[persons.p1.signal]]\nphone = "+85200000001"\n', '').replace(
        'phone = "+85200000002"\n', 'phone = "+85200000002"\nlabel = "first"\n'
        '[[persons.p2.signal]]\nphone = "+85200000001"\nlabel = "second"\n'))
    await say(record_store(engine, after), ADA_SIGNAL, person="p2", ts=T0 + 6_000,
              body="ben on the moved number")

    reads = _reads(engine, after[1], _Clock())
    ada, ben = await reads.list_messages(
        "p1", room="accounts"), await reads.list_messages("p2", room="accounts")

    assert [m.text for m in ada.payload.items] == [
        "nora to ada again", "ada two", "nora to ada", "ada one"]
    assert [m.text for m in ben.payload.items] == ["ben on the moved number", "ben two",
                                                   "ben one"]
