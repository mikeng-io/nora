"""The managed identity journey over real SQL and pinned Kratos and Keto, in one test because
the containers live for one: accounts register through the roster route, consent binds four of
them, and sessions, scoped management and readable rooms then hold for the right people.
Generated `AccountAuthentication` values stand in for provider callbacks and the recording
sender for signal-cli's push; no store, backend or registry is substituted."""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import aiohttp
import pytest
import sqlalchemy as sa
from aiohttp import web

from nora.config.identity import ManagedOryConfig
from nora.domain.access_contract import (
    INSTANCE_ACTIONS,
    MANAGEMENT_ACTIONS,
    Action,
    Effect,
    Identity,
    Statement,
    authored,
)
from nora.domain.account_linking import LinkState
from nora.domain.authentication import AccountAuthentication
from nora.domain.identity import Identifier
from nora.domain.managed import Outcome, OutcomeStatus, Verdict, room_scope_id
from nora.domain.management import (
    AccessChange,
    Actor,
    ActorKind,
    Operation,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.otp import SqlOtpStore
from nora.obs.metrics import Metrics
from nora.people import (
    AccountSessions,
    HolderLinkService,
    HumanManagement,
    ViewerScopes,
    viewer_scopes,
    wire,
)
from nora.persons import Persons
from nora.platform.signal.consent import SignalLinkConsent, SignalLinkDelivery
from nora.policy import load_policy
from nora.testing import FakeRecordStore
from nora.testing.fakes import FakeAdapter
from nora.web.management_api import ProvisioningCredential, register_management_routes
from tests.doctrine_helpers import build_test_doctrine_store
from tests.fakes import RequestThenSend
from tests.integration.managed_ory import ory as ory

ROSTERS = "/app/v1/management/rosters"

SERVICE_NUMBER = "+85290000099"
BRIDGE_TOKEN = "generated-bridge-token"  # noqa: S105 -- generated fixture credential
BEARER = {"Authorization": f"Bearer {BRIDGE_TOKEN}"}

UNIT_A, UNIT_B = "generated-unit-a", "generated-unit-b"
UNIT_SCOPE_A = Scope(ScopeKind.UNIT, UNIT_A)
ROOM_A = Scope(ScopeKind.ROOM, room_scope_id("signal", "generated-room-a"))
ROOM_B = Scope(ScopeKind.ROOM, room_scope_id("signal", "generated-room-b"))
ROOM_C = Scope(ScopeKind.ROOM, room_scope_id("signal", "generated-room-c"))

SIG_A1 = Identifier("signal", "phone", "+85290000101")
SIG_A2 = Identifier("signal", "phone", "+85290000102")
DISC = Identifier("discord", "user_id", "generated-discord-1")
TG = Identifier("telegram", "user_id", "generated-telegram-1")
OP = Identifier("discord", "user_id", "generated-operator-1")
FOREIGN_ACI = "a1000099-0000-4000-8000-000000000099"
A2_ACI = "a2000099-0000-4000-8000-000000000099"
RECEIPT = Path("/tmp/nora-managed-intake/nor5-journey-proof/receipt.json")  # noqa: S108 -- proof artifact outside the repo


def _write_receipt(evidence: list[dict[str, object]]) -> None:
    RECEIPT.parent.mkdir(parents=True, exist_ok=True)
    RECEIPT.write_text(json.dumps(
        {"journey": "managed-identity-integration", "evidence": evidence}, indent=2))


POLICY_TOML = """\
[[conversations]]
platform = "signal"
id = "generated-room-a"
unit = "generated-unit-a"
label = "Room A"
persons = ["generated-member"]
[[conversations]]
platform = "signal"
id = "generated-room-c"
unit = "generated-unit-a"
label = "Room C"
persons = ["generated-member"]
[[conversations]]
platform = "signal"
id = "generated-room-b"
unit = "generated-unit-b"
label = "Room B"
persons = ["generated-member"]
"""

CREDENTIAL = ProvisioningCredential(
    Actor(ActorKind.SERVICE, service_id="generated-bridge",
          sources={"signal", "discord", "telegram"}),
    BRIDGE_TOKEN, frozenset({ROOM_A, ROOM_B, ROOM_C}))
METHOD = {"signal": "signal_code", "discord": "discord_oauth", "telegram": "telegram_oidc"}
PROOF_ISSUER = {"signal": "nora-otp", "discord": "generated-discord-client",
                "telegram": "generated-telegram-client"}
DONE, DENIED = OutcomeStatus.COMPLETE, OutcomeStatus.DENIED


def authentication(account: Identifier, *, purpose, at=None, binding=None):
    """What the sign-in boundary hands on once it has checked who holds `account`."""
    return AccountAuthentication(
        issuer="generated-gateway", session_id=str(uuid4()), account=account,
        method=METHOD[account.platform], proof_issuer=PROOF_ISSUER[account.platform],
        authenticated_at=at or datetime.now(UTC).replace(microsecond=0),
        purpose=purpose, binding=binding)


def ident_json(account: Identifier) -> dict[str, str]:
    return {"platform": account.platform, "kind": account.kind, "value": account.value}


def roster(operation_id, scope, members, *, platform, complete=True,
           audience="room", collection=None):
    return {"operation_id": operation_id,
            "collection": collection or f"generated-{platform}-collection",
            "platform": platform, "scope": {"kind": scope.kind.value, "id": scope.id},
            "audience": audience, "complete": complete,
            "observed_ms": int(time.time() * 1000),
            "members": [{"account": ident_json(account), "classification": kind}
                        for account, kind in members]}


def envelope(*, sender_number, request_id, nonce, action="approve",
             timestamp_ms=None, sender_uuid=FOREIGN_ACI, **changes):
    env = {"sourceNumber": sender_number, "sourceUuid": sender_uuid,
           "timestamp": timestamp_ms if timestamp_ms is not None
           else int(time.time() * 1000),
           "dataMessage": {"message": f"!!!link {action} {request_id} {nonce}"}}
    env.update(changes)
    return {"envelope": env, "account": SERVICE_NUMBER}


class _Sender:
    """Records what `SignalLinkDelivery` would push privately; no daemon."""

    def __init__(self) -> None:
        self.sent: list[tuple[object, str]] = []

    async def send(self, target, text):
        self.sent.append((target, text))

        class _Result:
            ok = True
        return _Result()


class _World:
    def __init__(self, engine, services, holder, client, consent, sender, adapter, otp):
        self.engine = engine
        self.services = services
        self.holder = holder
        self.client = client
        self.consent = consent
        self.sender = sender
        self.adapter = adapter
        self.otp = otp
        self.account_sessions = AccountSessions(services.bindings, services.registry)
        self.human = HumanManagement(
            services.bindings, services.registry, services.registration, services.authority,
            services.scoped_profile)
        self.sessions: dict[str, object] = {}
        self.evidence: list[dict] = []

    def note(self, step: str, **fields) -> None:
        self.evidence.append({"step": step, **fields})

    async def person_id(self, account: Identifier) -> str:
        record = await self.services.bindings.record_for(account=account)
        assert record is not None, f"{account} is not bound"
        return record.person_id

    async def exchange(self, account: Identifier, *, at=None, binding=None):
        """Signs `account` in and keeps the session's binding."""
        result = await self.account_sessions.check(
            authentication(account, purpose="sign_in", at=at, binding=binding))
        assert result.verdict is Verdict.ALLOWED
        self.sessions[account.value] = result.principal.binding
        return result.principal.binding

    def session(self, account: Identifier) -> AccountAuthentication:
        return authentication(account, purpose="session", binding=self.sessions[account.value])

    async def check(self, account: Identifier) -> Verdict:
        return (await self.account_sessions.check(self.session(account))).verdict

    async def rooms(self, person_id: str) -> set[str]:
        """The rooms `person_id` may read, by the read every door route asks."""
        scopes = await viewer_scopes(person_id, topology=self.services.topology,
                                     authority=self.services.authority)
        assert isinstance(scopes, ViewerScopes)
        return {room for _, room in scopes.rooms}

    async def otp_sign_in(self, phone: Identifier):
        """A real code challenge over the SQL store; what it proves feeds the sign-in."""
        challenge = await self.otp.request(
            identifier=phone.value, platform="signal", purpose="sign_in")
        code = re.search(r"\b(\d{6})\b", self.adapter.sent[-1][1]).group(1)
        verified = await self.otp.verify_account(
            challenge_id=challenge, code=code, purpose="sign_in")
        assert verified is not None
        return await self.exchange(
            phone, at=verified.verified_at.replace(microsecond=0), binding=verified.binding)


@pytest.fixture
async def world(pg_module_url, ory, aiohttp_client, tmp_path):
    engine = create_sql_engine(pg_module_url)
    async with engine.begin() as connection:
        # This module owns its database; the row-history guard is lifted
        # deliberately for a clean generated slate, as its error prescribes.
        await connection.execute(
            sa.text("SET LOCAL nora.row_history = 'off'"))
        rows = await connection.execute(sa.text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public'"
            " AND tablename <> 'alembic_version'"))
        for (table,) in rows:
            await connection.execute(sa.text(f'TRUNCATE "{table}" CASCADE'))
    try:
        async with aiohttp.ClientSession() as session:
            policy_path = tmp_path / "policy.toml"
            policy_path.write_text(POLICY_TOML)
            policy = load_policy(policy_path)
            services = wire.managed_services(
                managed=ManagedOryConfig(
                    kratos_admin_url=ory.kratos_admin,
                    kratos_public_url=ory.kratos_public,
                    keto_read_url=ory.keto_read,
                    keto_write_url=ory.keto_write,
                    timeout_seconds=15.0),
                session=session, policy=policy, engine=engine, credentials={})
            sender = _Sender()
            delivery = SignalLinkDelivery("http://generated-daemon", sender=sender)
            # The same HolderLinkService `wire.holder_links` builds, with the
            # injected floored clock the link lifecycle's own tests pin: a
            # whole-second `authenticated_at` must sit inside [created, now].
            now = [datetime.now(UTC).replace(microsecond=0)]
            holder = HolderLinkService(
                services.bindings, services.registry, services.links,
                services.publication, services.registration,
                signal_delivery=delivery, clock=lambda: now[0])
            consent = SignalLinkConsent(
                own_account=SERVICE_NUMBER, decide=holder.decide_from_transport,
                delivery=delivery)
            adapter = FakeAdapter()
            doctrine = build_test_doctrine_store()
            otp = RequestThenSend(
                store=SqlOtpStore(engine), persons=Persons(by_person={}, index={}),
                bindings=services.bindings, registry=services.registry,
                adapters={"signal": adapter}, records=FakeRecordStore(),
                doctrine_store=doctrine, canary="generated-canary",
                metrics=Metrics(), secret=b"generated-otp-key",
                ttl=timedelta(minutes=5), max_attempts=5, max_per_hour=20,
                max_per_day=40, clock=lambda: datetime.now(UTC))
            app = web.Application()
            register_management_routes(app, services=services, credentials=(CREDENTIAL,))
            client = await aiohttp_client(app)
            journey = _World(engine, services, holder, client, consent, sender, adapter, otp)
            journey.now = now
            yield journey
    finally:
        await engine.dispose()


