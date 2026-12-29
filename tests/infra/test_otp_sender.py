"""A code request is recorded by whoever takes it and sent by the process holding the platform,
against real Postgres: one sender, once, across processes, is decided by `otp_claim`'s primary
key and the caps by a per-person lock, and a double would re-implement the statements under test.
Each process is its own `OtpService` on its own engine.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.api import build_public_door, public_routes
from nora.app.otp import OtpService
from nora.doctrine.loader import DoctrineStore
from nora.domain.actions import ActionOwner
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.otp import CAPS_LOCK, SqlOtpStore
from nora.infra.sql.schema import MESSAGES, OTP_ATTEMPT, OTP_CHALLENGE, OTP_CLAIM
from nora.obs.metrics import Metrics
from nora.people import AccountSessions, CodeSignIn
from nora.persons import Persons
from nora.platform.bridge.actions import validate_owner
from nora.testing.fakes import FakeAdapter
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry
from nora.testing.records import FakeRecordStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.session_opener import FakeSessionOpener
from nora.testing.sign_in_codes import CODE_PLATFORMS, every_platform_well
from tests.test_doctrine_loader import write

T0 = datetime(2026, 10, 5, 9, 0, tzinfo=UTC)
PERSON, ACCOUNT = "generated-person", "generated-account"
PHONE = Identifier("signal", "phone", "+85290000101")
ACI = Identifier("signal", "uuid", "a1000001-0000-4000-8000-000000000001")
OTHER = Identifier("signal", "phone", "+85290000102")
PORTAL_ORIGIN = "https://portal.example"
_CODE = re.compile(r"\b(\d{6})\b")


class _Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class _Gated(FakeBindingStore):
    """The binding store, with every account lookup held until `opened` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.opened = asyncio.Event()
        self.opened.set()

    async def resolve(self, platform: str, value: str) -> Any:
        await self.opened.wait()
        return await super().resolve(platform, value)


class _Dying(FakeAdapter):
    """A platform that takes the message and never answers: the sender dies holding it."""

    def __init__(self) -> None:
        super().__init__()
        self.taken: list[str] = []
        self.holding = asyncio.Event()

    async def send(self, target: Any, text: str, *args: Any, **kwargs: Any) -> Any:
        self.taken.append(text)
        self.holding.set()
        await asyncio.Event().wait()


async def every_row(engine: Any) -> str:
    """The text of every row of every table, to search for what must not be there."""
    async with engine.connect() as conn:
        tables = (await conn.execute(sa.text(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))).scalars().all()
        texts = [(await conn.execute(sa.select(sa.func.coalesce(sa.func.string_agg(
            sa.literal_column("t::text"), "\n"), "")).select_from(
            sa.table(name).alias("t")))).scalar_one() for name in tables]
    return "\n".join(texts)


class _World:
    def __init__(self, url: str, tmp_path: Any) -> None:
        self.url = url
        self.clock = _Clock()
        self.metrics = Metrics()
        self.records = FakeRecordStore()
        self.bindings = _Gated()
        self.registry = FakeIdentityRegistry()
        self.engines: list[Any] = []
        doctrine = tmp_path / "doctrine"
        doctrine.mkdir()
        write(doctrine, "constraints.md", name="guardrails", order=40,
              body="# Guardrails\nBe kind.")
        self.doctrine = DoctrineStore(doctrine, canary="CANARY-1", display_name="Nora",
                                      metrics=self.metrics)

    def process(self, adapters: dict[str, Any] | None = None, *, url: str | None = None,
                lock_timeout_ms: int = 2000, nudges: Any = None) -> OtpService:
        """One process's `OtpService` on an engine of its own: a door holds no platform."""
        engine = create_sql_engine(url or self.url)
        self.engines.append(engine)
        return OtpService(
            store=SqlOtpStore(engine, lock_timeout_ms=lock_timeout_ms),
            persons=Persons(by_person={}, index={}),
            bindings=self.bindings, registry=self.registry, adapters=adapters or {},
            records=self.records, doctrine_store=self.doctrine, canary="CANARY-1",
            metrics=self.metrics, secret=b"generated-otp-storage-key",
            ttl=timedelta(minutes=5), max_attempts=3, max_per_hour=2, max_per_day=3,
            clock=self.clock, nudges=nudges,
        )

    async def admit(self, person: str, account: str, *identifiers: Identifier) -> None:
        await self.bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE),
            account=ManagedAccount(account, person, identifiers[0].platform,
                                   frozenset(identifiers), AccountState.BOUND))
        await self.registry.ensure_identity(external_id=person, traits={})

    async def every_row(self) -> str:
        return await every_row(self.engines[0])

    async def close(self) -> None:
        for engine in self.engines:
            await engine.dispose()


