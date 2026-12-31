"""The Signal bridge beside the contract: acts, capture and publisher, over a signal-cli stand-in
that speaks its real wire, a real Nora private door intake and a real Postgres. An outage is a
refused or cut connection."""

import asyncio
import contextlib
import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy.ext.asyncio import create_async_engine

from nora.app.api import build_private_door, private_operations
from nora.domain.actions import ActionOwner
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.media import MediaRef
from nora.domain.models import NormalizedMessage
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.infra.sql.schema import BRIDGE_ACTION, BRIDGE_EVENT, BRIDGE_WORK, MESSAGES, OTP_CHALLENGE
from nora.obs.metrics import Metrics
from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint, BridgeUnavailableError
from nora.platform.bridge.client import BridgeAdapter, BridgeMediaSource
from nora.platform.bridge.intake import IntakeSettings
from nora.platform.bridge.serving import bridge_services
from nora.testing.signal_daemon import FakeSignalDaemon
from nora.web.v1.services import Services, issue_service_credential
from tests.bridge_worlds import signal_wrapper
from tests.fixtures.http_sessions import close_http_sessions  # noqa: F401 - autouse

pytestmark = pytest.mark.integration

wrapper = signal_wrapper()
CREDENTIAL, RECOGNISER = issue_service_credential()
INTAKE_CREDENTIAL, INTAKE_RECOGNISER = issue_service_credential()
AUTH = {"Authorization": f"Bearer {CREDENTIAL}"}
ACCT = "sig-acct-1"
OWN = "+00000000001"
SENDER = "+00000000002"
ROOM = "g-room-1"


# ---- real transport collaborators ------------------------------------------


class TcpProxy:
    """A TCP forwarder with a kill switch: a real outage, never a stubbed method."""

    def __init__(self, host: str, port: int):
        self._upstream = (host, port)
        self.up = True
        self._writers: set[asyncio.StreamWriter] = set()
        self.server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._pipe, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def _pipe(self, reader: asyncio.StreamReader,
                    writer: asyncio.StreamWriter) -> None:
        if not self.up:
            self.refused = getattr(self, "refused", 0) + 1
            writer.close()
            return
        self.accepted = getattr(self, "accepted", 0) + 1
        try:
            ur, uw = await asyncio.open_connection(*self._upstream)
        except OSError:
            writer.close()
            return
        self._writers |= {writer, uw}

        async def fwd(a: asyncio.StreamReader, b: asyncio.StreamWriter) -> None:
            try:
                while data := await a.read(65536):
                    b.write(data)
                    await b.drain()
            except (OSError, ConnectionError):
                pass
            finally:
                b.close()

        try:
            await asyncio.gather(fwd(reader, uw), fwd(ur, writer))
        finally:
            self._writers -= {writer, uw}

    def set_up(self, up: bool) -> None:
        self.up = up
        if not up:
            for w in self._writers:
                w.close()

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()


class GatedEngine:
    """A constructor-level engine seam: `begin()` raises like a dead Postgres
    while `down` holds; everything else delegates to the real AsyncEngine."""

    def __init__(self, real_url: str):
        self._inner = create_async_engine(real_url)
        self.down = False

    def begin(self, *a: Any, **k: Any):
        if self.down:
            raise ConnectionError("pg unreachable")
        return self._inner.begin(*a, **k)

    def __getattr__(self, name: str):
        return getattr(self._inner, name)


@contextlib.asynccontextmanager
async def _intake_door(database_url: str):
    engine = create_async_engine(database_url)
    reg = ServiceRegistration(
        name="signal-bridge", contracts=frozenset({ContractName.INTAKE}),
        kinds=frozenset({"intake.event"}), sources=frozenset({"signal"}),
        platform_account=f"signal:{ACCT}")
    door = build_private_door(
        routes=(), metrics=Metrics(), token="",
        operations=private_operations(SimpleNamespace(bridge_runtime=SimpleNamespace(
            store=SqlBridgeStore(engine)))),
        services=Services([(reg, INTAKE_RECOGNISER)]))
    client = TestClient(TestServer(door))
    await client.start_server()
    try:
        url = str(client.make_url("")).rstrip("/")
        yield client, engine, IntakeSettings(url, INTAKE_CREDENTIAL)
    finally:
        await client.close()
        await engine.dispose()


def _cfg(tmp_path, *, signal_http: str, database_url: str,
         intake: IntakeSettings | None = None):
    return wrapper.BridgeConfig(
        account_key=ACCT, services=bridge_services(RECOGNISER),
        signal_http=signal_http, signal_account=OWN,
        port=0, database_url=database_url,
        journal_path=tmp_path / "journal.jsonl",
        attach_dir=tmp_path / "att", projection_dir=tmp_path / "proj",
        correlation_key=b"test-correlation-key", key_version=1,
        intake=intake or IntakeSettings("http://127.0.0.1:1", INTAKE_CREDENTIAL))


def _projection(tmp_path, **over) -> None:
    d = tmp_path / "proj"
    d.mkdir(parents=True, exist_ok=True)
    proj = {"revision": 1, "enabled": True, "rooms": [ROOM],
            "dm_allowed_senders": [],
            "room_receipt_senders": {ROOM: [SENDER]},
            "receipt_emoji": "👍"}
    proj.update(over)
    (d / "signal.json").write_text(json.dumps(proj))


@pytest.fixture
async def daemon(request):
    d = FakeSignalDaemon(sent_at_ms=1700000000002, attachments=getattr(request, "param", None))
    client = TestClient(TestServer(d.app()))
    await client.start_server()
    d.url = str(client.make_url("")).rstrip("/")
    yield d
    await client.close()


async def _spawn(cfg, *, store=None):
    """One Bridge + publisher + /v1 client — the real runtime shape."""
    bridge = wrapper.Bridge(cfg, store=store)
    bridge.journal.probe()  # what supervise() does before the child may run
    started = asyncio.Event()

    async def publish():
        started.set()
        await bridge.replay_journal()

    publisher = asyncio.create_task(publish())
    await started.wait()
    client = TestClient(TestServer(bridge.routes()))
    try:
        await client.start_server()
    except BaseException:
        await _teardown(bridge, publisher, client)
        raise
    return bridge, publisher, client


async def _teardown(bridge, publisher, client) -> None:
    async with contextlib.AsyncExitStack() as resources:
        resources.push_async_callback(bridge.producer.close)
        resources.push_async_callback(bridge.store._engine.dispose)
        resources.push_async_callback(client.close)
        bridge.stop_replay()
        await publisher