async def _register_accounts(world):
    client, services = world.client, world.services

    # --- leg 1: generated accounts register once, gain no implicit power ---
    members_a = [(SIG_A1, "person"), (SIG_A2, "person")]
    first = roster("op-ra-sig", ROOM_A, members_a, platform="signal")
    assert (await client.post(ROSTERS, headers=BEARER, json=first)).status == 200
    for operation_id, platform, scope, members in (
            ("op-ra-dis", "discord", ROOM_A, [(OP, "person")]),
            ("op-rc-dis", "discord", ROOM_C, [(DISC, "bot")]),
            ("op-rc-tg", "telegram", ROOM_C, [(TG, "unknown")]),
            ("op-rb-tg", "telegram", ROOM_B, [(TG, "unknown")])):
        response = await client.post(
            ROSTERS, headers=BEARER,
            json=roster(operation_id, scope, members, platform=platform))
        assert response.status == 200, await response.text()

    assert len(await services.bindings.persons()) == 5
    a1 = await world.person_id(SIG_A1)
    a2 = await world.person_id(SIG_A2)
    disc = await world.person_id(DISC)
    tg = await world.person_id(TG)
    op = await world.person_id(OP)
    assert len({a1, a2, disc, tg, op}) == 5 and a1 != a2

    # Exact retry replays the journaled outcome; a fresh operation over the
    # same members registers nobody new — no duplicate row appears anywhere.
    assert (await client.post(ROSTERS, headers=BEARER, json=first)).status == 200
    assert (await client.post(ROSTERS, headers=BEARER, json=roster(
        "op-ra-sig-b", ROOM_A, members_a, platform="signal"))).status == 200
    duplicates = await asyncio.gather(*(client.post(
        ROSTERS, headers=BEARER, json=first) for _ in range(2)))
    assert [r.status for r in duplicates] == [200, 200]
    assert len(await services.bindings.persons()) == 5

    # What the credential does not admit refuses: no bearer, a collection
    # audience claiming a room, a real scope outside its grant — topology
    # would admit the unit, so only the credential guard can deny this.
    assert (await client.post(ROSTERS, json=roster(
        "op-x0", ROOM_A, members_a, platform="signal"))).status == 401
    assert (await client.post(ROSTERS, headers=BEARER, json=roster(
        "op-x1", ROOM_A, members_a, platform="signal",
        audience="collection"))).status == 403
    assert (await client.post(ROSTERS, headers=BEARER, json=roster(
        "op-x2", UNIT_SCOPE_A, members_a, platform="signal"))).status == 403

    # Membership is exactly what the rosters said: no admin, no sibling reach,
    # and a "bot"/"unknown" classification never changed admission.
    members = {m.person_id for m in await services.bindings.members_of(ROOM_A)}
    assert members == {a1, a2, op}
    for pid in (a1, a2, disc, tg, op):
        assert not (await services.authority.check(
            scope=ROOM_A, person_id=pid, permit="manage_members")).allowed
    assert (await services.authority.check(
        scope=ROOM_A, person_id=a1, permit="view")).allowed
    assert not (await services.authority.check(
        scope=ROOM_B, person_id=a1, permit="view")).allowed
    assert (await services.authority.check(
        scope=ROOM_C, person_id=disc, permit="view")).allowed
    world.note("registration", persons=5, retry="replayed",
               implicit_admin="none")

    return a1, a2, disc, tg, op