@pytest.fixture
async def world(clean_pg_url, tmp_path):
    made = _World(clean_pg_url, tmp_path)
    await made.admit(PERSON, ACCOUNT, PHONE, ACI)
    try:
        yield made
    finally:
        await made.close()


async def _record(door: OtpService, identifier: str = PHONE.value,
                  purpose: str = "sign_in", platform: str = "signal") -> str:
    challenge = uuid.uuid4()
    await door.record_request(challenge_id=challenge, identifier=identifier, platform=platform,
                              purpose=purpose)
    return str(challenge)


async def _claims(world: _World) -> list[str | None]:
    async with world.engines[0].connect() as conn:
        return list((await conn.execute(sa.select(OTP_CLAIM.c.code_hash))).scalars())


def _levels(caplog: Any) -> list[str]:
    return [record.levelname for record in caplog.records if record.name == "nora.app.otp"]


def _stop_after(ticks: int) -> Any:
    """A sleep that lets `send_forever` run `ticks` times, then stops it."""
    left = [ticks]

    async def sleep(_seconds: float) -> None:
        left[0] -= 1
        if not left[0]:
            raise asyncio.CancelledError
    return sleep


def _code(adapter: FakeAdapter) -> str:
    return _CODE.search(adapter.sent[-1][1]).group(1)


def _sign_in(world: _World, codes: OtpService) -> tuple[CodeSignIn, FakeSessionAuthority]:
    authority = FakeSessionAuthority()
    authority.admitted.add(PERSON)
    return CodeSignIn(codes=codes, opener=FakeSessionOpener(authority),
                      account_sessions=AccountSessions(world.bindings, world.registry),
                      platforms=CODE_PLATFORMS, well=every_platform_well), authority


async def test_a_door_without_platforms_records_and_nora_sends_a_code_that_signs_in(world):
    door, adapter = world.process(), FakeAdapter()
    nora = world.process({"signal": adapter})
    sign_in, _ = _sign_in(world, door)
    challenge = await _record(door)
    await door.send_waiting()
    assert adapter.sent == []
    await nora.send_waiting()
    target, _ = adapter.sent[-1]
    assert target.conversation_id == ACI.value
    outcome, opened = await sign_in.redeem(challenge_id=challenge, code=_code(adapter))
    assert outcome.status is OutcomeStatus.COMPLETE
    assert opened.session.external_id == PERSON