@pytest.fixture
async def bridge_app(clean_pg_url, tmp_path, daemon):
    _projection(tmp_path)
    async with _intake_door(clean_pg_url) as (_, _, intake):
        cfg = _cfg(tmp_path, signal_http=daemon.url, database_url=clean_pg_url, intake=intake)
        bridge, publisher, client = await _spawn(cfg)
        try:
            yield bridge, client, daemon
        finally:
            await _teardown(bridge, publisher, client)


def _send(aid: str, owner: dict, text: str = "hello", **said: Any) -> dict:
    return {"id": aid, "kind": "send", "authority": owner, "subject": ROOM, "direct": False,
            "text": text, **said}


async def _act(client, operation: dict, **headers: str) -> tuple[str, dict]:
    """What the bridge says became of an operation: its outcome and its record."""
    answer = await client.post("/v1/platform/operations", json=operation,
                               headers={**AUTH, **headers})
    told = await answer.json()
    return told.get("outcome", f"status {answer.status}"), told.get("payload") or {}


def _adapter(client, owner: ActionOwner | None = None) -> BridgeAdapter:
    return BridgeAdapter("signal", _endpoint(client), owner=owner)


def _endpoint(client) -> BridgeEndpoint:
    return BridgeEndpoint(base_url=str(client.make_url("")).rstrip("/"), token=CREDENTIAL)


# ---- durable owner rows (the authority the closed gate checks) ---------------

async def _pending_row(bridge, *, conversation_id: str = ROOM,
                       tag_id: str = "tag-x", platform: str = "signal",
                       delivery_status: str = "pending") -> int:
    """A committed pending outbound audit row — live_invocation authority."""
    async with bridge.store._engine.begin() as conn:
        rid = (await conn.execute(sa.insert(MESSAGES).values(
            platform=platform, conversation_id=conversation_id,
            conversation_type="dm", sender_id=OWN, ts=1,
            body="pending body", is_nora=1,
            delivery_status=delivery_status,
            raw_json=json.dumps({"tag_id": tag_id}))
            .returning(MESSAGES.c.id))).scalar_one()
    return int(rid)


async def _live_owner(bridge, **kw) -> tuple[dict, int]:
    rid = await _pending_row(bridge, **kw)
    return {"kind": "live_invocation", "id": str(rid)}, rid


async def _otp_owner(bridge, *, platform: str = "signal",
                     expires_in: timedelta = timedelta(minutes=5),
                     with_pending: bool = True) -> tuple[dict, str]:
    """A real `otp_challenge` row (+ its pending outbound audit row) — the
    durable owner `OtpService` binds before `deliver.build`."""
    cid = str(uuid.uuid4())
    now = datetime.now(UTC)
    expires = now + expires_in
    # ck_otp_challenge_expiry requires expires_at > issued_at — an expired
    # challenge is issued in the past, never given a backwards window.
    issued = min(now, expires - timedelta(minutes=1))
    async with bridge.store._engine.begin() as conn:
        await conn.execute(sa.insert(OTP_CHALLENGE).values(
            challenge_id=cid, person_id="person-1", purpose="sign_in",
            platform=platform, code_hash="0" * 64,
            issued_at=issued, expires_at=expires))
    if with_pending:
        await _pending_row(bridge, tag_id=f"otp-{cid}")
    return {"kind": "otp_challenge", "id": cid}, cid


async def _work_owner(bridge, *, conversation_id: str = ROOM,
                      generation: int = 1, state: str = "running",
                      platform: str = "signal", account_key: str = ACCT,
                      tag_id: str | None = None,
                      lease_seconds: int | None = 300) -> dict:
    """A REAL claimed `bridge_work` row — `running` with a live lease, the
    same shape `claim_next` leaves. `lease_seconds=None` inserts no lease."""
    async with bridge.store._engine.begin() as conn:
        wid = (await conn.execute(sa.insert(BRIDGE_WORK).values(
            kind="turn", ordinal=0, platform=platform,
            account_key=account_key, conversation_id=conversation_id,
            state=state, generation=generation,
            lease_owner=None if lease_seconds is None else "nora-test",
            leased_until=None if lease_seconds is None else (
                sa.func.now() + sa.text(
                    f"interval '{int(lease_seconds)} seconds'")),
            payload={} if tag_id is None else {"tag_id": tag_id})
            .returning(BRIDGE_WORK.c.id))).scalar_one()
    return {"kind": "work", "id": f"w-{wid}", "generation": generation}


def sig_event(source: str, body: str, ts: int, *,
              mention_own: bool = False, group: str = ROOM) -> dict:
    """A signal-cli receive event, shaped as `parse_event` consumes it."""
    data = {"message": body, "timestamp": ts,
            "groupInfo": {"groupId": group}}
    if mention_own:
        data["mentions"] = [
            {"number": OWN, "name": "N", "start": 0, "length": 1}]
    return {"envelope": {"source": source, "sourceNumber": source,
                         "sourceName": "Peer", "timestamp": ts,
                         "dataMessage": data}}


async def _captured(bridge, daemon, events: list, deadline_s: float = 5.0):
    """Drive events through the REAL SSE capture path into the journal."""
    base = len([r for r in bridge.journal.recover() if "envelope" in r])
    cap = asyncio.ensure_future(bridge.capture())
    try:
        for ev in events:
            await daemon.emit(ev)
        end = asyncio.get_running_loop().time() + deadline_s
        while (len([r for r in bridge.journal.recover()  # noqa: ASYNC110
                    if "envelope" in r]) < base + len(events)
               and asyncio.get_running_loop().time() < end):
            # The journal is a file — nothing raises an event to wait on.
            await asyncio.sleep(0.05)
    finally:
        cap.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cap


async def _intake_envelopes(engine):
    """Read durable inbound envelopes accepted into Postgres `bridge_event`."""
    async with engine.connect() as conn:
        rows = (await conn.execute(
            sa.select(BRIDGE_EVENT.c.payload)
            .where(BRIDGE_EVENT.c.platform == "signal",
                   BRIDGE_EVENT.c.account_key == ACCT)
            .order_by(BRIDGE_EVENT.c.seq)
        )).scalars().all()
    return [wrapper.Envelope.from_fields(row["envelope"]) for row in rows]


async def _wait_for(fn, deadline_s: float = 8.0) -> None:
    end = asyncio.get_running_loop().time() + deadline_s
    while not fn():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("condition never reached")
        await asyncio.sleep(0.05)


def _drained(bridge) -> bool:
    """Publisher consumed every journaled record — probe lines included."""
    return bridge._replay_offset >= len(bridge.journal.recover())


# ---- acts --------------------------------------------------------------------


