"""`relink` at the public door, over the record in Postgres and the loop of running Nora: who may
ask, who can read the code, and how a request ends."""

from __future__ import annotations

import base64
import json
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from nora.app.api import build_public_door
from nora.app.management_routes import who_connects
from nora.app.relink import Relinking
from nora.app.relink_api import relink_operations_route
from nora.domain.access_contract import MANAGEMENT_ACTIONS, Action
from nora.domain.api import FreshProofStep, MissingProof, ProofWay
from nora.domain.connections import OutsideAccount
from nora.domain.identity import PlatformIdentity
from nora.domain.resource_registry import INSTANCE
from nora.infra.sql.connections import ConnectionDesk, SqlConnections
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.relinks import ACCOUNT_RELINK, SqlRelinks
from nora.platform.bridge.client import BridgeUnavailableError
from tests.web.test_management_reach_api import World, _allow, _h, _seeded

PATH = "/v1/management/operations"
# As wide as the smallest QR code, so that no time or sealed text holds a line of it by chance.
CODE = ["101100111010110010101", "011010011100101101001",
        "110101001011001110010", "100011010110100101110"]

HERS = OutsideAccount("+85290000001", "… 0001")
FIRST = PlatformIdentity("whatsapp", "+85290000007", aliases=frozenset({"+85290000007"}))


class Browser:
    """The key pair a page makes, and how it opens what is sealed to it."""

    def __init__(self) -> None:
        self._key = ec.generate_private_key(ec.SECP256R1())
        self.key = base64.urlsafe_b64encode(self._key.public_key().public_bytes(
            Encoding.X962, PublicFormat.UncompressedPoint)).decode().rstrip("=")

    def opens(self, sealed: str, purpose: str) -> Any:
        raw = base64.urlsafe_b64decode(sealed + "=" * (-len(sealed) % 4))
        theirs = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw[:65])
        secret = HKDF(hashes.SHA256(), 32, salt=None, info=purpose.encode()).derive(
            self._key.exchange(ec.ECDH(), theirs))
        return json.loads(AESGCM(secret).decrypt(raw[65:77], raw[77:], None))


@dataclass
class Bridge:
    said: list[tuple[str, list[str] | None] | Exception] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    firsts: list[bool] = field(default_factory=list)
    #: Whose account it is once it is linked; None while the bridge can't say.
    account: PlatformIdentity | None = None

    async def link_again(
        self, attempt_id: str, *, first: bool = False,
    ) -> tuple[str, list[str] | None]:
        self.asked.append(attempt_id)
        self.firsts.append(first)
        said = self.said.pop(0)
        if isinstance(said, Exception):
            raise said
        return said

    async def resolve_identity(self) -> PlatformIdentity:
        if self.account is None:
            raise BridgeUnavailableError("signing in")
        return self.account

    async def close(self) -> None: ...


@dataclass
class Door:
    client: Any
    engine: Any
    bridge: Bridge
    loop: Relinking
    fresh: dict[str, bool]
    world: World
    desk: ConnectionDesk

    async def ask(self, person: str, key: str, id_: str) -> tuple[int, dict[str, Any]]:
        response = await self.client.post(PATH, headers=_h(person), json={
            "id": id_, "kind": "relink", "subject": "whatsapp", "key": key})
        return response.status, await response.json()

    async def look(self, person: str, id_: str) -> dict[str, Any]:
        response = await self.client.get(f"{PATH}/{id_}", headers=_h(person))
        body: dict[str, Any] = await response.json()
        return body

    async def row(self) -> dict[str, Any]:
        async with self.engine.connect() as conn:
            [row] = (await conn.execute(sa.select(ACCOUNT_RELINK))).mappings().all()
        return dict(row)

    async def forget(self) -> None:
        """As it is installed: no account was ever linked."""
        async with self.engine.begin() as conn:
            await conn.execute(sa.text("DELETE FROM host_connection"))

    async def age(self, column: str, seconds: int) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.update(ACCOUNT_RELINK).values({
                column: ACCOUNT_RELINK.c[column] - sa.text(f"interval '{seconds} seconds'")}))


@pytest.fixture
async def door(
    clean_pg_url: str, aiohttp_client: Any, tmp_path: Path,
) -> AsyncIterator[Door]:
    world: World = await _seeded(tmp_path)
    for person in ("unitadmin", "viewer"):
        await world.add(_allow(person, Action.MANAGE_CREDENTIALS, INSTANCE))
    await world.add(*(_allow("carol", action, INSTANCE) for action in MANAGEMENT_ACTIONS))
    engine, bridge, fresh = create_sql_engine(clean_pg_url), Bridge(), {"is": True}
    async def _missing(_caller: Any) -> MissingProof | None:
        return None if fresh["is"] else MissingProof(
            FreshProofStep.SECOND_FACTOR, (ProofWay.PASSKEY,))

    store, desk = SqlRelinks(engine), ConnectionDesk(engine)
    await desk.say_linked("whatsapp", HERS)
    operations = (relink_operations_route(
        store, fresh_proof=_missing, who=who_connects(world.topology, world.authority),
        facts=SqlConnections(engine).connection_facts),)
    app = build_public_door(routes=(), metrics=world.metrics, bindings=world.bindings,
                            sessions=world.sessions, operations=operations)
    try:
        yield Door(await aiohttp_client(app), engine, bridge, Relinking(store, bridge, desk),
                   fresh, world, desk)
    finally:
        await engine.dispose()