@pytest.mark.parametrize("platforms", [False, True], ids=["no-sender", "nora-sends-later"])
async def test_the_door_answers_alike_before_any_lookup_for_every_kind_of_account(
    world, aiohttp_client, platforms,
):
    """Known, unknown, suspended and capped: the same answer, given while every lookup waits."""
    await world.admit("generated-suspended", "generated-suspended-account", OTHER)
    await world.bindings.set_lifecycle(person_id="generated-suspended",
                                       lifecycle=PersonLifecycle.SUSPENDED)
    door, adapter = world.process(), FakeAdapter()
    capped = Identifier("signal", "phone", "+85290000103")
    await world.admit("generated-capped", "generated-capped-account", capped)
    for _ in range(2):
        await _record(door, capped.value)
    sign_in, authority = _sign_in(world, door)
    client = await aiohttp_client(build_public_door(
        routes=public_routes(bindings=world.bindings, sessions=authority), metrics=world.metrics,
        bindings=world.bindings, sessions=authority, sign_in=sign_in,
        portal_origin=PORTAL_ORIGIN))
    world.bindings.opened.clear()
    answers = []
    for account in (PHONE.value, "+85290000199", OTHER.value, capped.value):
        response = await client.post("/v1/sign-in/code", headers={"Origin": PORTAL_ORIGIN},
                                     json={"platform": "signal", "account": account})
        answers.append((response.status, sorted(await response.json())))
    assert answers == [(202, ["challenge_id"])] * 4
    world.bindings.opened.set()
    await sign_in.close()
    if platforms:
        await world.process({"signal": adapter}).send_waiting()
    assert len(adapter.sent) == (1 if platforms else 0)


async def test_two_senders_on_one_request_send_one_message(world):
    door = world.process()
    first, second = FakeAdapter(), FakeAdapter()
    await _record(door)
    await asyncio.gather(world.process({"signal": first}).send_waiting(),
                         world.process({"signal": second}).send_waiting())
    assert len(first.sent) + len(second.sent) == 1
    assert world.metrics.get("nora_otp_sends_total", platform="signal", outcome="sent") == 1


async def test_a_sender_that_dies_after_its_claim_is_not_followed_by_another(world):
    door, dying, other = world.process(), _Dying(), FakeAdapter()
    await _record(door)
    sending = asyncio.create_task(world.process({"signal": dying}).send_waiting())
    await dying.holding.wait()
    sending.cancel()
    await asyncio.gather(sending, return_exceptions=True)
    await world.process({"signal": other}).send_waiting()
    assert other.sent == []
    code = _CODE.search(dying.taken[-1]).group(1)
    assert code not in await world.every_row()
    assert all(code not in str(row) for row in world.records.rows)


async def test_a_guess_before_the_code_exists_is_refused_and_spends_none_of_its_attempts(world):
    door, adapter = world.process(), FakeAdapter()
    challenge = await _record(door)
    for guess in ("000000", "123456", "999999", "424242", "777777"):
        assert await door.verify_account(challenge_id=challenge, code=guess,
                                         purpose="sign_in") is None
    async with world.engines[0].connect() as conn:
        assert (await conn.execute(sa.select(sa.func.count()).select_from(OTP_ATTEMPT))
                ).scalar_one() == 0
    await world.process({"signal": adapter}).send_waiting()
    assert await door.verify_account(challenge_id=challenge, code=_code(adapter),
                                     purpose="sign_in") is not None


async def test_a_request_that_expires_before_a_sender_comes_is_never_sent(world):
    door, adapter = world.process(), FakeAdapter()
    await _record(door)
    world.clock.now = T0 + timedelta(minutes=5)
    await world.process({"signal": adapter}).send_waiting()
    assert adapter.sent == []
    assert world.metrics.get("nora_otp_sends_total", platform="signal", outcome="sent") == 0


async def test_with_no_sender_nothing_is_sent_and_the_request_metric_says_so_namelessly(world):
    door = world.process()
    challenge = await _record(door)
    await door.send_waiting()
    rendered = world.metrics.render()
    assert world.metrics.get("nora_otp_requests_total", platform="signal",
                             outcome="recorded") == 1
    assert "nora_otp_sends_total{" not in rendered
    assert world.records.rows == []
    for name in (challenge, PERSON, ACCOUNT, PHONE.value, ACI.value):
        assert name not in rendered