async def test_an_operation_is_read_back_only_from_the_account_it_was_asked_of(bridge_app):
    bridge, client, _ = bridge_app
    async with bridge.store._engine.begin() as conn:
        await bridge.store.reserve_action(
            conn, action_id="a-2", platform="discord", account_key="other",
            owner_kind="work", owner_id="w-2", owner_generation=None,
            op="send", request={"target": {"id": "x", "kind": "group"},
                                "text": "t"})
    owner, _ = await _live_owner(bridge)
    assert (await _act(client, _send("a-3", owner)))[0] == "complete"
    async with BridgeCalls(_endpoint(client)) as calls:
        assert await calls.operation("a-2") is None
        assert (await calls.operation("a-3"))["outcome"] == "complete"


async def test_db_unavailable_refuses_before_effect(tmp_path, daemon):
    """Without its ledger nothing is done: an unrecorded effect is the one thing it must never
    produce."""
    cfg = _cfg(tmp_path, signal_http=daemon.url,
               database_url="postgresql+asyncpg://u:p@127.0.0.1:1/none")
    bridge = wrapper.Bridge(cfg)
    client = TestClient(TestServer(bridge.routes()))
    await client.start_server()
    try:
        outcome, _ = await _act(client, _send("a-dead", {"kind": "live_invocation", "id": "1"}))
        assert outcome == "unavailable"
        assert len(daemon.sent) == 0
    finally:
        await client.close()
        await bridge.producer.close()
        await bridge.store._engine.dispose()


@pytest.mark.parametrize("mime,filename", [
    ("image/png", "generated.png"),
    ("video/mp4", "generated.mp4"),
    ("audio/mpeg", "generated.mp3"),
    ("audio/ogg", "generated.ogg"),
    ("application/pdf", "generated.pdf"),
    ("application/octet-stream", "generated.bin"),
])
async def test_send_action_rehydrates_custody_and_decoration(bridge_app, mime, filename):
    """What a reply with a picture takes: the bytes are kept first, the send names their key, and
    the daemon receives them beside the mention, the style and the quote."""
    bridge, client, daemon = bridge_app
    key = str(uuid.uuid4())
    async with BridgeCalls(_endpoint(client)) as calls:
        await calls.put_file(key, b"png-bytes")
    owner, _ = await _live_owner(bridge)
    outcome, _ = await _act(client, _send(
        "a-img", owner, text="see this pic now",
        attachments=[{"key": key, "name": filename, "media_type": mime}],
        mentions=[{"start": 0, "length": 3, "account": SENDER}],
        styles=[{"start": 4, "length": 4, "style": "bold"}],
        quote={"id": "1700000000000", "account": SENDER,
               "sent_at": "2023-11-14T22:13:20+00:00"}))
    assert outcome == "complete"
    assert len(daemon.sent) == 1
    params = daemon.sent[0]["params"]
    assert params["attachments"] == [
        f"data:{mime};filename={filename};base64,"
        "cG5nLWJ5dGVz"]
    assert params["mention"] == [f"0:3:{SENDER}"]
    assert params["textStyle"] == ["4:4:BOLD"]
    assert params["quoteTimestamp"] == 1700000000000
    assert params["quoteAuthor"] == SENDER


async def test_a_send_whose_file_never_came_is_rejected(bridge_app):
    """Never the words alone of a message that promised a picture."""
    bridge, client, daemon = bridge_app
    owner, _ = await _live_owner(bridge)
    outcome, item = await _act(client, _send("a-noatt", owner, attachments=[
        {"key": str(uuid.uuid4()), "name": "m.png", "media_type": "image/png"}]))
    assert (outcome, item["reason"]) == ("rejected", "no_such_file")
    assert len(daemon.sent) == 0


async def test_dm_send_action_reaches_the_daemon(bridge_app):
    """The app-side adapter runs the identity.toml DM check before the
    action exists (`send_via_bridge`); the bridge holds no policy file, so
    an admitted DM action must reach signal-cli — not re-refuse."""
    bridge, client, daemon = bridge_app
    owner, _ = await _live_owner(bridge, conversation_id="+00000000009")
    outcome, _ = await _act(client, _send("a-dm", owner, subject="+00000000009", direct=True))
    assert outcome == "complete"
    assert len(daemon.sent) == 1
    assert daemon.sent[0]["params"]["recipient"] == ["+00000000009"]


@pytest.mark.parametrize("result_shape", ["object", "string"])
@pytest.mark.parametrize("mime,filename,voice", [
    ("image/png", "generated.png", False),
    ("video/mp4", "generated.mp4", False),
    ("audio/mpeg", "generated.mp3", False),
    ("audio/ogg", "generated.ogg", True),
    ("application/pdf", "generated.pdf", False),
    ("application/octet-stream", "generated.bin", False),
])
async def test_capture_binds_custody_handles_before_the_journal_handoff(
        clean_pg_url, tmp_path, result_shape, mime, filename, voice):
    """Finding 3 at the real boundary: an attachment event captured through
    the REAL SSE daemon path lands in the journal with
    `MediaRef.platform_id` already rebound to the custody hash key — and
    the app-side `BridgeMediaSource`, built on the live /v1 server, fetches
    the SAME bytes by that key. Nothing is preseeded: the only bytes under
    the key are the ones `_custody` wrote during capture."""
    payload = b"real-attachment-bytes"
    daemon = FakeSignalDaemon(attachments={"upstream-att-1": payload},
                              attachment_result_shape=result_shape)
    daemon_client = TestClient(TestServer(daemon.app()))
    await daemon_client.start_server()
    daemon.url = str(daemon_client.make_url("")).rstrip("/")
    _projection(tmp_path)
    async with _intake_door(clean_pg_url) as (_, _, intake):
        cfg = _cfg(tmp_path, signal_http=daemon.url, database_url=clean_pg_url, intake=intake)
        cfg.attach_dir.mkdir(parents=True, exist_ok=True)
        bridge, publisher, client = await _spawn(cfg)
        try:
            event = {"envelope": {
                "source": SENDER, "sourceNumber": SENDER, "timestamp": 7001,
                "dataMessage": {
                    "message": "with-attachment", "timestamp": 7001,
                    "groupInfo": {"groupId": ROOM},
                    "attachments": [{"id": "upstream-att-1", "contentType": mime,
                                     "filename": filename, "voiceNote": voice}]}}}
            await _captured(bridge, daemon, [event])
            rec = next(r for r in bridge.journal.recover() if "envelope" in r)
            env = wrapper.Envelope.from_fields(rec["envelope"])
            key = hashlib.sha256(payload).hexdigest()[:32]
            assert env.message["media"][0]["platform_id"] == key
            assert env.message["media"][0]["media_type"] == mime
            assert env.message["media"][0]["filename"] == filename
            assert env.message["media"][0]["voice_note"] == voice
            assert env.attachments[0]["key"] == key
            source = BridgeMediaSource("signal", _endpoint(client))
            got = await source.fetch(ref=MediaRef(platform_id=key))
            assert got.available is True and got.data == payload
            assert not (await source.fetch(ref=MediaRef(platform_id="upstream-att-1"))).available
        finally:
            await _teardown(bridge, publisher, client)
            await daemon_client.close()