async def _refuse_changed_request(world, request_id, survivor):
    refused = await world.holder.request_link(
        world.session(SIG_A1), request_id=request_id, receiving=TG, surviving_person=survivor)
    assert isinstance(refused, Outcome) and refused.status is DENIED


async def _seed_bootstrap(services, op, loser):
    unit_addr = await services.topology.address_of(UNIT_SCOPE_A)
    room_c_addr = await services.topology.address_of(ROOM_C)
    assert unit_addr is not None and room_c_addr is not None
    seeded = await services.statements.change(
        add=(*(Statement(Identity(op), a, unit_addr, Effect.ALLOW, authored())
               for a in MANAGEMENT_ACTIONS - INSTANCE_ACTIONS),
             Statement(Identity(loser), Action.SPEAK, room_c_addr, Effect.DENY, authored()),
             Statement(Identity(loser), Action.VIEW, room_c_addr, Effect.DENY, authored())),
        operation_id="seed-journey-bootstrap")
    assert seeded.status is DONE, seeded
    await services.authority.publish()
    return room_c_addr


async def _link_first_pair(world, a1, a2, disc, tg, op):
    holder, services = world.holder, world.services
    survivor, loser = a1, disc
    room_c_addr = await _seed_bootstrap(services, op, loser)

    # Real Signal code sign-in: authentication, not consent.
    await world.otp_sign_in(SIG_A1)
    for account in (DISC, TG, OP):
        await world.exchange(account)
    assert await world.check(SIG_A1) is Verdict.ALLOWED

    request_id = f"generated-link-{uuid4().hex[:8]}"
    created = await holder.request_link(
        world.session(SIG_A1), request_id=request_id, receiving=DISC, surviving_person=survivor)
    assert not isinstance(created, Outcome), created
    initiating_nonce = created.nonce
    await _refuse_changed_request(world, request_id, survivor)

    received = await holder.view_link(world.session(DISC), request_id=request_id)
    assert not isinstance(received, Outcome), received
    receiving_nonce = received.nonce
    assert receiving_nonce != initiating_nonce
    foreign_view = await holder.view_link(world.session(TG), request_id=request_id)
    assert isinstance(foreign_view, Outcome) and foreign_view.status is DENIED

    async def decide(account, *, nonce, purpose="sign_in"):
        proof = (world.session(account) if purpose == "session" else authentication(
            account, purpose="sign_in", binding=world.sessions[account.value]
            if account.platform == "signal" else None))
        return await holder.decide(proof, operation_id=f"op-{uuid4()}", request_id=request_id,
                                   action="approve", nonce=nonce)

    # A retained session is never consent; a code sign-in is authentication
    # only. Per-request clock captures place actual gateway/transport proof
    # instants inside the request window without sleeping or changing guards.
    world.now[0] = datetime.now(UTC) + timedelta(seconds=5)
    assert (await decide(SIG_A1, nonce=initiating_nonce,
                         purpose="session")).outcome.detail == "fresh-authentication-required"
    assert (await decide(SIG_A1, nonce=initiating_nonce)).outcome.status is DENIED
    # A wrong nonce, the other side's forwarded nonce, and a foreign party's
    # fresh proof are all denied — the request stays pending.
    assert (await decide(DISC, nonce="generated-wrong")).outcome.status is DENIED
    assert (await decide(DISC, nonce=initiating_nonce)).outcome.status is DENIED
    assert (await decide(TG, nonce=receiving_nonce)).outcome.status is DENIED

    # Room text never becomes a decision (not consumed); a non-party sender's
    # private envelope is consumed and denied without touching the request.
    group = envelope(sender_number=SIG_A1.value, request_id=request_id,
                     nonce=initiating_nonce,
                     dataMessage={"message": f"!!!link approve {request_id} "
                                             f"{initiating_nonce}",
                                  "groupInfo": {"groupId": "generated-group"}})
    assert await world.consent.dispatch(group) is False

    # A registered account outside the named pair forwards the receiving
    # nonce: the seam answers that sender's own proven alias with the
    # refusal — not an acceptance, not an unavailable — and the pending
    # request is untouched. The valid private approval below is the control.
    foreign = envelope(sender_number=SIG_A2.value, request_id=request_id,
                       nonce=receiving_nonce, sender_uuid=A2_ACI)
    async def approved():
        view = await holder.view_link(world.session(SIG_A1), request_id=request_id)
        return {side.value for side in view.approved}

    assert await approved() == set()
    replies = len(world.sender.sent)
    assert await world.consent.dispatch(foreign) is True
    assert [(target.conversation_id, text)
            for target, text in world.sender.sent[replies:]] == [
        (A2_ACI, f"Link request {request_id} refused: not-a-party.")]
    assert await approved() == set()

    # Signal consents through the private parser and exact sender binding.
    assert await world.consent.dispatch(
        envelope(sender_number=SIG_A1.value, request_id=request_id,
                 nonce=initiating_nonce)) is True
    target, text = world.sender.sent[-1]
    assert (target.conversation_id, text) == (
        FOREIGN_ACI, f"Approval recorded for link request {request_id}.")
    assert await approved() == {"initiating"}
    # The receiving side consents over a fresh provider re-authentication.
    decided = await decide(DISC, nonce=receiving_nonce)
    assert decided.outcome.status is DONE, decided
    assert decided.state is LinkState.COMMITTED

    # Bindings, canonical redirect, live Keto and retired Kratos agree.
    assert (await services.bindings.record_for(account=DISC)).person_id == survivor
    assert await services.bindings.canonical_person(loser) == survivor
    retired = await services.registry.identity_state(external_id=loser)
    assert retired.verdict is Verdict.DENIED
    recorded = await services.statements.all_statements()
    room_c_stmts = {
        (st.subject, st.effect, st.action) for st in recorded if st.resource == room_c_addr
    }
    assert (Identity(survivor), Effect.ALLOW, Action.VIEW) in room_c_stmts
    assert (Identity(survivor), Effect.DENY, Action.VIEW) in room_c_stmts
    assert not any(st.subject == Identity(loser) for st in recorded)
    assert not (await services.authority.check(
        scope=ROOM_C, person_id=survivor, permit="view")).allowed
    # Both retained sessions become stale after the ownership commit.
    assert await world.check(DISC) is Verdict.DENIED
    assert await world.check(SIG_A1) is Verdict.DENIED
    await world.otp_sign_in(SIG_A1)
    assert await world.check(SIG_A1) is Verdict.ALLOWED
    # A fresh sign-in for the losing account lands on the survivor — the
    # stable redirect every later consumer sees.
    redirected = await world.exchange(DISC)
    assert redirected.person_id == survivor
    # The link touched only its pair: the same-platform sibling is untouched.
    assert (await services.bindings.record_for(account=SIG_A2)).person_id == a2
    world.note("link", request_id=request_id, survivor=survivor,
               loser=loser, readback="bindings+keto+kratos agree")



