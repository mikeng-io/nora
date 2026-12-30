"""Keep Gateway, music and voice services in the bridge so app releases cannot interrupt them. Route
music changes through the same guild locks. Report unreadable caches as unavailable because empty or
offline would assert facts. Forward speech to the same controller generation. The bridge never opens
a voice connection itself; the audio controllers hold it."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Protocol, cast

from aiohttp import web

from nora.domain.models import ConversationTarget
from nora.domain.operation_records import OperationRecords
from nora.domain.ports import (
    Mention,
    OutboundQuote,
)
from nora.infra.voice.hub import VoiceControllerHub
from nora.obs.metrics import Metrics
from nora.platform.bridge import telemetry as bt
from nora.platform.bridge.admission import UnknownAccessDrops, unread_list
from nora.platform.bridge.custody import Custody, attached_file
from nora.platform.bridge.envelope import Envelope
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.operations import platform_effect
from nora.platform.bridge.service import ActionReply, JournalPublisher
from nora.platform.bridge.serving import JOURNAL_BROKEN, Beside, bridge_part, health_parts
from nora.web.v1 import HealthPart
from nora.web.v1.services import Services

from . import music_messages as m
from .adapter import DiscordAdapter
from .bridge_capture import (
    MAX_ATTACHMENT_BYTES,
    capture_attachments,
    emit_observation,
    journal_and_enqueue,
    reaction_ledger_key,
    upstream_identity,
)
from .bridge_observations import (
    MAX_FRAME_FINGERPRINTS as _MAX_FRAME_FINGERPRINTS,
)
from .bridge_observations import (
    emoji_key as _emoji_key,
)
from .bridge_observations import (
    frame_key as _frame_key,
)
from .bridge_observations import (
    iso_ms as _iso_ms,
)
from .bridge_observations import (
    observation_events,
    observation_identity,
    pop_frame,
    record_wire_frame,
    wire_identity,
)
from .bridge_reads import DiscordReads
from .channels import ClientChannelDirectory, Placement, event_channel
from .command_acts import DiscordCommandActs
from .discord_presence import DiscordPresence
from .link_command import parse_discord_link_command
from .listener import DiscordListener, token_refused
from .music_commands import people_in_voice, ready_step, resume_persisted_sessions
from .music_commands import register as register_music_commands
from .music_manager import MusicPlayerManager
from .music_notify import ResolveMusicChannel
from .music_tool_bridge import DiscordMusicToolBridge
from .observation_parser import (
    parse_discord_message_metadata,
    parse_discord_pin_message,
    parse_discord_poll_close,
    parse_discord_poll_definition,
)
from .parser import (
    parse_discord_delete,
    parse_discord_edit,
    parse_discord_message,
    parse_discord_reaction,
)
from .poll_action import create_poll
from .react import DiscordReactor
from .roster import channel_readers, held_member_rows, live_client, reader_rows
from .self_id import render_handle
from .send import DEFAULT_API_BASE, DiscordSender
from .voice_presence import DiscordVoicePresence

log = logging.getLogger("discord-bridge")
PLATFORM = "discord"
OFFERS = frozenset({"send", "react", "edit", "show_typing", "poll"})
#: The same as `OFFERS`, as the ledger's rows call them.
ACTIONS = OFFERS - {"show_typing"} | {"typing"}

#: How long a close waits for what is being captured, such as a file that is still fetched.
_CAPTURING_SECONDS = 2.0

__all__ = [
    "ACTIONS",
    "MAX_ATTACHMENT_BYTES",
    "OFFERS",
    "PLATFORM",
    "_MAX_FRAME_FINGERPRINTS",
    "CaptureSink",
    "DiscordBridge",
    "DiscordRestActionService",
    "_emoji_key",
    "_frame_key",
    "_iso_ms",
]


class CaptureSink(Protocol):
    """Freeze receipt intent and append to the journal before waking publication."""

    def preflight(self) -> None: ...

    async def capture(self, envelope: Envelope, *,
                      transition: dict[str, Any] | None = None) -> bool: ...

    def note_ambiguous(self, record: dict[str, Any]) -> None: ...


class _ClientHolder:
    """The `adapter`-shaped shim the existing read/control implementations
    take — each one only ever calls `adapter.current_client()` or `live_client()`."""

    def __init__(self, getter: Callable[[], Any], live: Callable[[], Any]) -> None:
        self._getter = getter
        self._live = live

    def current_client(self) -> Any:
        return self._getter()

    def live_client(self) -> Any:
        return self._live()


class DiscordBridge:
    """The bridge's whole Discord graph. Constructed with its collaborators,
    started by `start()`, served by `routes()`."""

    def __init__(
        self,
        *,
        services: Services,
        account_key: str,
        client: Any = None,
        client_factory: Callable[[], Any] | None = None,
        bot_token: str = "",
        api_base: str = DEFAULT_API_BASE,
        correlation_key: bytes = b"",
        key_version: int = 1,
        custody_dir: Path | None = None,
        projection: Callable[[], Mapping[str, Any]] = unread_list,
        first_account: Callable[[], Mapping[str, Any]] = dict,
        manager: MusicPlayerManager | None = None,
        hub: VoiceControllerHub | None = None,
        voice_guild_ids: frozenset[str] = frozenset(),
        resolve_music_channel: ResolveMusicChannel | None = None,
        records: OperationRecords | None = None,
        capture: CaptureSink | None = None,
        publisher: JournalPublisher | None = None,
        journal: Journal | None = None,
        metrics: Metrics | None = None,
        command_acts: DiscordCommandActs | None = None,
    ) -> None:
        if client is None and client_factory is None:
            raise ValueError("a client or a client_factory is required")
        self._services = services
        self._metrics = metrics
        self._command_acts = command_acts or DiscordCommandActs()
        self._account_key = account_key
        self._client = client
        self._client_factory = client_factory
        self._bot_token = bot_token
        self._correlation_key = correlation_key
        self._key_version = key_version
        self._custody_dir = custody_dir
        self.custody = Custody(custody_dir, source=f"{PLATFORM}-bridge",
                               max_bytes=MAX_ATTACHMENT_BYTES)
        self._projection, self._first_account = projection, first_account
        self._unknown_access = UnknownAccessDrops(PLATFORM, metrics)
        self._manager = manager
        self._hub = hub
        self._voice_guild_ids = frozenset(voice_guild_ids)
        # None uses the current projection's music channel for this guild.
        self._resolve_music_channel = (
            resolve_music_channel or self._projection_music_channel)
        self._beside = Beside()
        self._records = records
        self._capture_sink = capture
        self._publisher = publisher
        # Without the journal, clockless reactions lack durable identity and must be retained as
        # ambiguous.
        self._journal = journal
        self._publisher_task: asyncio.Task | None = None
        self._closing: asyncio.Task[None] | None = None
        # Gateway wire provenance for clockless dispatches: fingerprint →
        # FIFO of `(session_id, s)` captured by `_record_wire_frame`.
        # Bounded — a provenance buffer that grows without bound is a leak.
        self._frames: dict[tuple[str, ...], Any] = {}
        # Outbound sends/reacts go through the SAME REST implementations the adapter used — mention
        # resolution, allowed_mentions, rate-limit and thread semantics are theirs, not redone here.
        self._sender = DiscordSender(
            bot_token, base_url=api_base,
            reader_rows=lambda room: reader_rows(self.current_client(), self._listener, room))
        self._reactor = DiscordReactor(bot_token, base_url=api_base)

        self.self_id = ""
        self._told: Any = None  # the client that is, or was, on the gateway under that id
        self.connected_at_ms = 0
        self._token_refused = False
        self._listener: DiscordListener | None = None
        # Serialize across channels and custody awaits so callbacks cannot observe the same
        # transition state concurrently.
        self._capture_lock = asyncio.Lock()

        # The read surfaces the app used, driven off this bridge's client getter (_ClientHolder).
        self._holder = _ClientHolder(
            self.current_client, lambda: live_client(self.current_client(), self._listener))
        self._channels = ClientChannelDirectory(self.current_client)
        # The bridge's cache readers and music tools only use this shim's live client getter.
        shim = cast(DiscordAdapter, self._holder)
        self._voice_presence = DiscordVoicePresence(adapter=shim)
        self._presence = DiscordPresence(adapter=shim)
        self.reads = DiscordReads(
            client=self.current_client, account=self._own_account, member_rows=self._member_rows,
            readers=lambda room: channel_readers(self.current_client(), self._listener, room),
            channels=self._channels, presence=self._presence, voice=self._voice_presence)
        #: The player's own surface, None without one.
        self.tool: DiscordMusicToolBridge | None = (
            DiscordMusicToolBridge(
                adapter=shim, manager=manager, hub=hub,
                voice_guild_ids=self._voice_guild_ids,
                resolve_music_channel=self._resolve_music_channel,
                command_acts=self._command_acts,
            )
            if manager is not None
            else None
        )

    def attach(
        self, *, records: OperationRecords | None = None,
        capture: CaptureSink | None = None,
        publisher: JournalPublisher | None = None,
        journal: Journal | None = None,
        beside: Beside | None = None,
    ) -> None:
        """Post-construction collaborator wiring — the action service's
        executor needs the BUILT bridge (its `current_client` getter,
        custody dir), so `entry.py` constructs first and attaches second."""
        if records is not None:
            self._records = records
        if capture is not None:
            self._capture_sink = capture
        if publisher is not None:
            self._publisher = publisher
        if journal is not None:
            self._journal = journal
        if beside is not None:
            self._beside = beside

    # ---- admission: room + requester, read off the CURRENT projection --------

    def admitted_rooms(self) -> frozenset[str]:
        """The rooms the current projection names, none while it is off."""
        proj = self._projection()
        return frozenset(proj.get("rooms") or ()) if proj.get("enabled") else frozenset()

    def _admit_room(self, conversation_id: str) -> bool:
        """Require an enabled current projection explicitly naming the room."""
        return bool(conversation_id) and conversation_id in self.admitted_rooms()

    def admit_requester(
        self, conversation_id: str, sender_ids: Iterable[str],
    ) -> bool:
        """Require a room grant or wildcard. Neither DM grants nor voice membership authorize it."""
        m = self._projection().get("room_receipt_senders")
        senders = m.get(conversation_id) if isinstance(m, Mapping) else None
        if not isinstance(senders, (list, tuple, set, frozenset)):
            return False
        granted = {str(s) for s in senders}
        if "*" in granted:
            return True
        return bool({str(s) for s in sender_ids} & granted)

    def _counted(self, place: Placement) -> Placement:
        """Count a refused thread by its reason alone, never its id, name or content."""
        if place.refused is not None and self._metrics is not None:
            self._metrics.inc("nora_discord_thread_refusals_total", reason=place.refused)
        return place

    async def _place(self, guild_id: Any, channel_id: Any, channel: Any = None) -> Placement:
        room = self._admit_room(f"{guild_id}/{channel_id}")
        return self._counted(await self._channels.place(
            channel_id=str(channel_id), channel=channel, room=room))

    async def _message_place(self, raw: Any) -> Placement:
        channel_id = getattr(getattr(raw, "channel", None), "id", None)
        guild_id = getattr(getattr(raw, "guild", None), "id", None)
        room = self._admit_room(f"{guild_id}/{channel_id}")
        return self._counted(await self._channels.place_message(raw, room=room))

    async def _slash_admission(self, interaction: Any) -> bool:
        """Slash commands require both capture scope and the room's sender grant."""
        guild_id = getattr(interaction, "guild_id", None)
        if guild_id is None:
            with contextlib.suppress(Exception):
                await self._command_acts.denied(interaction, m.music_not_in_server_line())
            return False
        channel_id = getattr(interaction, "channel_id", None)
        place = await self._place(guild_id, channel_id, getattr(interaction, "channel", None))
        if place.refused is not None:
            return False   # a private thread gets no answer, and no denial is recorded
        conv_id = f"{guild_id}/{place.parent or channel_id}"
        user_id = str(getattr(getattr(interaction, "user", None), "id", "") or "")
        admitted = self._admit_room(conv_id)
        if admitted and self.admit_requester(conv_id, (user_id,)):
            return True
        log.info("slash admission denied in guild %s", guild_id)
        with contextlib.suppress(Exception):
            await self._command_acts.denied(
                interaction, m.room_not_admitted_line(), room=conv_id, admitted=admitted,
            )
        return False

    def _projection_music_channel(self, guild_id: str) -> str | None:
        """Read current routing. None falls back to the channel where the session started."""
        m = self._projection().get("music_channels")
        if not isinstance(m, Mapping):
            return None
        v = m.get(guild_id)
        return str(v) if isinstance(v, str) and v else None

    # ---- client lifecycle ---------------------------------------------------

    def current_client(self) -> Any:
        """`None` whenever there is no live connection attempt right now —
        the same `unavailable` answer `DiscordAdapter.current_client` gave."""
        client = self._client
        if client is None or client.is_closed():
            return None
        return client

    async def start(self, token: str | None = None) -> None:
        """Build or use a supplied client and reject a closed one before Gateway startup."""
        # Disk-full preflight BEFORE the Gateway receives a byte — an
        # unwritable journal refuses the receive window outright.
        if self._capture_sink is not None:
            self._capture_sink.preflight()
        # Run journal publication independently so Gateway disconnects cannot stop draining.
        if self._publisher is not None and (
                self._publisher_task is None or self._publisher_task.done()):
            self._publisher_task = asyncio.ensure_future(self._publisher.run())
            self._publisher_task.add_done_callback(self._publisher_died)
        client = self._client
        if client is None or client.is_closed():  # discord.py's clients are single-use
            if self._client_factory is None:
                raise RuntimeError("no client to start, and no client_factory")
            client = self._client = self._client_factory()
        # Capture dispatch sequence before parsed callbacks discard it.
        async def on_socket_raw_receive(payload: Any) -> None:
            await self._record_wire_frame(payload)

        client.event(on_socket_raw_receive)
        self._listener = DiscordListener(
            client, token or self._bot_token, on_ready_extra=self.on_gateway_ready)
        try:
            await self._listener.listen(
                self._capture_message, self._capture_edit, self._capture_touch,
                self._capture_observation)
        except Exception as exc:
            self._token_refused = token_refused(exc)
            raise

    async def on_gateway_ready(self) -> None:
        """Attach gateway-dependent services on ready so reconnects restore the graph."""
        client = self._client
        user = getattr(client, "user", None) if client is not None else None
        if user is not None:
            self.self_id, self._told = str(user.id), client
        self.connected_at_ms, self._token_refused = int(time.time() * 1000), False
        self._frames.clear()
        log.info("discord gateway connected as %s", self.self_id)
        if self._manager is not None and client is not None:
            with ready_step("commands"):
                await register_music_commands(
                    client, self._manager,
                    hub=self._hub, voice_guild_ids=self._voice_guild_ids,
                    resolve_music_channel=self._resolve_music_channel,
                    client_getter=self.current_client,
                    admission=self._slash_admission,
                    command_acts=self._command_acts,
                )
            with ready_step("saved music"):
                await resume_persisted_sessions(
                    client, self._manager, hub=self._hub,
                    resolve_music_channel=self._resolve_music_channel,
                    client_getter=self.current_client,
                    command_acts=self._command_acts,
                )
            self._manager.start_liveness_watch(people_in_voice(self.current_client))
        if self._hub is not None:
            await self._hub.adopt_boot_voice_sessions(self._voice_guild_ids)

    @staticmethod
    def _publisher_died(task: asyncio.Task) -> None:
        """Surface unexpected publisher death because queued events will otherwise stop draining."""
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error("journal publisher died: %s", type(exc).__name__)

    async def close(self) -> None:
        """Whoever is stopped meanwhile leaves the closing at work; the next call waits for it."""
        if self._closing is None or self._closing.done():
            self._closing = asyncio.ensure_future(self._close())
        await asyncio.shield(self._closing)

    async def _close(self) -> None:
        # What the Gateway has given is captured in turn; the last of it needs the client still.
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_CAPTURING_SECONDS), self._capture_lock:
                pass
        if self._client is not None:
            with contextlib.suppress(Exception):
                await self._client.close()
        self._client = None
        if self._publisher is not None:
            self._publisher.stop()
        if self._publisher_task is not None:
            self._publisher_task.cancel()
            await asyncio.wait({self._publisher_task})

    # ---- inbound capture (durable queue — core worker's wire, unchanged) ----

    async def _capture_message(self, raw: Any) -> None:
        command = parse_discord_link_command(raw, own_id=self.self_id)
        if command is not None:
            async with self._capture_lock:
                await self._journal_and_enqueue(command, raw)
            return
        if (await self._message_place(raw)).refused is not None:
            return
        msg = parse_discord_message(raw, own_id=self.self_id)
        # Message-carried observations ride the utterance's own envelope — ONE durable source
        # obligation, one wake: a poll created as a message, a forward's origin metadata.
        carried: list[Any] = []
        if msg is not None:
            poll_obs = parse_discord_poll_definition(
                raw, own_id=self.self_id, account_key=self._account_key)
            if poll_obs is not None:
                carried.append(poll_obs)
            meta_obs = parse_discord_message_metadata(
                raw, account_key=self._account_key)
            if meta_obs is not None:
                carried.append(meta_obs)
        # A type-6 CHANNEL_PINNED_MESSAGE parses to no utterance — the pin
        # observation IS the event, on the notice message's own snowflake.
        pin_obs = parse_discord_pin_message(
            raw, own_id=self.self_id, account_key=self._account_key)
        if msg is None and pin_obs is None:
            return
        async with self._capture_lock:
            if msg is not None:
                await self._journal_and_enqueue(msg, raw, carried)
            if pin_obs is not None:
                with bt.producer_span(
                        PLATFORM, kind=pin_obs.object_kind) as carrier:
                    await self._emit_observation(
                        pin_obs, upstream=str(raw.id),
                        trace=dict(carrier))

    async def _capture_edit(self, raw_message: Any) -> None:
        # EVERY MESSAGE_UPDATE dispatch must consume its own wire frame —
        # a fingerprint FIFO stays aligned only when a non-edit update pops
        # its frame too, even when nothing is captured from it.
        fp = _frame_key("MESSAGE_UPDATE",
                        {"id": str(getattr(raw_message, "id", "") or "")})
        frame = self._pop_frame(fp)
        if (await self._message_place(raw_message)).refused is not None:
            return
        msg = parse_discord_edit(raw_message, own_id=self.self_id)
        closes = parse_discord_poll_close(
            raw_message, account_key=self._account_key)
        if msg is None and not closes:
            return
        async with self._capture_lock:
            if msg is not None:
                await self._journal_and_enqueue(msg, raw_message)
            if closes:
                with bt.producer_span(PLATFORM, kind="poll") as carrier:
                    for i, obs in enumerate(closes):
                        o = obs
                        if frame is not None:
                            session, s = frame
                            upstream = (
                                f"g:{session}:{s}"
                                + (f":obs:{i}" if i else ""))
                            o = dataclasses.replace(
                                o, source_position=s,
                                revision_scope=f"discord.gateway_s.{session}",
                                source_revision=upstream)
                        else:
                            upstream = (
                                "u:poll_close:"
                                f"{getattr(raw_message, 'id', '')}:{i}")
                        await self._emit_observation(
                            o, upstream=upstream, trace=dict(carrier))

    async def _capture_touch(self, kind: str, payload: Any) -> None:
        place = await self._place(
            getattr(payload, "guild_id", None), getattr(payload, "channel_id", None))
        if place.refused is not None:
            return
        parent = place.parent
        if kind == "delete":
            msg = parse_discord_delete(payload, room_channel_id=parent)
        elif kind in ("reaction_add", "reaction_remove"):
            msg = parse_discord_reaction(
                payload, own_id=self.self_id,
                removed=kind == "reaction_remove", room_channel_id=parent)
        else:
            return
        if msg is None:
            return
        async with self._capture_lock:
            await self._journal_and_enqueue(msg, payload)

    # ---- Gateway wire provenance & capture delegation ------------------------

    async def _record_wire_frame(self, payload: Any) -> None:
        """Capture raw sequence numbers before the SDK strips them from parsed events."""
        record_wire_frame(self._frames, client=self._client, payload=payload)

    def _pop_frame(self, fp: tuple[str, ...] | None) -> tuple[str, int] | None:
        """Take the oldest matching frame or None if the socket missed it."""
        return pop_frame(self._frames, fp)

    def _wire_identity(self, kind: str, payload: Any) -> str | None:
        """Return the dispatch session and sequence, or None when no frame was captured."""
        return wire_identity(self._frames, kind, payload)

    def _reaction_ledger_key(self, msg: Any, raw: Any) -> str | None:
        """Return None for incomplete keys to avoid merging unrelated reactions."""
        return reaction_ledger_key(msg, raw)

    def _upstream_identity(
        self, kind: str, msg: Any, raw: Any,
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Use proven revisions or durable state. Retain ambiguous events without guessing IDs."""
        return upstream_identity(
            kind, msg, raw, frames=self._frames, journal=self._journal, platform=PLATFORM)

    async def _journal_and_enqueue(
        self, msg: Any, raw: Any, carried: Iterable[Any] = (),
    ) -> None:
        """Check room admission before custody so denied events leave no bytes."""
        await journal_and_enqueue(
            msg, raw, carried=carried, platform=PLATFORM, account_key=self._account_key,
            correlation_key=self._correlation_key, key_version=self._key_version,
            projection=self._projection, first_account=self._first_account,
            unknown_access=self._unknown_access, capture_sink=self._capture_sink,
            custody_dir=self._custody_dir, frames=self._frames, journal=self._journal,
            logger=log)

    async def _emit_observation(
        self, obs: Any, *, upstream: str,
        transition: dict[str, Any] | None = None,
        trace: Mapping[str, Any] | None = None,
        proj: Mapping[str, Any] | None = None,
    ) -> bool:
        """Use message admission and journaling for observations, preserving guild scope."""
        return await emit_observation(
            obs, upstream=upstream, platform=PLATFORM, account_key=self._account_key,
            correlation_key=self._correlation_key, key_version=self._key_version,
            projection=self._projection, unknown_access=self._unknown_access,
            capture_sink=self._capture_sink, logger=log,
            transition=transition, trace=trace, proj=proj)

    def _observation_events(
        self, kind: str, payload: Any, parent: str | None = None,
    ) -> tuple[tuple[Any, dict[str, Any]], ...]:
        """Pair observations with frame fingerprints and durable transition keys."""
        return observation_events(
            kind, payload, own_id=self.self_id, account_key=self._account_key,
            frames=self._frames, parent=parent)

    def _observation_identity(
        self, obs: Any, spec: dict[str, Any],
    ) -> tuple[str | None, dict[str, Any] | None, Any]:
        """A missing key retains ambiguous evidence rather than guessing a duplicate."""
        return observation_identity(
            obs, spec, frames=self._frames, journal=self._journal, platform=PLATFORM)

    async def _capture_observation(self, kind: str, payload: Any) -> None:
        """Observation envelopes carry message=None and use frame or ledger identity."""
        scoped = event_channel(kind, payload)
        place = await self._place(*scoped) if scoped is not None else Placement()
        if place.refused is not None:
            return
        try:
            events = self._observation_events(kind, payload, place.parent)
        except Exception as exc:  # noqa: BLE001 — parse boundary; logged by type
            log.error("%s observation parse raised: %s",
                      kind, type(exc).__name__)
            return
        if not events:
            return
        proj = self._projection()
        self._unknown_access.judge(proj)
        if not proj.get("enabled") or self._capture_sink is None:
            return
        async with self._capture_lock:
            with bt.producer_span(
                    PLATFORM, kind=events[0][0].object_kind) as carrier:
                for obs, spec in events:
                    upstream, transition, obs = self._observation_identity(
                        obs, spec)
                    if upstream is None:
                        note = getattr(
                            self._capture_sink, "note_ambiguous", None)
                        if note is not None:
                            note(transition or {})
                        else:
                            log.warning(
                                "capture sink cannot retain an ambiguous"
                                " event (kind=%s)", obs.object_kind)
                        continue
                    await self._emit_observation(
                        obs, upstream=upstream, transition=transition,
                        trace=dict(carrier), proj=proj)

    async def _capture_attachments(self, msg: Any, raw: Any) -> None:
        """Keep bounded, host-checked attachments by ID. Custody failure must not drop the event."""
        await capture_attachments(self._custody_dir, raw, logger=log)

    # ---- HTTP surface --------------------------------------------------------

    def routes(self) -> web.Application:
        """Its part of Nora's API: Discord itself, and what was given it to serve `beside`."""
        if self._records is None:
            raise RuntimeError("no record of operations: an act could be done twice")
        return bridge_part(
            PLATFORM, services=self._services, reads=self.reads, records=self._records,
            effect=platform_effect(DiscordRestActionService(self).run), offers=OFFERS,
            files=self.custody.files(), health=self.health, metrics=self._metrics,
            beside=self._beside)

    def _channel(self, channel_id: Any) -> Any:
        client = self.current_client()
        if client is None:
            return None
        try:
            return client.get_channel(int(channel_id))
        except (TypeError, ValueError):
            return None

    # ---- identity / health ----------------------------------------------------

    def _own_account(self) -> tuple[str, str | None] | None:
        """Nora's id and handle, None until the client that lives now, no earlier one, is told."""
        if self._told is None or self._told is not self.current_client():
            return None
        user = self._told.user
        return self.self_id, render_handle(user.name, getattr(user, "discriminator", None))

    async def health(self) -> tuple[HealthPart, ...]:
        client = self.current_client()
        ready = client is not None and client.is_ready()
        return health_parts(
            session=None if ready else "gateway_down",
            sign_in="token_refused" if self._token_refused else None,
            capture=JOURNAL_BROKEN if self._journal is not None and self._journal.broken else None,
            hand_over=self._publisher.report() if self._publisher is not None else None)

    def _member_rows(self, guild_id: str) -> list[dict] | None:
        return held_member_rows(self.current_client(), self._listener, guild_id)


class DiscordRestActionService:
    """Execute reserved outbound actions with the platform's REST sender and reactor."""

    def __init__(self, bridge: DiscordBridge) -> None:
        self._bridge = bridge

    async def run(self, action: Mapping[str, Any]) -> ActionReply:
        bridge = self._bridge
        r = action.get("request") or {}
        aid = str(action.get("action_id") or "")
        op = str(action.get("op") or "")
        target = self._target(r.get("target"))
        guild_id = target.conversation_id.partition("/")[0]
        if target.thread and (await bridge._place(guild_id, target.thread)).refused:
            return ActionReply("rejected", kind="thread_refused", message="thread not admitted")
        try:
            if op == "send":
                asked = r.get("attachments") or ()
                files = self._bridge.custody.files_of(asked)
                if isinstance(files, str):  # never the words without the picture they promise
                    return ActionReply("rejected", kind=files, message="nothing was sent")
                result = await bridge._sender.send(
                    target, str(r.get("text") or ""),
                    mentions=tuple(
                        Mention(
                            start=int(m.get("start") or 0),
                            length=int(m.get("length") or 0),
                            recipient=str(m.get("recipient") or ""),
                            handle=m.get("handle"))
                        for m in r.get("mentions") or ()),
                    attachments=tuple(map(attached_file, asked, files)),
                    quote=self._quote(r.get("quote")),
                    request_id=aid,
                )
                if result.ok:
                    return ActionReply(
                        "confirmed", platform_ms=result.timestamp,
                        platform_ref=result.platform_message_id,
                        platform_refs=(result.platform_message_ids
                                       or ((result.platform_message_id,)
                                           if result.platform_message_id
                                           else ())))
                if result.uncertain:
                    return ActionReply("uncertain", kind="transport", message="send")
                return ActionReply(
                    "rejected",
                    kind="rate_limited" if result.retryable else "send_failed",
                    message="send refused")
            if op == "poll":
                return await create_poll(bridge, target, r, aid)
            if op == "react":
                reacted = await bridge._reactor.react(
                    target=target, emoji=str(r.get("emoji") or ""),
                    to_message_id=str(r.get("to_message_id") or ""),
                    remove=bool(r.get("remove")))
                if reacted.ok:
                    return ActionReply("confirmed")
                if not reacted.supported:
                    return ActionReply("rejected", kind="unsupported", message="no message id")
                # Every non-204 is ok=False and the emoji may still have landed.
                return ActionReply("uncertain", kind="reaction_failed")
            if op == "edit":
                channel = self._target_channel(target)
                if channel is None:
                    return ActionReply(
                        "rejected", kind="no_channel",
                        message="unknown target")
                message = await channel.fetch_message(int(r["message_id"]))
                await message.edit(content=r["text"])
                return ActionReply(
                    "confirmed", platform_ref=str(message.id))
            if op == "typing":
                channel = self._target_channel(target)
                if channel is None:
                    return ActionReply(
                        "rejected", kind="no_channel",
                        message="unknown target")
                await channel.typing()
                return ActionReply("confirmed")
            return ActionReply("rejected", kind="unsupported", message=op)
        except Exception as exc:  # noqa: BLE001 — unknown after upstream call
            return ActionReply(
                "uncertain", kind="transport", message=type(exc).__name__)

    @staticmethod
    def _target(t: Any) -> ConversationTarget:
        t = t or {}
        return ConversationTarget(
            platform=PLATFORM,
            conversation_id=str(t.get("id") or ""),
            conversation_type="dm" if t.get("kind") == "dm" else "group",
            thread=str(t.get("thread") or ""))

    def _target_channel(self, target: ConversationTarget) -> Any:
        """Follow send routing for edits and typing, with thread taking precedence."""
        _guild, _, channel_id = target.conversation_id.partition("/")
        return self._bridge._channel(target.thread or channel_id)

    def _quote(self, q: Any) -> OutboundQuote | None:
        if not isinstance(q, Mapping) or not q.get("platform_message_id"):
            return None
        return OutboundQuote(
            ts=int(q.get("ts") or 0), author_id=str(q.get("author_id") or ""),
            platform_message_id=str(q["platform_message_id"]))