async def test_capture_publishes_in_order_through_intake_outage(
        clean_pg_url, tmp_path, daemon):
    _projection(tmp_path)
    async with _intake_door(clean_pg_url) as (intake_client, intake_engine, _):
        proxy = TcpProxy(intake_client.host, intake_client.port)
        await proxy.start()
        cfg = _cfg(tmp_path, signal_http=daemon.url, database_url=clean_pg_url,
                   intake=IntakeSettings(f"http://127.0.0.1:{proxy.port}", INTAKE_CREDENTIAL))
        bridge, publisher, client = await _spawn(cfg)
        try:
            proxy.set_up(False)
            await _captured(bridge, daemon, [
                sig_event(SENDER, "first", 1001), sig_event(SENDER, "second", 1002)])
            await _wait_for(lambda: len([
                r for r in bridge.journal.recover() if "envelope" in r]) >= 2)
            recs = bridge.journal.recover()
            assert all("envelope" not in r for r in recs[:bridge._replay_offset])
            proxy.set_up(True)
            await _wait_for(lambda: _drained(bridge))
            await _captured(bridge, daemon, [sig_event(SENDER, "third", 1003)])
            await _wait_for(lambda: _drained(bridge))
            bodies = [e.message["body"] for e in await _intake_envelopes(intake_engine)]
            assert bodies[:2] == ["first", "second"] and "third" in bodies
        finally:
            await _teardown(bridge, publisher, client)
            await proxy.close()


async def test_receipt_intent_frozen_in_envelope(bridge_app):
    """Receipt eligibility is decided AT CAPTURE and frozen in `env.receipt`:
    an addressed (mentioning) event gets intent; an ambient room message
    does not — though both are admitted."""
    bridge, _, daemon = bridge_app
    await _captured(bridge, daemon, [
        sig_event(SENDER, "ambient hello", 1101),
        sig_event(SENDER, "￼ hey", 1102, mention_own=True)])
    await _wait_for(lambda: len([
        r for r in bridge.journal.recover() if "envelope" in r]) >= 2)
    recs = [r for r in bridge.journal.recover() if "envelope" in r]
    envs = [wrapper.Envelope.from_fields(r["envelope"]) for r in recs]
    by_ts = {e.sent_ms: e for e in envs}
    assert by_ts[1101].receipt is None             # ambient — no intent
    assert by_ts[1102].receipt == {"emoji": "👍"}  # addressed — intent frozen


async def test_receipt_sent_once_for_addressed_event(bridge_app):
    """The full path: capture (intent frozen) → enqueue → durable receipt →
    exactly one upstream reaction and one confirmed action row."""
    bridge, _, daemon = bridge_app
    await _captured(bridge, daemon, [
        sig_event(SENDER, "￼ hey", 1201, mention_own=True)])
    await _wait_for(lambda: len(daemon.reactions) >= 1)
    assert len(daemon.reactions) == 1
    import sqlalchemy as sa

    from nora.infra.sql.schema import BRIDGE_ACTION
    async with asyncio.timeout(8):
        while True:
            async with bridge.store._engine.connect() as conn:
                rows = (await conn.execute(sa.select(BRIDGE_ACTION).where(
                    BRIDGE_ACTION.c.op == "react"))).mappings().all()
            if len(rows) == 1 and rows[0]["state"] == "confirmed":
                break
            await asyncio.sleep(0.05)
    assert len(daemon.reactions) == 1
    assert rows[0]["action_id"].startswith("receipt:v1:")


async def test_unaddressed_capture_gets_no_receipt(bridge_app):
    """An admitted but unaddressed room message IS enqueued — ambient
    retention — but grows no reaction and no action row."""
    bridge, _, daemon = bridge_app
    await _captured(bridge, daemon, [sig_event(SENDER, "ambient", 1301)])
    await _wait_for(lambda: _drained(bridge))
    await asyncio.sleep(0.3)  # a receipt task would have run by now
    assert len(daemon.reactions) == 0


async def test_denied_room_is_never_journaled(bridge_app):
    """A denied room leaves no body, no envelope, no journal line."""
    bridge, _, daemon = bridge_app
    await _captured(bridge, daemon, [
        sig_event(SENDER, "off-limits", 1401, group="g-denied")],
        deadline_s=1.5)
    recs = [r for r in bridge.journal.recover() if "envelope" in r]
    assert recs == []


async def test_denied_sender_mention_captured_but_no_receipt(bridge_app):
    """room_receipt_senders is the group receipt allowlist: a sender OUTSIDE
    it who @-mentions Nora in an admitted room is still CAPTURED and
    enqueued — retention — but deterministically gets no reaction."""
    bridge, _, daemon = bridge_app
    await _captured(bridge, daemon, [
        sig_event("+00000000009", "￼ hey", 1402, mention_own=True)])
    await _wait_for(lambda: _drained(bridge))
    await asyncio.sleep(0.3)
    assert len(daemon.reactions) == 0
    # …but the event was still captured and published.
    assert len(await _intake_envelopes(bridge.store._engine)) == 1


async def test_wildcard_room_member_addressed_gets_receipt(
        bridge_app, tmp_path):
    """`*` in room_receipt_senders grants any room member receipt
    eligibility — still requiring the deterministic addressed check."""
    _projection(tmp_path, room_receipt_senders={ROOM: ["*"]})
    bridge, _, daemon = bridge_app
    await _captured(bridge, daemon, [
        sig_event("+00000000009", "￼ hey", 1403, mention_own=True)])
    await _wait_for(lambda: len(daemon.reactions) >= 1)
    assert len(daemon.reactions) == 1


async def test_journal_entry_without_intent_stays_silent(bridge_app):
    """A journal record carrying NO receipt intent — captured before the
    feature, or ineligible — never grows a reaction on replay even with
    receipts enabled now."""
    bridge, _, daemon = bridge_app
    env = _envelope("src-ambient", receipt=None)
    bridge.journal.append({"envelope": env.to_fields()})
    bridge._dirty.set()  # what _handle does after every append
    await _wait_for(lambda: _drained(bridge))
    await asyncio.sleep(0.3)
    assert len(daemon.reactions) == 0


