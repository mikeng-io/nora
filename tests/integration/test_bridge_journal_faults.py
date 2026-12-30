"""What becomes of messages when the disk under a bridge's journal fails: each arrives in Nora's
queue once and in order, and `/health` says truly whether the journal is broken. The three bridges
in Python, each with its own way to receive; WhatsApp's and Instagram's have the same with them."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import os
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.api import build_private_door, private_operations
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.self_presence import transport_state
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import BRIDGE_EVENT
from nora.obs.metrics import Metrics
from nora.platform.bridge import journal as journals
from nora.platform.bridge import service
from nora.platform.bridge.calls import BridgeEndpoint
from nora.platform.bridge.client import BridgeAdapter
from nora.platform.bridge.intake import IntakeSettings
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.service import JournalCaptureSink, JournalPublisher
from nora.platform.bridge.serving import bridge_services
from nora.platform.discord.bridge_app import DiscordBridge
from nora.platform.telegram.bot_api import BotApi
from nora.platform.telegram.bridge import TelegramBridge, TelegramBridgeConfig
from nora.testing.signal_daemon import FakeSignalDaemon
from nora.testing.telegram_bot_api import FakeBotApi
from nora.web.v1.services import Services, issue_service_credential
from tests.bridge_worlds import World, signal_wrapper
from tests.fakes import FakeDiscordClient
from tests.ports import lease_port

pytestmark = pytest.mark.integration

GOOD, _GOOD = issue_service_credential()
INTAKE_CRED, _INTAKE_REC = issue_service_credential()
OWN, SOMEBODY = "+85290000001", "+85290000002"
ROOMS = {"signal": "Z3JvdXA=", "telegram": "-1001000000001", "discord": "4111/4222"}


class _Around(World):
    """Servers and a database; the platform is each life's own."""

    async def open_platform(self) -> None: ...


class Life:
    """One bridge as its process runs it, over a platform and `intake`. `alive` runs one life."""

    def __init__(self, world: World, intake: IntakeSettings) -> None:
        self.world, self.intake, self.kept = world, intake, world.kept
        self.path = world.kept / "journal.jsonl"
        self.address = ""
        self.sent = 0

    @property
    def shared(self) -> dict[str, Any]:
        return {"account_key": "account", "correlation_key": b"made-up-key", "key_version": 1,
                "services": bridge_services(_GOOD)}

    async def open(self) -> None: ...

    def alive(self) -> Any:
        raise NotImplementedError

    async def write(self, text: str) -> None:
        raise NotImplementedError


class SignalLife(Life):
    async def open(self) -> None:
        self.daemon = FakeSignalDaemon()
        self.url = await self.world.serve(self.daemon.app())

    async def write(self, text: str) -> None:
        self.sent += 1
        await self.daemon.emit({"envelope": {
            "source": SOMEBODY, "sourceNumber": SOMEBODY, "sourceName": "A", "timestamp": self.sent,
            "dataMessage": {"message": text, "timestamp": self.sent,
                            "groupInfo": {"groupId": ROOMS["signal"]}}}})

    @asynccontextmanager
    async def alive(self) -> AsyncIterator[None]:
        """`run` again whenever it ends, as Compose does; the daemon ends when it is told."""
        wrapper = signal_wrapper()
        port = lease_port()
        cfg = wrapper.BridgeConfig(
            **self.shared, signal_http=self.url, signal_account=OWN, port=port,
            database_url=self.world.database_url,
            journal_path=self.path, attach_dir=self.kept / "attachments",
            projection_dir=self.kept, intake=self.intake)
        self.address = f"http://127.0.0.1:{port}"

        async def _daemon(*_args: Any, **_kwargs: Any) -> Any:
            def _end() -> None:
                self.daemon._events.put_nowait(None)

            return SimpleNamespace(terminate=_end, kill=_end, wait=lambda: asyncio.sleep(0))

        async def _compose() -> None:
            while True:
                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(wrapper.asyncio, "create_subprocess_exec", _daemon)
                    try:
                        await wrapper.run(cfg)
                    except OSError as taken:  # by another test, since the port was looked up
                        if taken.errno != errno.EADDRINUSE:
                            raise
                        await asyncio.sleep(0.05)

        async with _going(_compose()):
            yield