@pytest.mark.parametrize("change", ["revoked", "suspended", "revision", "registry"])
async def test_an_account_that_changed_after_the_request_is_sent_nothing(world, change):
    door, adapter = world.process(), FakeAdapter()
    await _record(door)
    if change == "revoked":
        await world.bindings.revoke_binding(account=PHONE)
    elif change == "suspended":
        await world.bindings.set_lifecycle(person_id=PERSON,
                                           lifecycle=PersonLifecycle.SUSPENDED)
    elif change == "revision":
        account = world.bindings.accounts[ACCOUNT]
        world.bindings.accounts[ACCOUNT] = replace(account, revision=account.revision + 1)
    else:
        await world.registry.set_state(external_id=PERSON, active=False)
    sender = world.process({"signal": adapter})
    await sender.send_waiting()
    await sender.send_waiting()
    assert adapter.sent == []
    assert world.metrics.get("nora_otp_sends_total", platform="signal", outcome="changed") == 1


async def test_the_caps_hold_over_two_processes_asking_at_once(world):
    doors = (world.process(), world.process())
    await asyncio.gather(*(_record(doors[i % 2]) for i in range(6)))
    async with world.engines[0].connect() as conn:
        assert (await conn.execute(sa.select(sa.func.count()).select_from(OTP_CHALLENGE))
                ).scalar_one() == 2
    assert world.metrics.get("nora_otp_requests_total", platform="signal",
                             outcome="rate_limited") == 4


async def test_a_later_request_without_its_code_supersedes_an_earlier_code(world):
    door, adapter = world.process(), FakeAdapter()
    nora = world.process({"signal": adapter})
    earlier = await _record(door)
    await nora.send_waiting()
    code = _code(adapter)
    await _record(door)
    assert await door.verify_account(challenge_id=earlier, code=code, purpose="sign_in") is None


async def test_only_the_latest_of_two_waiting_requests_is_sent(world):
    door, adapter = world.process(), FakeAdapter()
    await _record(door)
    latest = await _record(door)
    await world.process({"signal": adapter}).send_waiting()
    assert len(adapter.sent) == 1
    assert await door.verify_account(challenge_id=latest, code=_code(adapter),
                                     purpose="sign_in") is not None


async def test_the_bridge_takes_a_code_send_only_for_a_request_whose_code_was_claimed(world):
    world.clock.now = datetime.now(UTC)
    door, engine = world.process(), world.engines[0]
    store = SqlOtpStore(engine)

    async def pending(challenge: str) -> str:
        async with engine.begin() as conn:
            await conn.execute(sa.insert(MESSAGES).values(
                platform="signal", conversation_id=ACI.value, conversation_type="dm",
                sender_id="generated-nora", ts=1, body="pending body", is_nora=1,
                delivery_status="pending", raw_json=json.dumps({"tag_id": f"otp-{challenge}"})))
        return challenge

    async def verdict(challenge: str) -> bool:
        async with engine.begin() as conn:
            return (await validate_owner(
                conn, platform="signal", account_key="generated",
                owner=ActionOwner(kind="otp_challenge", id=challenge), target_id=ACI.value)).ok

    closed = await pending(await _record(door))
    assert await store.claim(challenge_id=uuid.UUID(closed), code_hash=None, now=world.clock.now)
    assert await verdict(closed) is False
    challenge = await pending(await _record(door))
    assert await verdict(challenge) is False
    assert await store.claim(challenge_id=uuid.UUID(challenge), code_hash="a" * 64,
                             now=world.clock.now)
    assert await verdict(challenge) is True


async def test_a_full_round_leaves_no_code_or_name_in_logs_spans_metrics_or_rows(
    world, caplog, monkeypatch,
):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    door, adapter = world.process(), FakeAdapter()
    sign_in, _ = _sign_in(world, door)
    with caplog.at_level(logging.DEBUG):
        challenge = await _record(door)
        await world.process({"signal": adapter}).send_waiting()
        code = _code(adapter)
        outcome, opened = await sign_in.redeem(challenge_id=challenge, code=code)
    assert outcome.status is OutcomeStatus.COMPLETE
    spans = repr([(span.name, dict(span.attributes or {}), [e.attributes for e in span.events])
                  for span in exporter.get_finished_spans()])
    rendered = world.metrics.render()
    rows = await world.every_row()
    assert challenge in rows and code not in rows
    assert all(code not in str(row) for row in world.records.rows)
    for secret in (code, challenge, PERSON, ACCOUNT, PHONE.value, ACI.value, opened.token):
        assert secret not in caplog.text
        assert secret not in spans
        assert secret not in rendered
    provider.shutdown()