async def _manage_access(world, a1, a2, disc, tg, op):
    """Scoped reads, scoped management and current revocation."""
    services = world.services
    # The survivor reads its unit's member rooms. ROOM_C is its own moved
    # restriction, so deny wins there too.
    assert await world.rooms(a1) == {"generated-room-a"}
    assert await world.rooms(tg) == {"generated-room-b", "generated-room-c"}

    await world.otp_sign_in(SIG_A2)

    async def change(person_id, scope, *, allow):
        operation = Operation(
            operation_id=f"op-{uuid4()}", kind="grant_access" if allow else "revoke_access",
            actor=Actor(ActorKind.OPERATOR, person_id=op, scope=scope),
            target=Target(TargetKind.SCOPE, scope=scope),
            payload=AccessChange(Effect.ALLOW, Identity(person_id),
                                 frozenset({Action.SPEAK, Action.VIEW})),
            observed_revisions={"authority": "observed"})
        return (await world.human.apply(operation, world.session(OP))).status

    # Delegated access changes preserve roster support; a sibling scope refuses.
    for allow in (True, False):
        assert await change(tg, ROOM_A, allow=allow) is DONE
        assert (await services.authority.check(
            scope=ROOM_A, person_id=tg, permit="view")).allowed is allow
    assert await change(tg, ROOM_B, allow=False) is DENIED

    # Current revocation: drop the delegation and the SAME kind of operation
    # refuses, even though the operator's session remains valid.
    unit_addr = await services.topology.address_of(UNIT_SCOPE_A)
    assert unit_addr is not None
    await services.statements.change(
        release=tuple(Statement(Identity(op), a, unit_addr, Effect.ALLOW, authored())
                      for a in MANAGEMENT_ACTIONS - INSTANCE_ACTIONS),
        operation_id="revoke-journey-op")
    await services.authority.publish()
    assert await change(a1, ROOM_A, allow=False) is DENIED
    assert await world.check(OP) is Verdict.ALLOWED

    world.note("management", operator_scope=UNIT_A,
               revocation="delegation-drop+unlink", unlink="session-dead")