async def test_revoked_intent_suppresses_queued_receipt(
        clean_pg_url, tmp_path, daemon):
    _projection(tmp_path)
    async with _intake_door(clean_pg_url) as (intake_client, _, _):
        proxy = TcpProxy(intake_client.host, intake_client.port)
        await proxy.start()
        cfg = _cfg(tmp_path, signal_http=daemon.url, database_url=clean_pg_url,
                   intake=IntakeSettings(f"http://127.0.0.1:{proxy.port}", INTAKE_CREDENTIAL))
        bridge, publisher, client = await _spawn(cfg)
        try:
            proxy.set_up(False)
            await _captured(bridge, daemon, [sig_event(SENDER, "￼ hey", 1501, mention_own=True)])
            await _wait_for(lambda: len([
                r for r in bridge.journal.recover() if "envelope" in r]) >= 1)
            _projection(tmp_path, receipt_emoji="")  # revoke before recovery
            proxy.set_up(True)
            await _wait_for(lambda: _drained(bridge))
            await asyncio.sleep(0.3)
            assert len(daemon.reactions) == 0
        finally:
            await _teardown(bridge, publisher, client)
            await proxy.close()


async def test_receipt_reserve_failure_retries_without_restart(
        clean_pg_url, tmp_path, daemon):
    _projection(tmp_path)
    async with _intake_door(clean_pg_url) as (_, _, intake):
        gated = GatedEngine(clean_pg_url)
        gated.down = True
        cfg = _cfg(tmp_path, signal_http=daemon.url, database_url=clean_pg_url, intake=intake)
        bridge, publisher, client = await _spawn(cfg, store=SqlBridgeStore(gated))
        try:
            await _captured(bridge, daemon, [sig_event(SENDER, "￼ hey", 1601, mention_own=True)])
            await _wait_for(lambda: _drained(bridge))
            await _wait_for(lambda: bool(bridge._pending_receipts))
            assert len(daemon.reactions) == 0
            canonical_id = next(iter(bridge._pending_receipts))
            gated.down = False
            await _wait_for(lambda: not bridge._pending_receipts)
            assert len(daemon.reactions) == 1
            assert (await bridge.store.action(
                bridge._receipt_action_id(canonical_id)))["state"] == "confirmed"
        finally:
            await _teardown(bridge, publisher, client)


# ---- closed typed owner authority + durable pending-row mapping -------------


async def test_owner_gate_denies_every_unbound_shape(bridge_app):
    """Closed set, closed state: every malformed, unbound, foreign-platform,
    wrong-target, resolved, expired or evidence-free owner is refused BEFORE
    the CAS — zero upstream effects, zero action rows."""
    bridge, client, daemon = bridge_app
    foreign, _rid = await _live_owner(bridge, platform="whatsapp")
    wrong_target, _ = await _live_owner(bridge, conversation_id="conv-other")
    resolved, _ = await _live_owner(bridge, delivery_status="sent")
    expired_otp, _ = await _otp_owner(
        bridge, expires_in=timedelta(minutes=-1))
    no_pending_otp, _ = await _otp_owner(bridge, with_pending=False)
    foreign_otp, _ = await _otp_owner(bridge, platform="whatsapp")

    denied = {
        "malformed work id": {"kind": "work", "id": "w-xyz", "generation": 1},
        "no such work": {"kind": "work", "id": "w-999999", "generation": 1},
        "work missing generation": {"kind": "work", "id": "w-1"},
        "unbound live_invocation": {"kind": "live_invocation", "id": "app"},
        "live: foreign platform row": foreign, "live: wrong conversation": wrong_target,
        "live: row already resolved": resolved, "otp: expired": expired_otp,
        "otp: no pending outbound row": no_pending_otp, "otp: foreign platform": foreign_otp,
    }
    for name, owner in ((said.replace(" ", "-"), owner) for said, owner in denied.items()):
        assert (await _act(client, _send(name, owner)))[0] == "denied", name
        assert await bridge.store.action(name) is None, name
    # What a bridge does of its own is nobody's to ask for, whatever its journal holds.
    for owner in (None, {"kind": "nope", "id": "1"}, {},
                  {"kind": "event_receipt", "id": "seen"}):
        outcome, _ = await _act(client, _send("deny", owner))
        assert outcome == "status 400", owner
        assert await bridge.store.action("deny") is None
    assert len(daemon.sent) == 0


async def test_work_owner_real_row_authority(bridge_app):
    """A real live `bridge_work` row with matching conversation/generation
    executes; the same owner with a stale generation or terminal state is
    denied before any effect."""
    bridge, client, daemon = bridge_app
    owner = await _work_owner(bridge, generation=3)
    assert (await _act(client, _send("w-ok", owner)))[0] == "complete"
    assert len(daemon.sent) == 1
    # The row moved on: the claim is dead.
    stale = await _work_owner(bridge, generation=1)
    stale["generation"] = 0
    refused = {
        "w-stale": stale,
        # Terminal work keeps no authority.
        "w-dead": await _work_owner(bridge, state="done"),
        # A re-parked row is not acting either: only the next claimer's generation may sign.
        "w-parked": await _work_owner(bridge, state="pending", lease_seconds=None),
        # A lease the database's clock reads as dead, whether or not a sweep has run.
        "w-lapsed": await _work_owner(bridge, lease_seconds=-60),
        "w-alien": await _work_owner(bridge, platform="discord"),
    }
    for name, owner in refused.items():
        assert (await _act(client, _send(name, owner)))[0] == "denied", name
    assert len(daemon.sent) == 1


async def test_renew_lease_is_fenced(bridge_app):
    """`renew_lease` extends only the CURRENT holder's lease — a stale
    generation, a foreign holder, a re-parked row or a dead lease all write
    nothing and answer False."""
    bridge, _, _ = bridge_app
    owner = await _work_owner(bridge, generation=1, lease_seconds=60)
    wid = int(owner["id"][2:])
    store = bridge.store
    assert await store.renew_lease(
        wid, generation=1, owner="nora-test", lease_seconds=600) is True
    async with store._engine.begin() as conn:
        until = (await conn.execute(sa.select(
            BRIDGE_WORK.c.leased_until).where(
            BRIDGE_WORK.c.id == wid))).scalar_one()
        assert until > datetime.now(UTC) + timedelta(minutes=9)
    # Stale generation / foreign holder / wrong state / dead lease.
    assert await store.renew_lease(
        wid, generation=0, owner="nora-test", lease_seconds=600) is False
    assert await store.renew_lease(
        wid, generation=1, owner="someone-else", lease_seconds=600) is False
    parked = await _work_owner(bridge, state="pending", lease_seconds=None)
    assert await store.renew_lease(
        int(parked["id"][2:]), generation=1, owner="nora-test",
        lease_seconds=600) is False
    lapsed = await _work_owner(bridge, lease_seconds=-60)
    assert await store.renew_lease(
        int(lapsed["id"][2:]), generation=1, owner="nora-test",
        lease_seconds=600) is False