async def test_an_account_check_that_cannot_be_made_claims_nothing_and_the_request_waits(
    world, caplog, exported_spans,
):
    door, adapter = world.process(), FakeAdapter()
    sender = world.process({"signal": adapter})
    await _record(door)
    world.registry.down = True
    with caplog.at_level(logging.INFO, logger="nora.app.otp"):
        for _ in range(3):
            await sender.send_waiting()
        assert adapter.sent == [] and await _claims(world) == []
        world.registry.down = False
        await sender.send_waiting()
    assert len(adapter.sent) == 1
    assert world.metrics.get("nora_otp_sends_total", platform="signal",
                             outcome="unavailable") == 1
    rounds = [s for s in exported_spans.get_finished_spans() if s.name == "otp.send"]
    assert [(s.status.is_ok, s.attributes.get("error.type")) for s in rounds] == [
        (False, "unavailable")] * 3 + [(True, None)]
    assert _levels(caplog) == ["ERROR", "INFO"]


async def test_a_changed_account_is_closed_never_valid_and_not_looked_at_again(world):
    door, adapter = world.process(), FakeAdapter()
    sender = world.process({"signal": adapter})
    challenge = await _record(door)
    await world.bindings.set_lifecycle(person_id=PERSON, lifecycle=PersonLifecycle.SUSPENDED)
    await sender.send_waiting()
    await world.bindings.set_lifecycle(person_id=PERSON, lifecycle=PersonLifecycle.ACTIVE)
    await sender.send_waiting()
    assert adapter.sent == []
    assert await _claims(world) == [None]
    assert world.metrics.get("nora_otp_sends_total", platform="signal", outcome="changed") == 1
    assert await door.verify_account(challenge_id=challenge, code="123456",
                                     purpose="sign_in") is None


async def test_a_code_is_left_until_it_has_been_sent(world):
    door, sender = world.process(), world.process({"signal": FakeAdapter()})
    challenge = await _record(door)
    assert await sender.left(str(uuid.uuid4())) is None
    for named in (challenge, ""):
        assert await sender.left(named) == T0 + timedelta(seconds=1)
    await sender.send_waiting()
    assert await sender.left("") is None


async def test_a_late_send_says_how_long_is_left_not_the_whole_lifetime(world):
    door, adapter = world.process(), FakeAdapter()
    await _record(door)
    world.clock.now = T0 + timedelta(minutes=3)
    await world.process({"signal": adapter}).send_waiting()
    assert "It expires in 2 minutes." in adapter.sent[-1][1]


async def test_a_request_with_too_little_left_is_not_sent_and_lapses(world):
    door, adapter = world.process(), FakeAdapter()
    await _record(door)
    world.clock.now = T0 + timedelta(minutes=4, seconds=40)
    await world.process({"signal": adapter}).send_waiting()
    assert adapter.sent == [] and await _claims(world) == []


async def test_a_sender_holding_no_platform_says_so_once_and_stops(world, caplog):
    with caplog.at_level(logging.INFO, logger="nora.app.otp"):
        await world.process().send_forever(interval_seconds=0, sleep=_stop_after(3))
    assert _levels(caplog) == ["WARNING"]


async def test_a_database_outage_is_logged_once_not_every_tick(world, caplog):
    sender = world.process({"signal": FakeAdapter()},
                           url="postgresql+asyncpg://generated@127.0.0.1:1/generated")
    with caplog.at_level(logging.INFO, logger="nora.app.otp"), \
            pytest.raises(asyncio.CancelledError):
        await sender.send_forever(interval_seconds=0, sleep=_stop_after(3))
    assert _levels(caplog) == ["ERROR"]