async def test_the_code_reaches_only_the_browser_that_asked_and_is_readable_nowhere_else(
    door: Door, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    browser, id_ = Browser(), str(uuid.uuid4())
    status, asked = await door.ask("unitadmin", browser.key, id_)
    assert (status, asked["outcome"], asked["payload"]["state"]) == (200, "pending", "asked")
    door.bridge.said = [("starting", None), ("showing", CODE), ("showing", CODE[::-1]),
                        ("joining", None), BridgeUnavailableError("starts again"),
                        ("linked", None)]
    assert await door.loop.once() is True
    await door.loop.once()
    shown = (await door.look("unitadmin", id_))["payload"]
    assert (shown["state"], browser.opens(shown["sealed"], id_)) == ("showing", CODE)
    row = await door.row()
    held = f"{row}{caplog.text}{shown}"
    assert not any(line in held for line in (json.dumps(CODE), '", "'.join(CODE), *CODE))
    with pytest.raises(Exception):  # noqa: B017 — another browser's key opens nothing
        Browser().opens(shown["sealed"], id_)
    await door.loop.once()
    shown = (await door.look("unitadmin", id_))["payload"]
    assert browser.opens(shown["sealed"], id_) == CODE[::-1]
    await door.loop.once()
    assert ((await door.row())["state"], (await door.row())["sealed"]) == ("joining", None)
    await door.loop.once()
    await door.loop.once()
    assert (await door.look("unitadmin", id_))["payload"]["outcome"] == "complete"
    assert await door.loop.once() is False
    assert set(door.bridge.asked) == {id_}


async def test_only_who_may_manage_credentials_asks_and_with_fresh_proof(door: Door) -> None:
    key = Browser().key
    # `wsadmin` manages everything else on the instance, and `unitdelegate` the primary unit.
    for person in ("wsadmin", "unitdelegate", "spaceadmin", "roomadmin", "bob"):
        status, said = await door.ask(person, key, str(uuid.uuid4()))
        assert (status, said["outcome"], said["payload"]) == (200, "denied", None), person
    door.fresh["is"] = False
    status, said = await door.ask("unitadmin", key, str(uuid.uuid4()))
    assert (status, said["error"]) == (403, "fresh_proof_required")
    assert await door.loop.once() is False
    door.fresh["is"] = True
    id_ = str(uuid.uuid4())
    await door.ask("unitadmin", key, id_)
    # Another who may ask too finds nothing of a request that is not theirs.
    for person in ("wsadmin", "viewer"):
        assert (await door.look(person, id_))["outcome"] == "nothing_found", person
    # Nor does the one who asked, once the right was taken from them.
    await door.world.take(_allow("unitadmin", Action.MANAGE_CREDENTIALS, INSTANCE))
    assert (await door.look("unitadmin", id_))["outcome"] == "nothing_found"


async def test_a_request_ends_with_whoever_stops_looking_or_asks_anew(door: Door) -> None:
    key, first, second = Browser().key, str(uuid.uuid4()), str(uuid.uuid4())
    await door.ask("unitadmin", key, first)
    door.bridge.said = [("showing", CODE)]
    await door.loop.once()
    await door.age("seen_at", 21)
    assert await door.loop.once() is False
    assert ((await door.row())["state"], (await door.row())["sealed"]) == ("closed", None)
    await door.ask("unitadmin", key, second)
    assert (await door.look("unitadmin", second))["payload"]["state"] == "asked"
    await door.ask("viewer", key, str(uuid.uuid4()))
    assert (await door.look("unitadmin", second))["payload"]["reason"] == "closed"


@pytest.mark.parametrize("state", ["other_number", "no_number", "working", "failed"])
async def test_what_the_bridge_refuses_is_said_and_asked_no_more(door: Door, state: str) -> None:
    id_ = str(uuid.uuid4())
    await door.ask("unitadmin", Browser().key, id_)
    door.bridge.said = [(state, None)]
    await door.loop.once()
    assert (await door.look("unitadmin", id_))["payload"]["reason"] == state
    assert await door.loop.once() is False


async def test_a_key_that_is_none_ends_it_and_nothing_is_sealed(door: Door) -> None:
    id_ = str(uuid.uuid4())
    await door.ask("unitadmin", "B" + "A" * 86, id_)
    door.bridge.said = [("showing", CODE)]
    await door.loop.once()
    assert ((await door.row())["state"], (await door.row())["sealed"]) == ("failed", None)


async def test_a_first_account_takes_every_management_action_and_fresh_proof(door: Door) -> None:
    await door.forget()
    key = Browser().key
    door.fresh["is"] = False
    # Who may only manage credentials is told so before any proof is asked of them.
    for person in ("unitadmin", "viewer", "wsadmin", "bob"):
        status, said = await door.ask(person, key, str(uuid.uuid4()))
        assert (status, said["outcome"], said["payload"]) == (200, "denied", None), person
    status, said = await door.ask("carol", key, str(uuid.uuid4()))
    assert (status, said["error"]) == (403, "fresh_proof_required")
    assert await door.loop.once() is False
    door.fresh["is"] = True
    _, said = await door.ask("carol", key, id_ := str(uuid.uuid4()))
    assert said["outcome"] == "pending"
    door.bridge.said = [("showing", CODE)]
    await door.loop.once()
    assert door.bridge.firsts == [True]
    assert (await door.look("carol", id_))["payload"]["sealed"]
    # Nor does the code go on to one who lost any of them, though they may manage credentials.
    await door.world.take(_allow("carol", Action.MANAGE_SETTINGS, INSTANCE))
    assert (await door.look("carol", id_))["outcome"] == "nothing_found"


async def test_asking_again_gives_the_code_of_a_first_account_to_nobody_who_lost_a_right(
    door: Door,
) -> None:
    await door.forget()
    key, id_ = Browser().key, str(uuid.uuid4())
    await door.ask("carol", key, id_)
    door.bridge.said = [("showing", CODE)]
    await door.loop.once()
    # Since an account is on record, who may manage credentials can ask for it to be linked again.
    await door.desk.say_linked("whatsapp", HERS)
    _, said = await door.ask("carol", key, id_)
    assert (said["outcome"], bool(said["payload"]["sealed"])) == ("pending", True)
    await door.world.take(_allow("carol", Action.MANAGE_SETTINGS, INSTANCE))
    status, said = await door.ask("carol", key, id_)
    assert (status, said["outcome"], said["payload"]) == (200, "denied", None)
    _, said = await door.ask("carol", key, str(uuid.uuid4()))
    assert said["outcome"] == "pending", "another of their own is theirs to ask for"


async def test_a_first_account_is_on_record_before_it_is_told_and_no_other_follows_it(
    door: Door,
) -> None:
    await door.forget()
    await door.ask("carol", Browser().key, id_ := str(uuid.uuid4()))
    door.bridge.said = [("joining", None), ("linked", None), ("linked", None)]
    await door.loop.once()
    await door.loop.once()  # it is linked, and its bridge can't say yet whose account it is
    assert (await door.look("carol", id_))["payload"]["state"] == "joining"
    assert not await door.desk.has_account("whatsapp")
    door.bridge.account = FIRST
    await door.loop.once()
    assert (await door.look("carol", id_))["payload"]["outcome"] == "complete"

    await door.desk.say_at_host({})  # the session is gone from the disk
    fact = (await SqlConnections(door.engine).connection_facts())["whatsapp"]
    assert (fact.account_key, fact.account_name, fact.at_host, fact.had_account) == (
        "+85290000007", "… 0007", False, True)
    for person in ("carol", "unitadmin"):
        await door.ask(person, Browser().key, str(uuid.uuid4()))
        door.bridge.said = [("no_number", None)]
        await door.loop.once()
        assert door.bridge.firsts[-1] is False, person


async def test_an_account_that_came_after_the_request_is_not_replaced_by_it(door: Door) -> None:
    await door.forget()
    await door.ask("carol", Browser().key, str(uuid.uuid4()))
    await door.desk.say_linked("whatsapp", HERS)
    door.bridge.said = [("no_number", None)]
    await door.loop.once()
    assert door.bridge.firsts == [False]


async def test_a_request_to_link_again_never_becomes_one_for_a_first_account(door: Door) -> None:
    await door.ask("unitadmin", Browser().key, str(uuid.uuid4()))
    await door.forget()
    door.bridge.said = [("no_number", None)]
    await door.loop.once()
    assert door.bridge.firsts == [False]


async def test_a_record_that_cannot_be_read_is_neither_a_first_account_nor_one_before(
    door: Door,
) -> None:
    await door.forget()
    await door.ask("carol", Browser().key, str(uuid.uuid4()))
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE host_connection RENAME TO away"))
    for person in ("carol", "unitadmin"):
        status, said = await door.ask(person, Browser().key, str(uuid.uuid4()))
        assert (status, said["outcome"]) == (503, "unavailable"), person
    with pytest.raises(sa.exc.ProgrammingError):
        await door.loop.once()
    assert door.bridge.asked == []
