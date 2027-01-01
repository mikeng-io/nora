"""Signal's durable bridge for journaled capture and fenced outbound actions.

Probe the journal before the daemon starts receiving. An action left started
after a restart retains uncertainty.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import logging
import os
import pty
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

import nora.memory as memory
from nora.app.stopping import until_stopped
from nora.domain.actions import ActionOwner
from nora.domain.models import ConversationTarget
from nora.domain.ports import (
    LinkPreview,
    Mention,
    OutboundQuote,
    Style,
    TextStyle,
)
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import database_use_from_env, start_database
from nora.obs.bootstrap import end_tracing, start_tracing_from_environment
from nora.obs.logging import setup_logging
from nora.obs.metrics import Metrics
from nora.platform.bridge import telemetry as bt
from nora.platform.bridge.admission import AdmissionList, UnknownAccessDrops
from nora.platform.bridge.clearing import clearing_of
from nora.platform.bridge.contract import MAX_FILE_BYTES, RATE_LIMITED
from nora.platform.bridge.custody import Custody, attached_file
from nora.platform.bridge.envelope import (
    Envelope,
    canonical_source_key,
    event_id,
)
from nora.platform.bridge.intake import IntakeSettings
from nora.platform.bridge.journal import Journal, JournalError, until_writable
from nora.platform.bridge.operations import WAIT, BridgeActionRecords, platform_effect
from nora.platform.bridge.projection import projected_room_unit
from nora.platform.bridge.rehydrate import (
    message_from_dict,
    message_to_dict,
    observation_to_dict,
)
from nora.platform.bridge.service import (
    ActionReply,
    DurableActionService,
    JournalCaptureSink,
    JournalPublisher,
    admits_command,
    admitted,
    receipt_intent_ids,
    receipt_via,
)
from nora.platform.bridge.serving import (
    JOURNAL_BROKEN,
    bridge_part,
    end_serving,
    health_parts,
    require_account_key,
    serve_not_set_up,
    services_from_env,
)
from nora.platform.signal.bridge_reads import SignalReads
from nora.platform.signal.media import SignalMediaSource
from nora.platform.signal.parser import parse_event, parse_link_command, parse_observations
from nora.platform.signal.poll import SignalPolls
from nora.platform.signal.react import SignalReactor
from nora.platform.signal.send import SignalSender
from nora.web.v1 import HealthPart
from nora.web.v1.services import Services

log = logging.getLogger("signal-bridge")
PLATFORM = "signal"
OFFERS = frozenset({"send", "react", "poll", "vote"})
#: How long signal-cli may take to end before it is killed.
_CHILD_SECONDS = 2.5
SIGNAL_CLI = "/usr/local/bin/signal-cli"
_NUMBER = re.compile(r"\+[1-9][0-9]{6,14}")  # E.164


def _signal_cli_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", "/data")) / "signal-cli"


def linked_accounts() -> list[str]:
    """The numbers signal-cli keeps an account of; none where its list cannot be read."""
    try:
        kept = json.loads((_signal_cli_home() / "data" / "accounts.json").read_bytes())["accounts"]
        # An account that was replaced keeps its entry without a number.
        return sorted({one["number"] for one in kept if one.get("environment") in (None, "LIVE")
                       and _NUMBER.fullmatch(one.get("number") or "")})
    except FileNotFoundError:
        return []
    except (OSError, ValueError, LookupError, TypeError, AttributeError) as exc:
        log.warning("signal-cli's list of accounts cannot be read: %s", type(exc).__name__)
        return []


@dataclass(frozen=True)
class BridgeConfig:
    """Everything the bridge reads — one place, importable for tests."""

    account_key: str
    services: Services
    signal_http: str
    signal_account: str
    port: int
    database_url: str
    journal_path: Path
    attach_dir: Path
    projection_dir: Path
    correlation_key: bytes
    key_version: int
    intake: IntakeSettings
    #: Where signal-cli downloads to. The bridge takes each file from it into its own folder.
    download_dir: Path = Path("/data/signal-cli/attachments")

    @classmethod
    def from_env(cls, signal_account: str | None = None) -> BridgeConfig:
        account_key = require_account_key(os.environ)
        return cls(
            account_key=account_key,
            services=services_from_env(os.environ),
            signal_http=os.environ.get("SIGNAL_CLI_HTTP", "http://127.0.0.1:18080"),
            signal_account=(os.environ["SIGNAL_ACCOUNT"] if signal_account is None
                            else signal_account),
            port=int(os.environ.get("NORA_BRIDGE_PORT", "18090")),
            intake=IntakeSettings.from_env(os.environ),
            database_url=os.environ["DATABASE_URL"],
            journal_path=Path(os.environ["NORA_BRIDGE_JOURNAL"]),
            attach_dir=Path(os.environ.get("NORA_BRIDGE_ATTACH_DIR", "/data/attachments")),
            download_dir=_signal_cli_home() / "attachments",
            projection_dir=Path(os.environ.get(
                "NORA_BRIDGE_PROJECTION_DIR", "/bridge-projection")),
            correlation_key=bytes.fromhex(os.environ["NORA_BRIDGE_CORRELATION_KEY"]),
            key_version=int(os.environ.get("NORA_BRIDGE_CORRELATION_KEY_VERSION", "1")),
        )


def _valid_account_key(cfg: BridgeConfig) -> None:
    key = cfg.account_key
    if not key or key == "default" or not key.replace(
            "-", "").replace("_", "").isalnum():
        raise ValueError("account_key must be a set, opaque [a-z0-9_-] value")


class _SignalExecutor:
    """Perform an action the ledger reserved. Every non-ok answer that is not a definitive
    `retryable` refusal is `uncertain`: a dropped answer may still have landed."""

    def __init__(self, sender: SignalSender, reactor: SignalReactor,
                 custody: Custody | None = None, polls: SignalPolls | None = None) -> None:
        self._sender = sender
        self._reactor = reactor
        self._custody = custody
        self._polls = polls

    async def __call__(self, action: dict[str, Any]) -> ActionReply:
        aid = str(action.get("action_id") or "")
        op = str(action.get("op") or "")
        r = action.get("request") or {}
        target = ConversationTarget(
            PLATFORM, str((r.get("target") or {}).get("id") or ""),
            str((r.get("target") or {}).get("kind") or ""))
        try:
            if op == "send":
                # A file that is not held refuses the send: never the words without the picture
                # they promise.
                asked = r.get("attachments") or ()
                files: list[Path] | str = [] if not asked else "attachment_missing"
                if asked and self._custody is not None:
                    files = self._custody.files_of(asked)
                if isinstance(files, str):
                    return ActionReply("rejected", kind=files, message="nothing was sent")
                res = await self._sender.send(
                    target, str(r.get("text") or ""),
                    mentions=tuple(
                        Mention(
                            start=int(m.get("start") or 0),
                            length=int(m.get("length") or 0),
                            recipient=str(m.get("recipient") or ""),
                            handle=m.get("handle"))
                        for m in r.get("mentions") or ()),
                    styles=tuple(
                        TextStyle(
                            start=int(s.get("start") or 0),
                            length=int(s.get("length") or 0),
                            style=Style(str(s.get("style") or "")))
                        for s in r.get("styles") or ()
                        if str(s.get("style") or "") in _STYLE_VALUES),
                    preview=self._preview(r.get("preview")),
                    attachments=tuple(map(attached_file, asked, files)),
                    quote=self._quote(r.get("quote")),
                    request_id=aid)
                if res.ok:
                    return ActionReply("confirmed", platform_ms=res.timestamp)
                if res.uncertain:  # the sender says of each failure whether it may have landed
                    return ActionReply("uncertain", kind="transport", message="send")
                return ActionReply(
                    "rejected", kind=RATE_LIMITED if res.retryable else "send_failed",
                    message=f"{WAIT}{res.retry_after:g}" if res.retry_after else "send refused")
            if op == "react":
                res = await self._reactor.react(
                    target, str(r.get("emoji") or ""),
                    to_author=str(r.get("to_author") or ""),
                    to_timestamp=r.get("to_timestamp"),
                    remove=bool(r.get("remove", False)), request_id=aid)
                return ActionReply("confirmed" if res.ok else "uncertain")
            if op in ("poll", "vote") and self._polls is not None:
                return await self._polls(op, target, r, aid)
            return ActionReply("rejected", kind="unsupported", message=op)
        except Exception as exc:  # noqa: BLE001 — effect boundary; logged by type, outcome stays honest
            log.error("effect error: %s", type(exc).__name__)
            return ActionReply(
                "uncertain", kind="transport", message=type(exc).__name__)

    @staticmethod
    def _quote(q: Any) -> OutboundQuote | None:
        """Signal threads on `ts` + `author_id` — a request missing either
        sends unthreaded, never a half quote signal-cli must refuse."""
        if not isinstance(q, dict) or not q.get("ts") \
                or not q.get("author_id"):
            return None
        return OutboundQuote(
            ts=int(q["ts"]), author_id=str(q["author_id"]),
            platform_message_id=(str(q["platform_message_id"])
                                 if q.get("platform_message_id") else None))

    @staticmethod
    def _preview(p: Any) -> LinkPreview | None:
        """`url` + `title` are mandatory on the wire; a request carrying
        less sends plain, exactly as `OpenGraphPreviewSource` decides it."""
        if not isinstance(p, dict) or not p.get("url") or not p.get("title"):
            return None
        return LinkPreview(
            url=str(p["url"]), title=str(p["title"]),
            description=str(p.get("description") or ""),
            image_data_uri=(str(p["image_data_uri"])
                            if p.get("image_data_uri") else None))


#: Wire values `Style` accepts — a request naming anything else drops the
#: style, never the send (the same refusal `Style(...)` would cost the
#: whole action inside the executor's try).
_STYLE_VALUES = frozenset(s.value for s in Style)


class Bridge:
    """Capture + durable /v1 actions. `store` is the action ledger; an effect
    may only run after the CAS reserves it, and a terminal CAS only moves a
    row THIS request started."""

    def __init__(
        self,
        cfg: BridgeConfig,
        *,
        sender: Any | None = None,
        reactor: Any | None = None,
        rpc_client: Callable[..., Any] | None = None,
        store: SqlBridgeStore | None = None,
        metrics: Metrics | None = None,
        effects: memory.EffectRecorder | None = None,
    ) -> None:
        _valid_account_key(cfg)
        self.cfg = cfg
        self._metrics = metrics
        self._admission = AdmissionList(cfg.projection_dir / f"{PLATFORM}.json")
        self._unknown_access = UnknownAccessDrops(PLATFORM, metrics)
        self.producer = cfg.intake.producer(cfg.journal_path)
        self.store = store or SqlBridgeStore(create_sql_engine(cfg.database_url))
        self.journal = Journal(cfg.journal_path)
        # `dm_recipients=None`: the identity.toml DM check lives app-side in
        # `send_via_bridge` — the bridge holds no policy file to re-check
        # against, and every other bridge platform trusts the app the same
        # way. CAVEAT: that check only fires when the app's set is POPULATED
        # (`send_via_bridge` skips it on an empty set, and the owner gate is
        # what still stands between a DM action and the wire).
        self.sender = sender or SignalSender(cfg.signal_http, dm_recipients=None)
        self.reactor = reactor or SignalReactor(cfg.signal_http)
        self._rpc = rpc_client or self._rpc_http
        self._media_source = SignalMediaSource(
            base_url=cfg.signal_http, max_bytes=MAX_FILE_BYTES)
        self._received: asyncio.Event = asyncio.Event()
        # canonical_id → env whose receipt reserve failed while enqueued;
        # retried by the publisher loop without a restart.
        self._pending_receipts: dict[str, Envelope] = {}
        self._custody_files = Custody(cfg.attach_dir, source=f"{PLATFORM}-bridge")
        self.reads = SignalReads(self._rpc, account=cfg.signal_account)
        # One ledger for what Nora asks and for receipts.
        self._executor = _SignalExecutor(
            self.sender, self.reactor, custody=self._custody_files, polls=SignalPolls(
                cfg.signal_http, account=cfg.signal_account, capture=self._handle_own,
                ledger=self.store, account_key=cfg.account_key))
        self._publisher = JournalPublisher(
            journal=self.journal, producer=self.producer,
            on_enqueued=self._receipt_step,
            retry_pending=self._retry_pending_receipts,
            has_pending=lambda: bool(self._pending_receipts),
            metrics=metrics)
        self.clearing = clearing_of(
            journal=self.journal, journal_path=cfg.journal_path, publisher=self._publisher,
            producer=self.producer, store=self.store, folders=(cfg.attach_dir, cfg.download_dir))
        self._sink = JournalCaptureSink(
            journal=self.journal, publisher=self._publisher,
            intent_for=self._capture_intent, metrics=metrics)
        self._stopping = False
        self._actions = DurableActionService(
            store=self.store, platform=PLATFORM,
            account_key=self.cfg.account_key, execute=self._executor,
            receipt_intents=self._receipt_intent_ids,
            ops=OFFERS, metrics=metrics,
            effects=effects, room_unit=self._projected_unit, ready=self._daemon_answers,
        )
        self.records = BridgeActionRecords(self._actions, source=f"{PLATFORM}-bridge")
        self._dirty = self._publisher._dirty

    @property
    def _replay_offset(self) -> int:
        return self._publisher.offset

    async def _daemon_answers(self) -> bool:
        """signal-cli takes a while to start. Asked before each act, so not of Signal's servers."""
        try:
            async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as session,
                        session.get(f"{self.cfg.signal_http}/api/v1/check")):
                return True
        except aiohttp.ClientConnectorError:
            return False
        except (aiohttp.ClientError, TimeoutError):
            return True  # somebody is there, and the act itself will tell

    async def _rpc_http(self, method: str, params: dict[str, Any]) -> Any:
        payload = {"jsonrpc": "2.0", "method": method, "params": params,
                   "id": "1"}
        async with aiohttp.ClientSession() as s, s.post(
                f"{self.cfg.signal_http}/api/v1/rpc", json=payload) as r:
            body = await r.json()
            if r.status != 200 or "error" in body:
                raise RuntimeError(f"{method}: {body.get('error') or r.status}")
            return body.get("result")

    def load_projection(self) -> dict[str, Any]:
        return self._admission.read()

    def _projected_unit(self, room: str) -> str | None:
        return projected_room_unit(self._admission.path, self.load_projection(), room)

    # ---- capture ----------------------------------------------------------

    async def capture(self, stop_receiving: Callable[[], None] = lambda: None) -> None:
        """Journal what signal-cli receives. When the journal cannot take it any more, receiving
        stops and Signal keeps the rest; what signal-cli has taken already is read to its end."""
        self.journal.probe()  # preflight before every receive window
        url = f"{self.cfg.signal_http}/api/v1/events"
        timeout = aiohttp.ClientTimeout(total=None, sock_read=None)
        # The journal and action API survive a signal-cli reconnect.
        backoff, stopped = 1.0, False
        while not stopped:
            try:
                async with (asyncio.timeout(None) as rest,
                            aiohttp.ClientSession(timeout=timeout) as session,
                            session.get(url) as resp):
                    resp.raise_for_status()
                    backoff = 1.0
                    async for raw in resp.content:
                        if not raw.startswith(b"data:"):
                            continue
                        event = json.loads(raw[5:])
                        await self._handle(event)
                        if self.journal.holding and not stopped:
                            stopped = True
                            stop_receiving()
                            rest.reschedule(asyncio.get_running_loop().time() + 10)
            except (aiohttp.ClientError, TimeoutError):
                if self._stopping:
                    return
                if stopped:
                    break
                log.warning(
                    "signal-cli event stream down; reconnecting in %.0fs",
                    backoff)
            if self._stopping:
                return
            if not stopped:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)
        raise JournalError("the journal cannot be written; receiving stopped")

    async def _handle_own(self, event: dict) -> None:
        await self._handle(event, own=True)

    async def _handle(self, event: dict, *, own: bool = False) -> None:
        msg = (parse_event(event, own_account=self.cfg.signal_account)
               or parse_link_command(event, own_account=self.cfg.signal_account))
        parsed = parse_observations(  # her own acts are recorded, never her own messages
            event, own_account="" if own else self.cfg.signal_account,
            account_key=self.cfg.account_key)
        observations = parsed.observations if parsed is not None else ()
        if msg is None and not observations:
            return
        proj = self.load_projection()
        self._unknown_access.judge(proj)
        conversation_id = (msg.conversation_id if msg is not None
                           else parsed.conversation_id)
        sender_id = (msg.sender_id if msg is not None
                     else parsed.sender_id)
        conversation_type = (msg.conversation_type if msg is not None
                             else "group")
        if not _admitted(proj, conversation_id, sender_id,
                         conversation_type) and not (msg is not None and admits_command(
                             proj, self._admission.first_account, msg)):
            return  # denied room: no body, no attachment bytes, no capture
        # A message and its first observation ride ONE envelope/obligation;
        # any further observations are observation-only envelopes on their
        # own upstream keys (a dataMessage carrying two previews).
        kind = ("message" if msg.edit_of is None and msg.touch is None
                else ("edit" if msg.edit_of else msg.touch.kind)
                ) if msg is not None else observations[0].object_kind
        # The ONE short producer root for this capture — its context is
        # frozen onto the envelope BEFORE the journal append inside
        # `_sink.capture` (docs/design/platform/README.md).
        with bt.producer_span(PLATFORM, kind=kind) as carrier:
            if msg is not None and msg.media:
                with bt.operation_span("custody", platform=PLATFORM):
                    msg, attachments = await self._custody(msg)
            else:
                attachments = []
            now = int(time.time() * 1000)
            sent_ms = (msg.timestamp if msg is not None
                       else parsed.timestamp) or None
            base = (msg.message_id or f"{msg.sender_id}:{msg.timestamp}"
                    if msg is not None
                    else f"{parsed.sender_id}:{parsed.timestamp}")
            sk = canonical_source_key(
                PLATFORM, self.cfg.account_key, conversation_id, kind, base)
            env = Envelope(
                platform=PLATFORM, account_key=self.cfg.account_key,
                kind=kind,
                source_key=sk,
                event_id=event_id(sk, key=self.cfg.correlation_key,
                                  key_version=self.cfg.key_version),
                conversation_id=conversation_id,
                conversation_type=conversation_type,
                sender_id=sender_id,
                sender_name=(msg.sender_name if msg is not None
                             else parsed.sender_name), sent_ms=sent_ms,
                received_ms=now,
                queued_ms=now,
                time_quality="upstream" if sent_ms else "bridge_local",
                message=(message_to_dict(msg) if msg is not None else None),
                observation=(observation_to_dict(replace(
                    observations[0], received_ms=now))
                    if observations else None),
                attachments=tuple(attachments),
                trace=dict(carrier),
                admission_rev=int(proj.get("revision") or 0),
            )
            # Journal first: freezes receipt intent at capture and wakes the sole intake publisher.
            await self._sink.capture(env)
            for i, obs in enumerate(observations[1:], start=1):
                okind = obs.object_kind
                osk = canonical_source_key(
                    PLATFORM, self.cfg.account_key, conversation_id, okind,
                    f"{base}:obs:{i}")
                oenv = Envelope(
                    platform=PLATFORM, account_key=self.cfg.account_key,
                    kind=okind,
                    source_key=osk,
                    event_id=event_id(osk, key=self.cfg.correlation_key,
                                      key_version=self.cfg.key_version),
                    conversation_id=conversation_id,
                    conversation_type=conversation_type,
                    sender_id=obs.actor_id or sender_id,
                    sender_name=None, sent_ms=sent_ms,
                    received_ms=now,
                    queued_ms=now,
                    time_quality="upstream" if sent_ms else "bridge_local",
                    message=None,
                    observation=observation_to_dict(
                        replace(obs, received_ms=now)),
                    attachments=(),
                    trace=dict(carrier),
                    admission_rev=int(proj.get("revision") or 0),
                )
                await self._sink.capture(oenv)
        self._received.set()

    def _capture_intent(self, env: Envelope) -> dict[str, str] | None:
        """The frozen receipt intent for one captured envelope — the CURRENT
        projection's eligibility answer, computed once at capture and riding
        the journal record verbatim."""
        proj = self.load_projection()
        msg = env.message
        if not msg:
            return None  # observation-only envelopes carry no receipt intent
        if not receipt_via(
                proj, conversation_id=env.conversation_id,
                conversation_type=env.conversation_type,
                sender_id=env.sender_id,
                mentions=set(msg.get("mentions") or ()),
                quote_author_id=(msg.get("quote") or {}).get("author_id"),
                body=str(msg.get("body") or ""),
                self_ids={self.cfg.signal_account}):
            return None
        return {"emoji": str(proj["receipt_emoji"])}

    async def _custody(self, msg: Any) -> tuple[Any, list[dict[str, Any]]]:
        """The message with each file it could take into custody named by its key there."""
        # Whoever fetches it asks the bridge by that key. One that failed keeps the word it had, so
        # its fetch is honestly unavailable.
        out: list[dict[str, Any]] = []
        refs = []
        for ref in msg.media:
            try:
                fetched = await self._media_source.fetch(ref=ref)
                if not fetched.available:
                    log.warning("attachment custody unavailable: %s", fetched.reason)
                    refs.append(ref)
                    continue
                raw = fetched.data
                key = hashlib.sha256(raw).hexdigest()[:32]
                (self.cfg.attach_dir / key).write_bytes(raw)
            except Exception as exc:  # noqa: BLE001 — custody boundary; logged by type
                log.error("attachment custody failed: %s",
                          type(exc).__name__)
                refs.append(ref)
                continue
            refs.append(replace(ref, platform_id=key))
            out.append({"key": key, "media_type": ref.media_type,
                        "file_name": ref.filename, "size": len(raw)})
        return replace(msg, media=tuple(refs)), out

    # ---- queued receipt (durable, one per canonical event) -----------------

    def _receipt_action_id(self, canonical_id: str) -> str:
        # The action is bound to the canonical event id — rotation replays
        # resolve to this SAME id, so no second action ever exists.
        return f"receipt:{canonical_id}"

    async def _receipt(self, canonical_id: str, msg: Any, emoji: str,
                       *, env: Envelope) -> str:
        """Reserve, act and settle under the canonical event id, so a replay never acts twice."""
        target = msg.target()
        return await self._actions.run_owned(
            action_id=self._receipt_action_id(canonical_id),
            owner=ActionOwner(kind="event_receipt", id=canonical_id),
            op="react",
            trace=env.trace,
            request={
                "target": {"platform": target.platform,
                           "id": target.conversation_id,
                           "kind": target.conversation_type},
                "emoji": emoji, "to_author": msg.sender_id,
                "to_timestamp": msg.timestamp})

    async def _receipt_step(self, env: Envelope, canonical_id: str) -> None:
        """Post-enqueue receipt work for one published envelope. The intent
        came from the envelope (frozen at capture); eligibility is re-checked
        against CURRENT projection — revocation suppresses the queued
        reaction. A reserve failure parks it in `_pending_receipts` so the
        next pass retries without a restart."""
        if not env.receipt:
            return
        proj = self.load_projection()
        msg = message_from_dict(env.message)
        if not _receipt_eligible(proj, msg, self.cfg.signal_account):
            return  # revoked since capture — suppressed, no effect
        state = await self._receipt(
            canonical_id, msg, env.receipt["emoji"], env=env)
        if state == "unavailable":
            self._pending_receipts[canonical_id] = env

    async def _retry_pending_receipts(self) -> None:
        for canonical_id, env in list(self._pending_receipts.items()):
            proj = self.load_projection()
            msg = message_from_dict(env.message)
            if not _receipt_eligible(proj, msg, self.cfg.signal_account):
                del self._pending_receipts[canonical_id]
                continue  # revoked while pending — dropped, never sent
            state = await self._receipt(
                canonical_id, msg, env.receipt["emoji"], env=env)
            if state != "unavailable":
                del self._pending_receipts[canonical_id]

    # ---- sole publisher: journal head → intake, ordered, never skipped -----

    async def replay_journal(self) -> None:
        """The shared `JournalPublisher` loop — the ONE writer from journal
        to Nora's intake; `_handle` only appends through the sink and wakes it."""
        await self._publisher.run()

    def read_to_the_end(self) -> None:
        """signal-cli is asked to stop: `capture` ends once it has read what that had taken."""
        self._stopping = True

    def stop_replay(self) -> None:
        self._publisher.stop()

    # ---- its part of Nora's API ---------------------------------------------

    def routes(self) -> web.Application:
        return bridge_part(
            PLATFORM, services=self.cfg.services, reads=self.reads,
            records=self.records,
            effect=platform_effect(self._executor), offers=OFFERS,
            files=self._custody_files.files(), health=self.health, metrics=self._metrics)

    async def health(self) -> tuple[HealthPart, ...]:
        """The daemon is stopped while the journal is broken, so both are told then."""
        return health_parts(
            session=None if await self.reads.reached() else "daemon_unreachable",
            capture=JOURNAL_BROKEN if self.journal.broken else None,
            hand_over=self._publisher.report())

    def _receipt_intent_ids(self) -> frozenset[str]:
        """The durable evidence an `event_receipt` owner must name — the
        shared journal read (`receipt_intent_ids`): canonical event alias
        AND rotation-stable source digest of every frozen intent."""
        return receipt_intent_ids(self.journal)