async def test_expire_leases_respects_a_live_hold_on_the_room(bridge_app):
    """An expired lease alone is not a dead owner: while the room's hold is live in
    `room_hold` — every process's proof that a turn still speaks there — the row keeps its
    claim. Releasing the hold lets the sweep re-park it."""
    bridge, _, _ = bridge_app
    store = bridge.store
    owner = await _work_owner(bridge, lease_seconds=-60)  # already dead
    wid = int(owner["id"][2:])
    holds = SqlRoomHolds(store._engine)
    assert await holds.take(f"signal:{ROOM}", "live-holder")
    await store.expire_leases()
    async with store._engine.begin() as conn:
        state = (await conn.execute(sa.select(
            BRIDGE_WORK.c.state).where(
            BRIDGE_WORK.c.id == wid))).scalar_one()
    assert state == "running"  # a live hold: the claim is not stolen
    await holds.release(f"signal:{ROOM}", "live-holder")
    await store.expire_leases()
    async with store._engine.begin() as conn:
        state, gen = (await conn.execute(sa.select(
            BRIDGE_WORK.c.state, BRIDGE_WORK.c.generation).where(
            BRIDGE_WORK.c.id == wid))).one()
        # Holder gone: re-parked AND generation-bumped — a finish that
        # raced the expire→reclaim window carries the stale generation
        # and lands nothing.
        assert state == "pending" and gen == int(owner["generation"]) + 1


async def test_otp_send_end_to_end_same_pending_row_redacted(bridge_app):
    """The REAL deliverer path `OtpService` drives: bound otp_challenge
    owner → `store.append` (pending audit row, code MASKED) → bridge
    validates challenge + row → effect → confirmed → the SAME row is marked
    sent. The action's persisted request never holds the cleartext code,
    while the request HASH still fences a different code on the same id."""
    from nora.doctrine.loader import Doctrine
    from nora.domain.audience import ONE_TIME_CODE
    from nora.domain.ports import ConversationTarget
    from nora.engagement.stages import deliver
    from nora.infra.sql.record_store import SqlRecordStore
    from nora.obs.metrics import Metrics

    bridge, client, daemon = bridge_app
    _o, cid = await _otp_owner(bridge, with_pending=False)
    adapter = _adapter(client)
    bound = adapter.bind_owner(ActionOwner(kind="otp_challenge", id=cid))
    records = SqlRecordStore(bridge.store._engine)
    handle = deliver.build(
        store=records, adapter=bound,
        target=ConversationTarget("signal", ROOM, "group"),
        doctrine=Doctrine(
            sections=(), text="<nora_doctrine>otp</nora_doctrine>",
            doctrine_text="otp", sha256="deadbeef", runtime_context="",
            loaded_at=0.0),
        canary="CANARY", tag_id=f"otp-{cid}", nora_sender_id=OWN,
        conversation_id=ROOM, budgets={"message_send": 1},
        terminal=frozenset(), metrics=Metrics(), audience=ONE_TIME_CODE,
        composer=None)
    ok = await handle.deliverer.deliver(
        "314159 is your Nora sign-in code. It expires in 5 minutes. "
        "Nobody will ever ask you for it, not even Nora.",
        source=ONE_TIME_CODE,
        record_text="······ is your Nora sign-in code. It expires in "
                    "5 minutes. Nobody will ever ask you for it, not even Nora.")
    assert ok is True
    assert len(daemon.sent) == 1  # the REAL code left on the wire only
    async with bridge.store._engine.connect() as conn:
        act = (await conn.execute(sa.select(BRIDGE_ACTION).where(
            BRIDGE_ACTION.c.owner_id == cid))).mappings().one()
        msg = (await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.id == act["message_id"]))).mappings().one()
    assert act["state"] == "confirmed"
    assert act["owner_kind"] == "otp_challenge" and cid not in act["action_id"]
    # The SAME pending audit row got the confirmation — no second outbound.
    assert msg["delivery_status"] == "sent" and msg["is_nora"] == 1
    assert f"otp-{cid}" in msg["raw_json"]
    # Credential never rests: stored request is redacted, hash stayed full.
    assert "314159" not in json.dumps(act["request"])
    assert act["request"]["text"] == "[redacted]"
    await adapter.close()


async def test_live_invocation_bound_by_deliverer_record_first(bridge_app):
    """An UNBOUND bridge adapter through `Deliverer` mints its durable owner
    from the pending audit row it just committed — the row that does not
    exist until `append` lands is exactly the row that authorizes the send."""
    from nora.doctrine.loader import Doctrine
    from nora.domain.ports import ConversationTarget
    from nora.engagement.stages import deliver
    from nora.infra.sql.record_store import SqlRecordStore
    from nora.obs.metrics import Metrics

    bridge, client, daemon = bridge_app
    adapter = _adapter(client)
    handle = deliver.build(
        store=SqlRecordStore(bridge.store._engine), adapter=adapter,
        target=ConversationTarget("signal", ROOM, "group"),
        doctrine=Doctrine(
            sections=(), text="<nora_doctrine>live</nora_doctrine>",
            doctrine_text="live", sha256="deadbeef", runtime_context="",
            loaded_at=0.0),
        canary="CANARY", tag_id="live-tag-1", nora_sender_id=OWN,
        conversation_id=ROOM, budgets={"message_send": 1},
        terminal=frozenset(), metrics=Metrics(), audience="tag",
        composer=None)
    assert await handle.deliverer.deliver("spoken reply") is True
    assert len(daemon.sent) == 1
    async with bridge.store._engine.connect() as conn:
        act = (await conn.execute(sa.select(BRIDGE_ACTION).where(
            BRIDGE_ACTION.c.owner_kind == "live_invocation"))).mappings().one()
        msg = (await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.id == act["message_id"]))).mappings().one()
    # The owner IS the pending row it confirmed — bound record-first.
    assert act["owner_id"] == str(act["message_id"])
    assert act["state"] == "confirmed"
    assert msg["delivery_status"] == "sent"
    await adapter.close()


async def test_a_second_code_on_one_otp_action_is_never_sent(bridge_app):
    """`request_hash` is over the REDACTED request, or it would give the code
    back: a second text on one challenge's action replays, and never leaves.
    One challenge has one code, so nothing needs the code to fence."""
    bridge, client, daemon = bridge_app
    owner, cid = await _otp_owner(bridge)
    for text in ("code is 111111", "code is 222222", "code is 111111"):
        assert (await _act(client, _send(f"{cid}:send:0", owner, text=text)))[0] == "complete"
        assert len(daemon.sent) == 1  # the second code never left