class TelegramLife(Life):
    async def open(self) -> None:
        self.api = FakeBotApi(token="1:made-up")  # noqa: S106
        self.api.add_chat({"id": int(ROOMS["telegram"]), "type": "supergroup", "title": "S"})
        self.url = await self.world.serve(self.api.app())

    async def write(self, text: str) -> None:
        self.sent += 1
        self.api.push(message={
            "message_id": self.sent, "date": 1767000000 + self.sent, "text": text,
            "chat": {"id": int(ROOMS["telegram"]), "type": "supergroup", "title": "S"},
            "from": {"id": 5, "is_bot": False, "first_name": "A"}})

    @asynccontextmanager
    async def alive(self) -> AsyncIterator[None]:
        engine = create_sql_engine(self.world.database_url)
        bridge = TelegramBridge(
            TelegramBridgeConfig(
                **self.shared, bot_token="1:made-up", api_base=self.url,  # noqa: S106
                port=0, database_url="", journal_path=self.path,
                projection_dir=self.kept, intake=self.intake),
            api=BotApi("1:made-up", base_url=self.url),
            store=SqlBridgeStore(engine), metrics=Metrics())
        self.address = await self.world.serve(bridge.routes())
        try:
            async with _going(bridge.capture()), _going(bridge.publish()):
                yield
        finally:
            await bridge.close()
            await bridge.producer.close()
            await engine.dispose()


class DiscordLife(Life):
    async def write(self, text: str) -> None:
        self.sent += 1
        guild, channel = ROOMS["discord"].split("/")
        await self.bridge._capture_message(SimpleNamespace(
            id=9000 + self.sent, content=text, attachments=[], stickers=[], mentions=[],
            reference=None, poll=None, message_snapshots=None, embeds=[], edited_at=None,
            author=SimpleNamespace(id=5, display_name="A"),
            channel=SimpleNamespace(id=int(channel), parent_id=None),
            guild=SimpleNamespace(id=int(guild))))

    @asynccontextmanager
    async def alive(self) -> AsyncIterator[None]:
        """The gateway stays connected throughout."""
        journal = Journal(self.path)
        producer = self.intake.producer(self.path)
        publisher = JournalPublisher(journal=journal, producer=producer)
        self.bridge = DiscordBridge(
            **self.shared, client=FakeDiscordClient([]),
            projection=lambda: {"enabled": True, "rooms": [ROOMS["discord"]]},
            capture=JournalCaptureSink(journal=journal, publisher=publisher),
            publisher=publisher, journal=journal, metrics=Metrics())
        self.bridge.attach(records=SimpleNamespace(submit=id, get=id))  # nothing is sent
        self.address = await self.world.serve(self.bridge.routes())

        async def _connect() -> None:  # as the entry does: again until the journal lets it
            while True:
                with contextlib.suppress(journals.JournalError):
                    await self.bridge.start()
                    await asyncio.Event().wait()
                await asyncio.sleep(0.05)

        try:
            async with _going(_connect()):
                yield
        finally:
            await self.bridge.close()
            await producer.close()


@asynccontextmanager
async def _going(work: Any) -> AsyncIterator[None]:
    task = asyncio.ensure_future(work)
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


LIVES: dict[str, type[Life]] = {
    "signal": SignalLife, "telegram": TelegramLife, "discord": DiscordLife}


@pytest.fixture(params=sorted(LIVES))
async def life(
    request: pytest.FixtureRequest, clean_pg_url: str, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Life]:
    for module, name in ((journals, "JOURNAL_RETRY_SECONDS"), (service, "JOURNAL_RETRY_SECONDS"),
                         (service, "REPLAY_RETRY_SECONDS")):
        monkeypatch.setattr(module, name, 0.05)
    (tmp_path / f"{request.param}.json").write_text(json.dumps({
        "revision": 1, "generated_ms": 1, "enabled": True, "rooms": [ROOMS[request.param]],
        "dm_allowed_senders": [], "receipt_emoji": None, "room_receipt_senders": {}}))
    world = _Around(clean_pg_url, tmp_path)
    world.platform = request.param
    async with world:
        store = SqlBridgeStore(world.engine)
        reg = ServiceRegistration(
            name=f"{request.param}-bridge", contracts=frozenset({ContractName.INTAKE}),
            kinds=frozenset({"intake.event"}), sources=frozenset({request.param}),
            platform_account=f"{request.param}:account")
        door = build_private_door(
            routes=(), metrics=Metrics(), token="",
            operations=private_operations(SimpleNamespace(bridge_runtime=SimpleNamespace(
                store=store))),
            services=Services([(reg, _INTAKE_REC)]))
        intake_url = await world.serve(door)
        one = LIVES[request.param](world, IntakeSettings(intake_url, INTAKE_CRED))
        await one.open()
        yield one