async def test_a_caps_lock_held_too_long_answers_unavailable_and_records_nothing(world):
    door = world.process(lock_timeout_ms=100)
    holder = create_sql_engine(world.url)
    world.engines.append(holder)
    async with holder.connect() as conn:
        await conn.execute(sa.select(sa.func.pg_advisory_lock(
            sa.func.hashtextextended(CAPS_LOCK + PERSON, 0))))
        await _record(door)
    assert world.metrics.get("nora_otp_requests_total", platform="signal",
                             outcome="unavailable") == 1
    async with world.engines[0].connect() as conn:
        assert (await conn.execute(sa.select(sa.func.count()).select_from(OTP_CHALLENGE))
                ).scalar_one() == 0


async def test_a_signal_sender_leaves_a_whatsapp_request_alone(world):
    phone = Identifier("whatsapp", "phone", "+85290000104")
    await world.admit("generated-whatsapp", "generated-whatsapp-account", phone)
    door, signal, whatsapp = world.process(), FakeAdapter(), FakeAdapter()
    whatsapp.platform = "whatsapp"
    await _record(door, phone.value, platform="whatsapp")
    await world.process({"signal": signal}).send_waiting()
    assert signal.sent == [] and await _claims(world) == []
    await world.process({"whatsapp": whatsapp}).send_waiting()
    assert whatsapp.sent[-1][0].conversation_id == "85290000104@s.whatsapp.net"


async def test_a_claim_on_an_expired_or_superseded_request_takes_nothing(world):
    door = world.process()
    store = SqlOtpStore(world.engines[0])
    first, second = await _record(door), await _record(door)
    assert not await store.claim(challenge_id=uuid.UUID(first), code_hash="a" * 64, now=T0)
    assert not await store.claim(challenge_id=uuid.UUID(second), code_hash="b" * 64,
                                 now=T0 + timedelta(minutes=5))
    assert await store.claim(challenge_id=uuid.UUID(second), code_hash="b" * 64, now=T0)


async def test_more_requests_than_one_batch_are_all_sent_over_two_ticks(world):
    door, adapter = world.process(), FakeAdapter()
    for n in range(17):
        aci = Identifier("signal", "uuid", str(uuid.uuid5(uuid.NAMESPACE_URL, f"generated-{n}")))
        await world.admit(f"generated-batch-{n}", f"generated-batch-account-{n}", aci)
        await _record(door, aci.value)
    sender = world.process({"signal": adapter})
    await sender.send_waiting()
    assert len(adapter.sent) == 16
    await sender.send_waiting()
    assert len({target.conversation_id for target, _ in adapter.sent}) == 17


async def test_a_request_with_less_than_the_floor_left_is_not_offered_to_a_sender(world):
    await _record(world.process())
    store = SqlOtpStore(world.engines[0])
    late = T0 + timedelta(minutes=4, seconds=40)
    offered = [await store.unclaimed(now=late, floor=floor, platforms=["signal"], limit=16)
               for floor in (timedelta(seconds=30), timedelta(0))]
    assert [len(requests) for requests in offered] == [0, 1]


class _Slow(FakeAdapter):
    """A platform whose every send takes the clock forward by `takes`."""

    def __init__(self, clock: _Clock, takes: timedelta) -> None:
        super().__init__()
        self.clock, self.takes = clock, takes

    async def send(self, target: Any, text: str, *args: Any, **kwargs: Any) -> Any:
        sent = await super().send(target, text, *args, **kwargs)
        self.clock.now += self.takes
        return sent


async def test_a_request_whose_time_runs_low_during_a_batch_is_not_sent(world):
    await world.admit("generated-other", "generated-other-account", OTHER)
    door = world.process()
    await _record(door)
    late = await _record(door, OTHER.value)
    adapter = _Slow(world.clock, timedelta(minutes=4, seconds=40))
    await world.process({"signal": adapter}).send_waiting()
    assert len(adapter.sent) == 1
    assert await door.verify_account(challenge_id=late, code="123456", purpose="sign_in") is None
    assert len(await _claims(world)) == 1