async def test_uncertain_send_reaches_deliverer_as_uncertain(bridge_app):
    """A lost upstream answer reaches the Deliverer as `send_uncertain`:
    the action row persists `uncertain`, the audit row RESOLVES (a pending
    row would keep the live_invocation owner valid and invite a blind
    second send), and no second send is attempted."""
    from nora.doctrine.loader import Doctrine
    from nora.domain.ports import ConversationTarget
    from nora.engagement.stages import deliver
    from nora.infra.sql.record_store import SqlRecordStore
    from nora.obs.metrics import Metrics

    bridge, client, daemon = bridge_app
    adapter = _adapter(client)
    records = SqlRecordStore(bridge.store._engine)
    handle = deliver.build(
        store=records, adapter=adapter,
        target=ConversationTarget("signal", ROOM, "group"),
        doctrine=Doctrine(
            sections=(), text="<nora_doctrine>u</nora_doctrine>",
            doctrine_text="u", sha256="deadbeef", runtime_context="",
            loaded_at=0.0),
        canary="CANARY", tag_id="live-tag-unc", nora_sender_id=OWN,
        conversation_id=ROOM, budgets={"message_send": 1},
        terminal=frozenset(), metrics=Metrics(), audience="tag",
        composer=None)
    daemon.drop_next_rpc = 1  # send lands, answer lost
    assert await handle.deliverer.deliver("maybe landed") is False
    assert handle.deliverer.last_outcome == "send_uncertain"
    assert len(daemon.sent) == 1  # ONE effect; nothing retried blindly
    async with bridge.store._engine.connect() as conn:
        act = (await conn.execute(sa.select(BRIDGE_ACTION).where(
            BRIDGE_ACTION.c.owner_kind == "live_invocation"))).mappings().one()
        msg = (await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.id == act["message_id"]))).mappings().one()
    assert act["state"] == "uncertain"
    # Resolved as its own terminal disposition — never `pending` (a live
    # owner would invite a blind resend), never `failed` (an outcome nobody
    # disproved is not a proven non-send).
    assert msg["delivery_status"] == "uncertain"
    await adapter.close()


async def test_lost_post_answer_reconciles_same_row_by_get(bridge_app):
    """A send whose answer was lost is not sent a second time: the client asks for the record of
    its id, which names the SAME reservation. One that was done reads as delivered, no record
    leaves an act in flight uncertain, and one of another line is never claimed."""
    from nora.domain.ports import ConversationTarget

    bridge, client, _ = bridge_app

    async def pending_row() -> int:
        async with bridge.store._engine.begin() as conn:
            return (await conn.execute(sa.insert(MESSAGES).values(
                platform="signal", conversation_id=ROOM,
                conversation_type="group", sender_id=OWN, ts=1,
                body="x", is_nora=1, delivery_status="pending",
                raw_json="{}").returning(MESSAGES.c.id))).scalar_one()

    async def seed(mid: int, state: str, *, bound_id: int | None = None) -> None:
        """A `live_invocation` row exactly as the bridge persisted it:
        owner.id == message_id == the pending audit row, action_id the
        deterministic `{owner.id}:send:0` the bound client mints."""
        async with bridge.store._engine.begin() as conn:
            await bridge.store.reserve_action(
                conn, action_id=f"{mid}:send:0", platform="signal",
                account_key=ACCT, owner_kind="live_invocation",
                owner_id=str(mid if bound_id is None else bound_id),
                owner_generation=None, op="send",
                request={"target": {"kind": "group", "id": ROOM}, "text": "x"},
                message_id=mid if bound_id is None else bound_id)
            await bridge.store.action_state(
                conn, f"{mid}:send:0", state, platform_ref=f"ref-{mid}")

    async def lost(_operation):  # after the call
        raise BridgeUnavailableError("the answer was lost")

    target = ConversationTarget("signal", ROOM, "group")

    def adapter_for(mid: int) -> BridgeAdapter:
        adapter = _adapter(client, ActionOwner(kind="live_invocation", id=str(mid)))
        adapter._calls.submit = lost
        return adapter

    # Landed `confirmed` for this line → ok, NO second upstream send.
    mid = await pending_row()
    await seed(mid, "confirmed")
    res = await adapter_for(mid).send(target=target, text="x")
    assert res.ok is True

    # The same id for ANOTHER line → cannot claim → uncertain.
    mid, other = await pending_row(), await pending_row()
    await seed(mid, "confirmed", bound_id=other)
    res = await adapter_for(mid).send(target=target, text="x")
    assert res.ok is False and res.uncertain is True

    # An absent row cannot disprove a POST that is still in flight.
    mid = await pending_row()
    res = await adapter_for(mid).send(target=target, text="x")
    assert res.ok is False and res.uncertain is True


def _envelope(sk: str, receipt: dict | None):
    from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
    source_key = canonical_source_key("signal", ACCT, ROOM, "message", sk)
    return Envelope(
        platform="signal", account_key=ACCT, kind="message", source_key=source_key,
        event_id=event_id(source_key, key=b"test-correlation-key", key_version=1),
        conversation_id=ROOM, conversation_type="group",
        sender_id=SENDER, sender_name="Peer", sent_ms=1000,
        received_ms=1000, queued_ms=1000, time_quality="upstream",
        message={"platform": "signal", "conversation_id": ROOM,
                 "conversation_type": "group", "sender_id": SENDER,
                 "sender_name": "Peer", "timestamp": 1000,
                 "body": "x", "raw": {}, "message_id": ""},
        attachments=(), trace={}, receipt=receipt, admission_rev=0)


# ---- app-initiated action trace links (W3C, standard headers) -----------------


async def test_an_act_is_in_the_trace_of_the_turn_that_asked_for_it(
        bridge_app, exported_spans):
    bridge, client, daemon = bridge_app
    owner = await _work_owner(bridge, generation=3)

    from opentelemetry import trace

    tracer = trace.get_tracer("test.action.attempt")
    async with BridgeCalls(_endpoint(client)) as calls:
        with tracer.start_as_current_span("test.attempt") as attempt:
            outcome, _ = await calls.submit(_send("a-link", owner))
    assert outcome == "complete"
    assert len(daemon.sent) == 1

    attempt_ctx = attempt.get_span_context()
    spans = {s.name: s for s in exported_spans.get_finished_spans()}
    # Its parent is the attempt, or the request between them where this process traces those.
    assert spans["queue.deliver"].parent is not None
    assert spans["queue.deliver"].context.trace_id == attempt_ctx.trace_id