async def _until(so: Callable[[], Any], what: str) -> None:
    try:
        async with asyncio.timeout(10):
            while not await so():  # noqa: ASYNC110 — the bridge's own process tells nobody
                await asyncio.sleep(0.02)
    except TimeoutError:
        pytest.fail(f"never: {what}")


async def _arrived(life: Life, *texts: str) -> None:
    """These and no others lie in Nora's `bridge_event` table, each once and in this order."""
    async def _said() -> list[str]:
        async with life.world.engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(BRIDGE_EVENT.c.payload)
                .where(BRIDGE_EVENT.c.platform == life.world.platform,
                       BRIDGE_EVENT.c.account_key == "account")
                .order_by(BRIDGE_EVENT.c.seq)
            )).scalars().all()
        return [row["envelope"]["message"]["body"] for row in rows]

    async def _all() -> bool:
        return len(await _said()) >= len(texts)

    await _until(_all, f"{texts} arrive")
    await asyncio.sleep(0.2)  # one that comes a second time would come now
    assert await _said() == list(texts)


async def _told(life: Life, state: str) -> None:
    async def _so() -> bool:
        nora = BridgeAdapter(life.world.platform, BridgeEndpoint(life.address, GOOD))
        try:
            return transport_state(await nora.health()) == state
        finally:
            await nora.close()

    await _until(_so, f"health says {state}")


@contextlib.contextmanager
def _full(path: Path) -> Iterator[None]:
    """A full disk: half of a line is written and then no more."""
    sync = os.fsync

    def _fsync(fd: int) -> None:
        if os.fstat(fd).st_ino != path.stat().st_ino:
            return sync(fd)
        os.truncate(path, path.stat().st_size - 9)
        raise OSError(errno.ENOSPC, "No space left on device")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "fsync", _fsync)
        yield


@contextlib.contextmanager
def _read_only(path: Path) -> Iterator[None]:
    """A volume that turned read-only over the half of a line: not even that can be taken away."""
    with path.open("ab") as file:
        file.write(b'99 1 {"envel')
    path.chmod(0o444)
    try:
        yield
    finally:
        path.chmod(0o644)


@pytest.mark.parametrize("torn", [b'99 1 {"envel', b'99 1 {"envelope": 1}\n'],
                         ids=["half a line", "a whole line that is wrong"])
async def test_a_line_torn_by_a_crash_costs_no_message_at_the_next_start(
    life: Life, torn: bytes,
) -> None:
    async with life.alive():
        await life.write("one")
        await _arrived(life, "one")
    with life.path.open("ab") as file:
        file.write(torn)

    for number, text in enumerate(("two", "three"), start=2):  # the second start reads it all
        async with life.alive():
            await _told(life, "up")
            await life.write(text)
            await _arrived(life, *("one", "two", "three")[:number])
            await _told(life, "up")


@pytest.mark.parametrize("fault", [_full, _read_only], ids=["full", "read-only"])
async def test_a_disk_that_fails_and_is_mended_costs_no_message_and_is_told_meanwhile(
    life: Life, fault: Callable[[Path], contextlib.AbstractContextManager[None]],
) -> None:
    async with life.alive():
        await life.write("one")
        await _arrived(life, "one")
        with fault(life.path):
            await life.write("two")
            await _told(life, "needs_a_person")
            await life.write("three")
            await asyncio.sleep(0.2)  # some tries of the journal
            await _told(life, "needs_a_person")
        await _told(life, "up")
        await life.write("four")
        await _arrived(life, "one", "two", "three", "four")
        await _told(life, "up")
    async with life.alive():  # all of it is on disk, and nothing of it comes twice
        await _told(life, "up")
        await _arrived(life, "one", "two", "three", "four")
    kept = [record["envelope"]["message"] for record in Journal(life.path).recover()
            if "envelope" in record]
    assert len(kept) == 4


async def test_a_journal_that_is_broken_at_the_start_is_told_and_receives_once_mended(
    life: Life,
) -> None:
    async with life.alive():
        await life.write("one")
        await _arrived(life, "one")
    with _read_only(life.path):
        async with life.alive():
            await _told(life, "needs_a_person")
            life.path.chmod(0o644)
            await _told(life, "up")
            await life.write("two")
            await _arrived(life, "one", "two")