def _admitted(proj: dict[str, Any], conversation_id: str, sender_id: str,
              conversation_type: str) -> bool:
    return admitted(proj, conversation_id=conversation_id,
                    sender_id=sender_id, conversation_type=conversation_type)


def _receipt_eligible(proj: dict[str, Any], msg: Any, own_account: str) -> bool:
    """The shared eligibility rule (`service.receipt_via`), re-checked
    before every effect — revocation suppresses the queued reaction."""
    return bool(receipt_via(
        proj, conversation_id=msg.conversation_id,
        conversation_type=msg.conversation_type, sender_id=msg.sender_id,
        mentions=set(msg.mentions),
        quote_author_id=msg.quote.author_id if msg.quote else None,
        body=msg.body or "", self_ids={own_account}))


def _bootstrap_secrets() -> list[str]:
    """What the log redactor must catch: the collector's credential and the key."""
    collector = os.environ.get(os.environ.get("NORA_TRACING_HEADERS_ENV", ""), "")
    try:
        cfg = BridgeConfig.from_env(os.environ.get("SIGNAL_ACCOUNT", ""))
    except (Exception, SystemExit):  # noqa: BLE001 — logging still comes up on a bad env
        return [collector] if collector else []
    return [s for s in (cfg.correlation_key.hex(), collector) if s]