async def test_an_invalid_or_absent_action_context_never_blocks(
        bridge_app, exported_spans):
    """A garbage or missing `traceparent` names no trace: the action still executes."""
    bridge, client, daemon = bridge_app
    owner = await _work_owner(bridge, generation=3)

    for i, tp in enumerate(
            ["not-a-traceparent",
             "00-00000000000000000000000000000000-0000000000000000-01"]):
        assert (await _act(client, _send(f"bad-{i}", owner), traceparent=tp))[0] == "complete", tp
    # And a request with no headers at all still executes.
    assert (await _act(client, _send("none", owner)))[0] == "complete"
    assert len(daemon.sent) == 3

    delivers = [s for s in exported_spans.get_finished_spans()
                if s.name == "queue.deliver"]
    assert len(delivers) == 3
    assert len({s.context.trace_id for s in delivers}) == 3


@pytest.mark.parametrize("refused", [False, True])
async def test_teardown_finishes_an_inflight_receipt_before_disposing_its_database(
    clean_pg_url, tmp_path, daemon, refused,
):
    from aiohttp import web

    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_response(request):
        response = await daemon.rpc(request)
        entered.set()
        await release.wait()
        return response

    if refused:
        daemon.rpc_errors.add("sendReaction")
    app = web.Application()
    app.router.add_post("/api/v1/rpc", delayed_response)
    upstream = TestClient(TestServer(app))
    await upstream.start_server()
    _projection(tmp_path)
    async with _intake_door(clean_pg_url) as (_, _, intake):
        cfg = _cfg(tmp_path, signal_http=str(upstream.make_url("")).rstrip("/"),
                   database_url=clean_pg_url, intake=intake)
        bridge, publisher, client = await _spawn(cfg)
        shutdown = None
        try:
            env = _envelope("delayed-receipt", receipt={"emoji": "👍"})
            env.message["mentions"] = [OWN]
            bridge.journal.append({"envelope": env.to_fields()})
            bridge._publisher.wake()
            async with asyncio.timeout(8):
                await entered.wait()
                assert daemon.rpc_calls == ["sendReaction"]
                action_id = bridge._receipt_action_id(env.event_id)
                assert (await bridge.store.action(action_id))["state"] == "started"
                shutdown = asyncio.create_task(_teardown(bridge, publisher, client))
                await bridge._publisher._stop.wait()
                assert publisher.cancelling() == 0 and not publisher.done()
                release.set()
                done, _ = await asyncio.wait({shutdown}, timeout=5)
                assert shutdown in done, "publisher stop lost its wake during receipt completion"
                await shutdown
            assert not publisher.cancelled()
            try:
                row = await bridge.store.action(action_id)
                assert row["state"] == ("uncertain" if refused else "confirmed")
            finally:
                await bridge.store._engine.dispose()
        finally:
            release.set()
            await (_teardown(bridge, publisher, client) if shutdown is None else shutdown)
            await upstream.close()


@pytest.mark.parametrize("daemon", [{
    "up-one": b"blob-one", "up-two": b"blob-two",
    "up-good": b"ok-bytes", "up-evt": b"evt-bytes",
}], indirect=True)
class TestSignalCustodyBinding:
    async def test_custody_rebinds_the_serialized_platform_id(self, bridge_app):
        """Finding 3: after `_custody`, `msg.media[i].platform_id` IS the
        hash key bytes answer to — the app fetches the reference it was
        handed, not the upstream handle that no byte answers to."""
        bridge, _, daemon = bridge_app
        cfg = bridge.cfg
        cfg.attach_dir.mkdir()
        msg = NormalizedMessage(
            platform="signal", conversation_id="g",
            conversation_type="group", sender_id="+1", sender_name=None,
            timestamp=1, body="", raw={},
            media=(MediaRef(platform_id="up-one",
                            media_type="image/png", filename="a.png"),
                   MediaRef(platform_id="up-two",
                            media_type="image/png", filename="b.png")))
        bound, attachments = await bridge._custody(msg)
        assert daemon.attachment_reads == ["up-one", "up-two"]
        key_one = hashlib.sha256(b"blob-one").hexdigest()[:32]
        key_two = hashlib.sha256(b"blob-two").hexdigest()[:32]
        # Index-stable rebind — every ref points at ITS custody key.
        assert [r.platform_id for r in bound.media] == [key_one, key_two]
        assert [a["key"] for a in attachments] == [key_one, key_two]
        assert (cfg.attach_dir / key_one).read_bytes() == b"blob-one"
        assert (cfg.attach_dir / key_two).read_bytes() == b"blob-two"

    async def test_a_failed_download_keeps_the_upstream_handle(
            self, bridge_app):
        """A custody failure does not fabricate a key: the ref keeps its
        upstream id and no attachment record claims custody — the app's
        fetch is honest `unavailable`, not a 404 under a wrong key."""
        bridge, _, daemon = bridge_app
        cfg = bridge.cfg
        cfg.attach_dir.mkdir()
        msg = NormalizedMessage(
            platform="signal", conversation_id="g",
            conversation_type="group", sender_id="+1", sender_name=None,
            timestamp=1, body="", raw={},
            media=(MediaRef(platform_id="up-missing"),
                   MediaRef(platform_id="up-good")))
        bound, attachments = await bridge._custody(msg)
        assert next(
            r.platform_id for r in bound.media) == "up-missing"
        assert len(attachments) == 1
        assert daemon.attachment_reads == ["up-missing", "up-good"]

    async def test_custody_binds_before_the_journal_append(
            self, bridge_app):
        """The journal holds the BOUND reference — read the journaled
        envelope's `message.media` back and it names custody keys, not
        upstream handles (the actual handoff the app replays)."""
        bridge, _, daemon = bridge_app
        cfg = bridge.cfg
        cfg.attach_dir.mkdir()
        event = {"envelope": {
            "source": SENDER, "sourceNumber": SENDER, "timestamp": 9,
            "dataMessage": {"message": "pic", "timestamp": 9,
                            "groupInfo": {"groupId": ROOM},
                            "attachments": [{"id": "up-evt",
                                             "contentType": "image/png",
                                             "filename": "p.png"}]}}}
        await bridge._handle(event)
        assert daemon.attachment_reads == ["up-evt"]
        rec = next(r for r in bridge.journal.recover()
                   if "envelope" in r)
        env = wrapper.Envelope.from_fields(rec["envelope"])
        media = env.message["media"]
        key = hashlib.sha256(b"evt-bytes").hexdigest()[:32]
        assert media[0]["platform_id"] == key
        assert (cfg.attach_dir / key).read_bytes() == b"evt-bytes"