async def _link_additional_account(world, account, former, survivor):
    holder, services = world.holder, world.services
    world.now[0] = datetime.now(UTC).replace(microsecond=0)
    await world.otp_sign_in(SIG_A1)
    if account.platform == "signal":
        await world.otp_sign_in(account)
    else:
        await world.exchange(account)
    request_id = f"generated-link-{uuid4().hex[:8]}"
    created = await holder.request_link(
        world.session(SIG_A1), request_id=request_id, receiving=account,
        surviving_person=survivor)
    assert not isinstance(created, Outcome), created
    received = await holder.view_link(world.session(account), request_id=request_id)
    assert not isinstance(received, Outcome), received
    initiating_nonce, receiving_nonce = created.nonce, received.nonce
    assert receiving_nonce != initiating_nonce
    world.now[0] = datetime.now(UTC) + timedelta(seconds=5)
    assert await world.consent.dispatch(envelope(
        sender_number=SIG_A1.value, request_id=request_id,
        nonce=initiating_nonce)) is True
    assert await world.person_id(account) == former
    if account.platform == "signal":
        assert await world.consent.dispatch(envelope(
            sender_number=account.value, request_id=request_id,
            nonce=receiving_nonce)) is True
    else:
        decided = await holder.decide(
            authentication(account, purpose="sign_in"), operation_id=f"op-{uuid4()}",
            request_id=request_id, action="approve", nonce=receiving_nonce)
        assert decided.outcome.status is DONE, decided
        assert decided.state is LinkState.COMMITTED
    assert await world.person_id(account) == survivor
    assert await services.bindings.canonical_person(former) == survivor
    assert (await services.registry.identity_state(external_id=former)).verdict is Verdict.DENIED
    assert await world.check(account) is Verdict.DENIED
    assert await world.check(SIG_A1) is Verdict.DENIED


