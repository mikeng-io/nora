"""`graph` `messages` against Postgres: one direct room across a person's accounts.

Never another person's room or a shared one, never a hidden or unsent line; a walk stays
stable while a message arrives; an unreadable account map is `unavailable`. Placeholders.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.app.direct_scope import DirectScopeUnavailableError, direct_scope_for
from nora.conversation.app.direct_transcript import DirectTranscriptReads
from nora.domain.api import ReadOutcome
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    CheckResult,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
    Verdict,
)
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.persons import load_persons
from nora.policy import load_policy
from nora.testing.managed import FakeBindingStore

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
T0 = int(NOW.timestamp() * 1000) - 3_600_000

ADA_SIGNAL = ("signal", "+85200000001")
ADA_WA = ("whatsapp", "85200000011@s.whatsapp.net")
BEN_SIGNAL = ("signal", "+85200000002")
BEN_WA = ("whatsapp", "85200000012@s.whatsapp.net")
GROUP = ("signal", "GROUP-1")

_POLICY = '''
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

_IDENTITY = '''
[persons.p1]
name = "Ada"
[[persons.p1.signal]]
phone = "+85200000001"
[[persons.p1.whatsapp]]
phone = "+85200000011"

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


@pytest.fixture
def world(tmp_path):
    (tmp_path / "policy.toml").write_text(_POLICY)
    (tmp_path / "identity.toml").write_text(_IDENTITY)
    policy = load_policy(tmp_path / "policy.toml")
    access = IdentityAccess.for_files(load_persons(tmp_path / "identity.toml"), policy)
    return policy, access


@pytest.fixture
async def bindings():
    store = FakeBindingStore()
    for pid, name in (("p1", "Ada"), ("p2", "Ben")):
        await store.register(
            person=ManagedPerson(person_id=pid, lifecycle=PersonLifecycle.ACTIVE,
                                 display_name=name),
            account=ManagedAccount(
                account_id=f"acct-{pid}", person_id=pid, platform="signal",
                identifiers=frozenset({Identifier("signal", "phone", f"+8520000000{pid[1]}")}),
                state=AccountState.BOUND,
            ),
        )
    return store


def _reads(engine, world, bindings, clock: _Clock, scope=None) -> DirectTranscriptReads:
    policy, access = world

    async def _scope(viewer: str):
        return await direct_scope_for(viewer, policy=policy, access=access, bindings=bindings)

    return DirectTranscriptReads(
        scope=scope or _scope, rows=SqlTranscriptHistory(engine), bindings=bindings,
        screen=lambda _text: None, clock=clock,
    )


class _Revisions:
    def current(self) -> dict[str, str]:
        return {}


@pytest.fixture
def store(engine, world) -> SqlRecordStore:
    """The record store ingest writes through, registering each line in the graph."""
    policy, access = world
    registration = SqlItemRegistration(RegistrationScope(policy, None, access=access), _Revisions())
    return SqlRecordStore(engine, registration=registration)


async def _say(store: SqlRecordStore, room: tuple[str, str], *, person: str | None, ts: int,
               body: str, nora: bool = False, kind: str = "dm",
               known: datetime | None = None, sender: str | None = None) -> int:
    message = NormalizedMessage(room[0], room[1], kind,
                                "nora" if nora else sender or room[1], None, ts, body, {})
    row_id = await store.append(message=message, is_nora=nora, person_id=person,
                                delivery_status=DeliveryStatus.SENT)
    # Known when it was said, so a walk started at NOW holds it.
    async with store._engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == row_id).values(
            created_at=(known or datetime.fromtimestamp(ts / 1000, tz=UTC)).isoformat()))
    return row_id


@pytest.fixture
async def said(store):
    """Ada and Ben each talk with Nora on two accounts; both also talk in a group."""
    ids = {}
    ids["ada_sig"] = await _say(store, ADA_SIGNAL, person="p1", ts=T0 + 1_000, body="ada one")
    ids["nora_ada_sig"] = await _say(store, ADA_SIGNAL, person=None, ts=T0 + 2_000,
                                     body="nora to ada", nora=True)
    ids["ada_wa"] = await _say(store, ADA_WA, person="p1", ts=T0 + 3_000, body="ada two")
    ids["nora_ada_wa"] = await _say(store, ADA_WA, person=None, ts=T0 + 4_000,
                                    body="nora to ada again", nora=True)
    ids["ben_sig"] = await _say(store, BEN_SIGNAL, person="p2", ts=T0 + 1_500, body="ben one")
    ids["ben_wa"] = await _say(store, BEN_WA, person="p2", ts=T0 + 3_500, body="ben two")
    ids["group"] = await _say(store, GROUP, person="p1", ts=T0 + 5_000,
                              body="ada in the group", kind="group")
    return ids


async def _walk(reads: DirectTranscriptReads, viewer: str, limit: int) -> list[list[str]]:
    pages, cursor = [], None
    for _ in range(20):
        read = await reads.list_messages(viewer, cursor=cursor, limit=limit)
        assert read.outcome is ReadOutcome.OK, read
        pages.append([m.text for m in read.payload.items])
        cursor = read.payload.next_cursor
        if cursor is None:
            assert read.payload.complete
            return pages
    raise AssertionError("the walk never ended")


async def test_each_person_reads_only_their_own_direct_room_across_both_accounts(
    engine, world, bindings, said,
):
    reads = _reads(engine, world, bindings, _Clock())

    ada = await reads.list_messages("p1")
    ben = await reads.list_messages("p2")

    assert [(m.text, m.platform, m.said_by, m.person_id) for m in ada.payload.items] == [
        ("nora to ada again", "whatsapp", "nora", None),
        ("ada two", "whatsapp", "person", "p1"),
        ("nora to ada", "signal", "nora", None),
        ("ada one", "signal", "person", "p1"),
    ]
    assert [m.text for m in ben.payload.items] == ["ben two", "ben one"]
    assert ada.payload.complete and ben.payload.complete


async def test_a_hidden_or_unsent_message_never_appears(engine, world, bindings, store, said):
    assert await store.hide_message(message_id=said["ada_wa"], now_ms=T0 + 9_000)
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO message_delete (message_id, sender_id, ts) VALUES (:id, 's', :ts)"
        ), {"id": said["ada_sig"], "ts": T0 + 9_000})

    pages = await _walk(_reads(engine, world, bindings, _Clock()), "p1", limit=1)

    assert [text for page in pages for text in page] == ["nora to ada again", "nora to ada"]


async def test_paging_is_stable_while_a_new_message_arrives(
    engine, world, bindings, store, said,
):
    clock = _Clock()
    reads = _reads(engine, world, bindings, clock)
    first = await reads.list_messages("p1", limit=2)
    clock.now = NOW + timedelta(minutes=1)
    await _say(store, ADA_SIGNAL, person="p1", ts=int(clock.now.timestamp() * 1000),
               body="ada arrives mid-walk", known=clock.now)

    second = await reads.list_messages("p1", cursor=first.payload.next_cursor, limit=2)
    fresh = await reads.list_messages("p1", limit=1)

    assert [m.text for m in first.payload.items] == ["nora to ada again", "ada two"]
    assert [m.text for m in second.payload.items] == ["nora to ada", "ada one"]
    assert second.payload.next_cursor is None and second.payload.complete
    assert [m.text for m in fresh.payload.items] == ["ada arrives mid-walk"]


async def test_rows_sharing_a_millisecond_are_neither_repeated_nor_skipped(
    engine, world, bindings, store,
):
    for n in range(5):
        await _say(store, ADA_SIGNAL if n % 2 else ADA_WA, person="p1", ts=T0, body=f"tie {n}")

    pages = await _walk(_reads(engine, world, bindings, _Clock()), "p1", limit=2)

    assert sorted(text for page in pages for text in page) == [f"tie {n}" for n in range(5)]
    assert [len(page) for page in pages] == [2, 2, 1]


async def test_an_account_map_that_cannot_be_read_is_unavailable(engine, world, bindings, said):
    policy, access = world

    class _DownAccess:
        def __getattr__(self, name):
            return getattr(access, name)

        async def direct_holder(self, platform, address):
            raise ConnectionError("identity store down")

    async def _scope(viewer: str):
        return await direct_scope_for(viewer, policy=policy, access=_DownAccess(),
                                      bindings=bindings)

    read = await _reads(engine, world, bindings, _Clock(), scope=_scope).list_messages("p1")

    assert read.outcome is ReadOutcome.UNAVAILABLE and read.payload is None


async def test_a_direct_room_that_names_another_person_is_refused(world, bindings, tmp_path):
    _, access = world
    (tmp_path / "mixed.toml").write_text(_POLICY.replace(
        'id = "+85200000001"', 'id = "+85200000001"\nalso_ids = ["+85200000002"]',
    ).replace('id = "+85200000002"\nlabel', 'id = "+85200000099"\nlabel'))

    with pytest.raises(DirectScopeUnavailableError):
        await direct_scope_for("p1", policy=load_policy(tmp_path / "mixed.toml"),
                               access=access, bindings=bindings)


@pytest.mark.parametrize("persons", ['["p1", "p2"]', '"*"', '["p2"]'],
                         ids=["shared", "anyone", "previous-holder-still-listed"])
async def test_a_room_on_the_viewers_address_declared_for_others_is_refused(
    world, bindings, tmp_path, persons,
):
    _, access = world
    (tmp_path / "declared.toml").write_text(_POLICY.replace(
        'label = "Ada on Signal"\npersons = ["p1"]',
        f'label = "Ada on Signal"\npersons = {persons}',
    ))

    with pytest.raises(DirectScopeUnavailableError):
        await direct_scope_for("p1", policy=load_policy(tmp_path / "declared.toml"),
                               access=access, bindings=bindings)


async def test_a_line_by_an_unresolved_earlier_holder_is_unavailable_not_the_viewers(
    engine, world, bindings, store, said,
):
    await _say(store, ADA_SIGNAL, person=None, ts=T0 + 500, body="unresolved earlier holder",
               sender="+85299999999")

    read = await _reads(engine, world, bindings, _Clock()).list_messages("p1")

    assert read.outcome is ReadOutcome.UNAVAILABLE and read.payload is None


async def test_one_account_with_undecided_access_makes_the_whole_read_unavailable(
    engine, world, bindings, said,
):
    policy, access = world

    class _UnknownSignal:
        def __getattr__(self, name):
            return getattr(access, name)

        async def permitted(self, *, platform, conversation_id, person_id, permit="speak"):
            if platform == "signal":
                return CheckResult(Verdict.UNKNOWN_SCOPE)
            return await access.permitted(platform=platform, conversation_id=conversation_id,
                                          person_id=person_id, permit=permit)

    async def _scope(viewer: str):
        return await direct_scope_for(viewer, policy=policy, access=_UnknownSignal(),
                                      bindings=bindings)

    read = await _reads(engine, world, bindings, _Clock(), scope=_scope).list_messages("p1")

    assert read.outcome is ReadOutcome.UNAVAILABLE and read.payload is None


async def test_an_id_another_room_also_uses_is_refused_not_dropped(world, bindings, tmp_path):
    _, access = world
    (tmp_path / "shared-id.toml").write_text(_POLICY + '''
[[conversations]]
platform = "discord"
id = "+85200000001"
label = "Same id elsewhere"
persons = ["p1"]
unit = "u1"
''')

    with pytest.raises(DirectScopeUnavailableError):
        await direct_scope_for("p1", policy=load_policy(tmp_path / "shared-id.toml"),
                               access=access, bindings=bindings)


async def test_a_person_no_longer_allowed_direct_finds_nothing(
    engine, bindings, said, tmp_path,
):
    (tmp_path / "policy.toml").write_text(_POLICY.replace(
        'persons = ["p1", "p2"]\n\n[units', 'persons = ["p2"]\n\n[units'))
    (tmp_path / "identity.toml").write_text(_IDENTITY)
    policy = load_policy(tmp_path / "policy.toml")
    world = policy, IdentityAccess.for_files(load_persons(tmp_path / "identity.toml"), policy)

    read = await _reads(engine, world, bindings, _Clock()).list_messages("p1")

    assert read.outcome is ReadOutcome.NOTHING_FOUND


async def test_a_line_unsent_mid_walk_is_gone_from_the_next_page(
    engine, world, bindings, said,
):
    reads = _reads(engine, world, bindings, _Clock())
    first = await reads.list_messages("p1", limit=2)
    assert first.payload is not None
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO message_delete (message_id, sender_id, ts) VALUES (:id, 's', :ts)"
        ), {"id": said["ada_sig"], "ts": T0 + 9_000})

    second = await reads.list_messages("p1", cursor=first.payload.next_cursor, limit=2)

    assert second.payload is not None
    assert [m.text for m in second.payload.items] == ["nora to ada"]


async def test_a_line_by_another_person_in_a_direct_room_is_unavailable(
    engine, world, bindings, store, said,
):
    await _say(store, ADA_SIGNAL, person="p2", ts=T0 + 6_000, body="not ada")

    read = await _reads(engine, world, bindings, _Clock()).list_messages("p1")

    assert read.outcome is ReadOutcome.UNAVAILABLE and read.payload is None


async def test_a_person_without_a_direct_room_finds_nothing(engine, world, bindings, said):
    read = await _reads(engine, world, bindings, _Clock()).list_messages("p3")

    assert read.outcome is ReadOutcome.NOTHING_FOUND
