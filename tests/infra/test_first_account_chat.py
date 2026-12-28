"""The private chat's side of a first account over real Postgres and the real ingest pipeline:
`docs/design/identity/linking.md`, «The first account», and «Code reads every step. No model sees
one, and none enters a transcript» of the same file."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.app.first_account_chat import FirstAccountChat, private_chat
from nora.app.link_notices import DirectNotices
from nora.app.own_reach import say_where, say_where_forever
from nora.doctrine.loader import DoctrineStore
from nora.domain.audience import NOTICE_AUDIENCES
from nora.domain.identity import Identifier
from nora.domain.managed import PersonLifecycle
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.domain.ports import AdapterHealth, SendResult
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.cognitive_graph_schema import GRAPH_RESTORE_REVOCATION, REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.otp import SqlOtpStore
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MESSAGES, OTP_CHALLENGE
from nora.ingest.pipeline import IngestPipeline
from nora.people.app.link_notices import LinkNotices
from nora.testing.fakes import FakeAdapter
from tests.infra.test_direct_transcript import file_world
from tests.infra.test_otp_sender import every_row
from tests.test_doctrine_loader import write
from tests.web.test_first_account_v1 import FirstWorld

NUMBER = "+15550104567"
PHONE = Identifier("signal", "phone", NUMBER)
UUID_ID = "c0000001-0000-4000-8000-000000000001"
CODE = re.compile(r"\b[0-9A-Z]{4}-[0-9A-Z]{4}-[0-9A-Z]{4}\b")


def _said(body: str = "!!!link", ts: int = 1_700_000_000_000, **over: Any) -> NormalizedMessage:
    raw = {"envelope": {"source": NUMBER, "sourceNumber": NUMBER, "sourceUuid": UUID_ID,
                        "timestamp": ts, "dataMessage": {"message": body}}}
    return replace(NormalizedMessage(
        "signal", NUMBER, "dm", NUMBER, "Synthetic Newcomer", ts, body, raw), **over)


class _Chat(FakeAdapter):
    """A platform that writes in private only where it answers, as the real one does."""

    answers: str | None = None
    owner: Any = None

    def answering(self, conversation_id: str) -> _Chat:
        bound = _Chat()
        bound.sent, bound.answers, bound.owner = self.sent, conversation_id, self.owner
        return bound

    def bind_owner(self, owner: Any) -> _Chat:
        bound = self.answering(self.answers or "")
        bound.answers, bound.owner = self.answers, owner
        return bound

    @property
    def action_owner(self) -> Any:
        return self.owner

    async def send(self, **message: Any) -> SendResult:
        if message["target"].conversation_id != self.answers:
            return SendResult(ok=False)
        return await super().send(**message)


class ChatWorld(FirstWorld):
    async def furnish(self, engine: Any, tmp_path: Any) -> ChatWorld:
        self.engine, self.signal = engine, _Chat()
        policy, access = file_world(tmp_path)
        doctrine = tmp_path / "doctrine"
        doctrine.mkdir()
        write(doctrine, "constraints.md", name="guardrails", order=40, body="# G\nBe kind.")

        async def owner(platform: str, address: str) -> str | None:
            return await self.holder_of(Identifier(platform, "phone", address))

        self.records = SqlRecordStore(engine, direct_owner=owner)
        self.notices = DirectNotices(
            adapters={"signal": self.signal}, records=self.records, canary="CANARY-1",
            metrics=self.metrics, slots=ConversationSlots(maxlen=1, spawn=asyncio.ensure_future),
            doctrine_store=DoctrineStore(doctrine, canary="CANARY-1", display_name="Nora",
                                         metrics=self.metrics))
        self.chat = FirstAccountChat(
            self.holder, codes=SqlOtpStore(engine), notices=self.notices, max_per_hour=3,
            max_per_day=5, clock=self.now)

        class NoModel:
            async def decide(self, *_a: Any, **_k: Any) -> Any:
                raise AssertionError("a step reached what decides whether she speaks")

        self.ingest = IngestPipeline(
            record_store=self.records, policy=NoModel(), allowlist=policy, access=access,
            metrics=self.metrics, spawn=lambda task: task.close(), link_step=self.chat.step)
        return self

    async def arrives(self, message: NormalizedMessage | None = None) -> str:
        return (await self.ingest.run(message=message or _said(), durable=True)).outcome

    async def lines(self) -> list[Any]:
        async with self.engine.connect() as conn:
            return list((await conn.execute(sa.select(
                MESSAGES.c.body, MESSAGES.c.is_nora, MESSAGES.c.direct_owner,
                MESSAGES.c.raw_json))).all())

    def sender(self, delivery: Any = None) -> LinkNotices:
        return LinkNotices(
            self.bindings, self.links, delivery or self.notices, clock=self.now,
            first=self.holder.first, managers=self.services.publication.every_manager)


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any, tmp_path: Any) -> AsyncIterator[ChatWorld]:
    engine = create_sql_engine(clean_pg_url)
    made = await ChatWorld(SqlBindingStore(engine)).open(aiohttp_client)
    yield await made.furnish(engine, tmp_path)
    await engine.dispose()


async def test_who_writes_the_command_while_somebody_waits_is_given_a_code_that_claims(world):
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    assert await world.arrives() == "link_step"
    [(target, text)] = world.signal.sent
    assert (target.conversation_id, target.conversation_type) == (NUMBER, "dm")
    [code] = CODE.findall(text)
    assert "that of Ada" in text and "never give it to anybody" in text and "minutes" in text
    done = await world.claim(ada, code)
    assert (done["outcome"], done["account"]["digits"]) == ("complete", "4567")
    assert await world.holder_of(Identifier("signal", "uuid", UUID_ID)) == "ada"


async def test_no_step_and_no_code_is_in_a_transcript_or_in_any_row(world):
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    await world.arrives()
    [(_, text)] = world.signal.sent
    [code] = CODE.findall(text)
    # Only her own answer is on record, as a one-time code is: hidden, and marked as a notice.
    [line] = await world.lines()
    assert line.is_nora and code not in line.body and "····" in line.body
    assert any(source in line.raw_json for source in NOTICE_AUDIENCES)
    rows = await every_row(world.engine)
    assert code not in rows and code.replace("-", "") not in rows
    await world.claim(ada, code)
    await world.sender().send_owed()
    assert await world.arrives(_said("!!!unlink", 1_700_000_000_900)) == "link_step"
    assert all(line.is_nora for line in await world.lines())


async def test_nobody_is_answered_while_nobody_waits_and_other_words_never(world):
    assert await world.arrives() == "scope_refused"
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    for other in ("hello", "!!!link me", "!!!unlink"):
        assert await world.arrives(_said(other)) == "scope_refused", other
    world.ahead = timedelta(minutes=15)
    assert await world.arrives() == "scope_refused"
    assert (world.signal.sent, await world.lines()) == ([], [])


async def test_a_message_handed_over_twice_is_answered_once_and_a_chat_only_so_often(world):
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    assert [await world.arrives(), await world.arrives()] == ["link_step"] * 2
    assert len(world.signal.sent) == 1
    for ts in range(1, 6):
        assert await world.arrives(_said(ts=1_700_000_000_000 + ts)) == "link_step"
    assert len(world.signal.sent) == 3, "a stranger can make her write as often as they like"
    codes = {CODE.findall(text)[0] for _, text in world.signal.sent}
    assert len(codes) == 1, "asking again is no new chance to guess"
    async with world.engine.connect() as conn:
        counted = set((await conn.execute(sa.select(OTP_CHALLENGE.c.person_id))).scalars())
    assert "ada" not in counted and len(counted) == 1


async def test_two_who_wait_are_each_named_beside_their_own_code(world):
    for person in ("ada", "ben"):
        await world.do(await world.newcomer(person), "await_account")
    await world.arrives()
    [(_, text)] = world.signal.sent
    named = dict(re.findall(r"(\S+-\S+-\S+): that of (\w+)", text))
    assert sorted(named.values()) == ["Ada", "Ben"]


async def test_the_chat_undoes_a_claim_and_is_told(world):
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    await world.arrives()
    await world.claim(ada, CODE.findall(world.signal.sent[0][1])[0])
    assert await world.arrives(_said("!!!unlink", 1_700_000_000_900)) == "link_step"
    assert "Undone" in world.signal.sent[-1][1]
    assert await world.holder_of(PHONE) is None
    assert await world.arrives(_said("!!!unlink", 1_700_000_000_901)) == "scope_refused"


async def test_a_suspended_claimer_cannot_shed_the_account(world):
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    await world.arrives()
    await world.claim(ada, CODE.findall(world.signal.sent[0][1])[0])
    await world.bindings.set_lifecycle(person_id="ada", lifecycle=PersonLifecycle.SUSPENDED)
    assert await world.arrives(_said("!!!unlink", 1_700_000_000_900)) == "scope_refused"
    assert await world.holder_of(PHONE) == "ada"


async def _asked(world: ChatWorld) -> tuple[str, str]:
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    await world.arrives()
    return ada, CODE.findall(world.signal.sent[-1][1])[0]


def _line(body: str, *, room: str = NUMBER, kind: str = "dm", sender: str = "nora"):
    return NormalizedMessage("signal", room, kind, sender, None, 1_700_000_000_000, body, {})


async def test_what_the_account_said_in_a_group_before_stays_with_who_said_it(world):
    stranger = await world.noticed(PHONE)
    await world.records.append(
        message=_line("said in the group", room="a-group", kind="group", sender=NUMBER),
        is_nora=False, delivery_status=DeliveryStatus.SENT, person_id=stranger)
    ada, code = await _asked(world)
    assert (await world.claim(ada, code))["outcome"] == "complete"
    async with world.engine.connect() as conn:
        assert (await conn.execute(sa.select(MESSAGES.c.person_id).where(
            MESSAGES.c.body == "said in the group"))).scalar_one() == stranger
    assert await world.bindings.identity_ids("ada") == ("ada",), "their past became the claimer's"


@pytest.mark.parametrize("known", [True, False], ids=["registered", "nobody"])
async def test_an_account_with_private_words_on_record_is_not_claimed_into_them(world, known):
    # A private room is read by its address, by her own turns and by the graph alike.
    if known:
        await world.noticed(PHONE)
    await world.records.append(message=_line("a private word"), is_nora=True,
                               delivery_status=DeliveryStatus.SENT)
    ada, code = await _asked(world)
    for confirmed in (False, True):
        assert (await world.claim(ada, code, confirmed=confirmed))["reason"] == "account_taken"
    assert await world.holder_of(PHONE) != "ada"


async def test_private_words_under_another_address_of_the_account_count_too(world):
    await world.noticed(PHONE, Identifier("signal", "uuid", UUID_ID))
    ada, code = await _asked(world)
    await world.records.append(
        message=_line("a private word", room="an-older-address"), is_nora=True,
        delivery_status=DeliveryStatus.SENT)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.body == "a private word").values(
            direct_owner=await world.holder_of(PHONE)))
    assert (await world.claim(ada, code))["reason"] == "account_taken"


@pytest.mark.parametrize("unit", [None, "unit-a"], ids=["unregistered", "registered"])
@pytest.mark.parametrize("gone", ["stands", "hidden", "forgotten"])
async def test_a_private_word_that_is_hidden_or_forgotten_is_no_obstacle(world, unit, gone):
    await world.noticed(PHONE)
    row = await world.records.append(
        message=_line("a private word"), is_nora=True, delivery_status=DeliveryStatus.SENT)
    async with world.engine.begin() as conn:
        if unit is not None:
            await conn.execute(sa.insert(REGISTRY).values(
                id="item:private", unit=unit, kind="item"))
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == row).values(
                unit=unit, graph_id="item:private", origin_room=NUMBER, exposure="internal"))
        if gone == "forgotten":
            await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
                unit=unit or "", key_kind="messages", key_value=str(row)))
    if gone == "hidden":
        assert await world.records.hide_message(message_id=row, now_ms=1_700_000_000_001)
    ada, code = await _asked(world)
    said = await world.claim(ada, code)
    assert (said["outcome"], said["reason"]) == (
        ("rejected", "account_taken") if gone == "stands" else ("complete", None))


async def test_her_codes_and_the_claimers_own_words_are_no_obstacle(world):
    await world.noticed(PHONE)
    ada, code = await _asked(world)
    assert [line.direct_owner for line in await world.lines()] != [None], "nobody owns the notice"
    assert (await world.claim(ada, code))["outcome"] == "complete"
    await world.records.append(message=_line("to ada"), is_nora=True,
                               delivery_status=DeliveryStatus.SENT)
    await world.arrives(_said("!!!unlink", 1_700_000_000_900))
    ada = await world.sign_in("ada", None, passkey=True)  # taking an account away ends sessions
    waits = await world.do(ada, "await_account")
    assert waits["outcome"] == "complete", waits
    assert await world.arrives(_said(ts=1_700_000_000_950)) == "link_step"
    again = CODE.findall(world.signal.sent[-1][1])[0]
    assert (await world.claim(ada, again))["outcome"] == "complete"


async def test_the_running_nora_answers_each_wait_once_with_where_she_is(
        world, caplog, monkeypatch):
    class Bridge:
        answering, asked = None, 0

        async def own_address(self) -> str:
            self.asked += 1
            return "+15550199999"

    bridge, world.found_at = Bridge(), None  # the process that holds the platforms, not the door
    deps = SimpleNamespace(link_holder=world.holder, registry=SimpleNamespace(
        adapters={"signal": bridge}, states={"signal": "live"}, is_live=lambda _: True))
    looks = 0

    async def pause(_seconds: float) -> None:
        nonlocal looks
        looks += 1
        if looks == 3:
            raise asyncio.CancelledError

    await say_where(deps)
    assert bridge.asked == 0, "nobody waits, and a bridge was asked"
    ada, op_id = await world.newcomer("ada"), str(uuid4())
    assert (await world.do(ada, "await_account", op_id=op_id))["makes_codes"] is None
    with pytest.raises(asyncio.CancelledError):
        await say_where_forever(deps, sleep=pause)
    said = await world.do(ada, "await_account", op_id=op_id)
    assert (said["makes_codes"], said["reach"]) == (
        True, [{"platform": "signal", "account": "+15550199999"}])
    assert bridge.asked == 1
    assert "+15550199999" not in caplog.text

    async def loaded(*_: Any) -> Any:
        raise AssertionError("an answered wait or another operation was looked at")

    monkeypatch.setattr(world.bindings, "incomplete_operations", loaded)
    monkeypatch.setattr(world.bindings, "person", loaded)
    await say_where(deps)


class _Delivery:
    """Platforms that take everything, and what each chat was told."""

    def __init__(self) -> None:
        self.told: list[tuple[str, str]] = []

    async def reaches(self, account: Any, conversation_id: str | None = None) -> bool:
        return account.platform == (
            "whatsapp" if conversation_id is None else "telegram") and account.person_id != "gus"

    async def deliver(self, holder: Any, said: str) -> bool:
        self.told.append((holder.person_id, said))
        return True

    async def told_in(self, account: Any, conversation_id: str, text: str) -> bool:
        self.told.append((conversation_id, text))
        return True


async def _claimed(world: ChatWorld, name: str = "Synthetic Newcomer") -> None:
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    await world.arrives(_said(sender_name=name))
    await world.claim(ada, CODE.findall(world.signal.sent[-1][1])[0])


async def test_the_chat_is_told_once_that_it_is_done_and_how_it_is_undone(world):
    await _claimed(world)
    delivery = _Delivery()
    await world.sender(delivery).send_owed()
    await world.sender(delivery).send_owed()
    [(room, text)] = delivery.told
    assert room == NUMBER and "!!!unlink" in text


async def test_everybody_else_who_manages_is_told_once_and_nobody_other(world):
    for number, person in enumerate(("ben", "cleo", "dan", "eve"), 10):
        await world.account(person, Identifier("whatsapp", "phone", f"+155501000{number}"))
    for manager in ("ben", "cleo", "eve"):
        await world.manage(manager)
    await world.bindings.set_lifecycle(person_id="eve", lifecycle=PersonLifecycle.SUSPENDED)
    await world.newcomer("fay")  # who manages, and has no chat to be told in
    await _claimed(world, name="[Ada](https://bad.example)")
    delivery = _Delivery()
    await world.sender(delivery).send_owed()
    await world.sender(delivery).send_owed()
    others = [(who, text) for who, text in delivery.told if who != NUMBER]
    assert sorted(who for who, _ in others) == ["ben", "cleo"]
    assert all("Ada added" in text and "Signal ending in 4567" in text and "bad.example" not in text
               for _, text in others)


async def test_a_manager_is_told_on_telegram_and_the_log_says_who_can_be_told_nowhere(
        world, caplog):
    for person, *accounts in (
            ("ben", Identifier("telegram", "user_id", "2002")),
            ("cleo", Identifier("discord", "user_id", "3003")),
            ("dan", Identifier("telegram", "user_id", "2004"),
             Identifier("whatsapp", "phone", "+15550100011"))):
        for account in accounts:
            await world.account(person, account)
        await world.manage(person)
    await world.newcomer("fay")
    await _claimed(world)
    delivery = _Delivery()
    sender = world.sender(delivery)
    await sender.send_owed()
    await sender.send_owed()
    told = [who for who, text in delivery.told if "added a first chat" in text]
    assert sorted(told) == ["2002", "dan"]
    said = [one.getMessage() for one in caplog.records if "no chat where" in one.getMessage()]
    assert len(said) == 2, "cleo and fay, once each"
    assert not any(name in line for line in said for name in ("cleo", "fay", "3003"))


async def test_the_real_sender_reaches_a_manager_on_telegram_in_their_own_chat(world, caplog):
    await world.account("ben", Identifier("telegram", "user_id", "2002"))
    await world.manage("ben")
    await _claimed(world)
    telegram = _Chat()
    telegram.platform, telegram.health = "telegram", _well
    world.notices._adapters = {"signal": world.signal, "telegram": telegram}
    await world.sender().send_owed()
    [(target, text)] = telegram.sent
    assert (target.conversation_id, target.conversation_type) == ("2002", "dm")
    assert "Ada added a first chat" in text


async def test_a_claim_undone_before_it_was_told_is_not_told_as_done(world):
    await _claimed(world)
    await world.arrives(_said("!!!unlink", 1_700_000_000_900))
    delivery = _Delivery()
    await world.sender(delivery).send_owed()
    assert delivery.told == []


async def test_a_chat_claimed_again_by_somebody_else_is_told_of_the_last_claim_alone(world):
    await _claimed(world)
    await world.arrives(_said("!!!unlink", 1_700_000_000_900))
    ben = await world.newcomer("ben")
    await world.do(ben, "await_account")
    await world.arrives(_said(ts=1_700_000_000_950))
    done = await world.claim(ben, CODE.findall(world.signal.sent[-1][1])[0])
    assert done["outcome"] == "complete", done
    delivery = _Delivery()
    await world.sender(delivery).send_owed()
    assert [who for who, text in delivery.told if "now yours" in text] == [NUMBER]


async def test_the_real_sender_writes_in_the_chat_whatever_the_account_may_do(world):
    await _claimed(world)
    world.signal.health = _well
    await world.sender().send_owed()
    assert "now yours" in world.signal.sent[-1][1]
    assert world.signal.sent[-1][0].conversation_id == NUMBER


async def _well() -> AdapterHealth:
    return AdapterHealth("telegram", connected=True)


def _raw(**fields: Any) -> NormalizedMessage:
    return _said(platform="whatsapp", raw=fields, sender_id="x")


@pytest.mark.parametrize("message, held", [
    (_said(), {("phone", NUMBER), ("uuid", UUID_ID)}),
    (_raw(sender_phone="+15550104567", sender_lid="100000000011"),
     {("phone", NUMBER), ("lid", "100000000011")}),
    (_raw(sender_phone="15550104567:3@s.whatsapp.net", sender_lid="100000000011@lid"),
     {("phone", NUMBER), ("lid", "100000000011")}),
    (_raw(sender_phone=None, sender_lid="100000000011"), {("lid", "100000000011")}),
    (_said(platform="telegram", sender_id="2002"), {("user_id", "2002")}),
    (_said(platform="discord", sender_id="3003"), {("user_id", "3003")}),
    (_said(platform="instagram", sender_id="4004"), {("fbid", "4004")})])
def test_a_chat_is_known_by_every_id_its_platform_proved(message, held) -> None:
    chat = private_chat(message)
    assert chat is not None
    assert {(one.kind, one.value) for one in chat.identifiers} == held
    assert {one.platform for one in chat.identifiers} == {message.platform}


@pytest.mark.parametrize("message", [
    _raw(), _raw(sender_phone="not a number"), _said(raw={}),
    _said(platform="telegram", sender_id=""), _said(platform="portal")])
def test_a_message_that_proves_nobody_is_no_chat(message) -> None:
    assert private_chat(message) is None