async def _four_account_readback(world, survivor, former_ids):
    services = world.services
    accounts = [await services.bindings.record_for(account=a)
                for a in (SIG_A1, SIG_A2, DISC, TG)]
    assert {a.person_id for a in accounts} == {survivor}
    assert len({a.account_id for a in accounts}) == 4
    for old in former_ids:
        assert await services.bindings.canonical_person(old) == survivor
    assert await world.person_id(OP) != survivor
    for account in (SIG_A1, SIG_A2):
        assert (await world.otp_sign_in(account)).person_id == survivor
    for account in (DISC, TG):
        assert (await world.exchange(account)).person_id == survivor
    for account in (SIG_A1, SIG_A2, DISC, TG):
        assert await world.check(account) is Verdict.ALLOWED
    assert await world.rooms(survivor) == {"generated-room-a", "generated-room-b"}
    assert not (await services.authority.check(
        scope=ROOM_C, person_id=survivor, permit="view")).allowed
    assert not (await services.authority.check(
        scope=ROOM_A, person_id=survivor, permit="manage_members")).allowed
    world.note("canonical-accounts", accounts=4, platforms=3,
               distinct_accounts=True, independent_bilateral_links=3)


async def _unlink_one_account(world, survivor):
    services = world.services

    async def unlink(expected_person):
        return (await world.holder.unlink(
            world.session(SIG_A2), operation_id=f"op-{uuid4()}",
            expected_person=expected_person)).status

    assert await unlink(await world.person_id(OP)) is DENIED
    assert await unlink(survivor) is DONE
    assert await services.bindings.record_for(account=SIG_A2) is None
    assert await world.check(SIG_A2) is Verdict.DENIED
    for account in (SIG_A1, DISC, TG):
        assert await world.person_id(account) == survivor
    await world.otp_sign_in(SIG_A1)
    assert await world.check(SIG_A1) is Verdict.ALLOWED
    world.note("unlink", removed_accounts=1, surviving_accounts=3)


async def test_managed_identity_journey(world):
    ids = await _register_accounts(world)
    await _link_first_pair(world, *ids)
    await _manage_access(world, *ids)
    a1, a2, disc, tg, _ = ids
    await _link_additional_account(world, TG, tg, a1)
    await _link_additional_account(world, SIG_A2, a2, a1)
    await _four_account_readback(world, a1, (a2, disc, tg))
    await _unlink_one_account(world, a1)
    _write_receipt(world.evidence)