async def supervise() -> None:
    account = os.environ.get("SIGNAL_ACCOUNT")
    if not account:
        linked = linked_accounts()
        if len(linked) > 1:
            log.warning("%d Signal accounts are linked: SIGNAL_ACCOUNT has to say which is hers",
                        len(linked))
        account = linked[0] if len(linked) == 1 else None
    if not account:
        # No account: it waits, and signal-cli is not started.
        await serve_not_set_up(
            PLATFORM, services=services_from_env(os.environ),
            port=int(os.environ.get("NORA_BRIDGE_PORT", "18090")))
        return
    await run(BridgeConfig.from_env(account))
    sys.exit(1)  # it ended by itself


async def run(cfg: BridgeConfig) -> None:
    """One life of the bridge; Compose begins the next one when it ends. Cancelled, it receives on
    until the acts under way have ended, for they need signal-cli."""
    cfg.attach_dir.mkdir(parents=True, exist_ok=True)
    engine = start_database(cfg.database_url, **database_use_from_env(os.environ))
    bridge = Bridge(
        cfg, metrics=Metrics(), store=SqlBridgeStore(engine),
        effects=memory.EffectRecorder(memory.wire.bridge_act_envelope(engine)),
    )
    replay_task = asyncio.ensure_future(bridge.replay_journal())
    clearing = asyncio.ensure_future(bridge.clearing.run())
    runner = web.AppRunner(bridge.routes(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", cfg.port).start()  # noqa: S104 — private nora network, token-authed
    receiving = asyncio.ensure_future(_receive_while_kept(cfg, bridge))
    try:
        await asyncio.shield(receiving)
    finally:
        await end_serving(runner, bridge.records)
        receiving.cancel()
        await asyncio.wait({receiving})
        bridge.stop_replay()
        replay_task.cancel()
        clearing.cancel()
        await asyncio.wait({replay_task, clearing})
        await engine.dispose()


async def _receive_while_kept(cfg: BridgeConfig, bridge: Bridge) -> None:
    try:
        # Preflight BEFORE the child may receive a byte — every restart, not once.
        bridge.journal.probe()
        await _receive(cfg, bridge)
    except JournalError:
        log.error("capture journal broken — signal-cli does not run")
        # Its health says why until the journal is mended, and then it starts anew.
        await until_writable(bridge.journal)


async def _receive(cfg: BridgeConfig, bridge: Bridge) -> None:
    """Run signal-cli and capture what it receives; it never outlives the capture."""
    child = await asyncio.create_subprocess_exec(
        # The daemon asks for no token, so it listens on loopback only. Without the two log
        # options it writes each message it receives, and numbers, into the container's log.
        SIGNAL_CLI, "--scrub-log", "--account", cfg.signal_account,
        "daemon", "--http", "127.0.0.1:18080", "--receive-mode", "on-start",
        "--no-receive-stdout")
    capturing = asyncio.ensure_future(bridge.capture(child.terminate))
    try:
        await asyncio.shield(capturing)
    except OSError as exc:
        log.error("capture stopped, and signal-cli with it: %s", type(exc).__name__)
    finally:
        bridge.read_to_the_end()
        with contextlib.suppress(ProcessLookupError):
            child.terminate()
        try:
            await asyncio.wait_for(child.wait(), timeout=_CHILD_SECONDS)
        except TimeoutError:
            child.kill()
            await child.wait()
        await asyncio.wait({capturing}, timeout=1)
        capturing.cancel()
        await asyncio.wait({capturing})


def link(device_name: str) -> int:
    """Link her to the Signal app of a phone. Whoever reads the address that signal-cli gives can
    take part in it, so it goes to stdout and never through `logging`."""
    # signal-cli draws the address as a QR code too, but only for a terminal.
    ours, its = pty.openpty() if sys.stdout.isatty() else os.pipe()
    with subprocess.Popen([SIGNAL_CLI, "--scrub-log", "link", "-n", device_name],  # noqa: S603
                          stdout=its, stderr=its) as child:
        os.close(its)
        # A terminal whose other end has closed is an OSError on Linux, not an end of file.
        with open(ours, encoding="utf-8", errors="replace") as said, \
                contextlib.suppress(OSError, KeyboardInterrupt):
            for line in said:
                # `--scrub-log` leaves whole numbers in what signal-cli says to the person.
                print(_NUMBER.sub(lambda m: f"…{m[0][-4:]}", line.rstrip("\r\n")), flush=True)
    linked = linked_accounts() if child.returncode == 0 else []
    if not linked:
        print("Signal linking did not succeed.", file=sys.stderr)
        return 1
    print("Saved: the Signal account that ends in", ", ".join(one[-4:] for one in linked))
    print("Now run: nora up" if len(linked) == 1 else
          "Put the number of the one that is hers in .env as SIGNAL_ACCOUNT, then run: nora up")
    return 0


def _device_name(text: str) -> str:
    if not text.strip() or len(text) > 64 or not text.isprintable() or text.startswith("-"):
        raise argparse.ArgumentTypeError("1 to 64 printable characters, and no dash first")
    return text


def main(argv: Sequence[str] = ()) -> None:
    parser = argparse.ArgumentParser(prog="signal-bridge")
    parser.add_argument("--link", action="store_true", help="link her to a phone, and end")
    parser.add_argument("--device-name", type=_device_name, default="Nora")
    args = parser.parse_args(argv)
    if args.link:
        sys.exit(link(args.device_name))
    setup_logging(service="signal-bridge", level=os.environ.get("NORA_LOG_LEVEL", "INFO"),
                  format="json", secrets=_bootstrap_secrets())
    start_tracing_from_environment(os.environ, service_name="signal-bridge")
    asyncio.run(until_stopped(supervise()))
    end_tracing()


if __name__ == "__main__":
    main(sys.argv[1:])
