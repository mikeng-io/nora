"""Publish bridge grants using the app's validated policy and live directory. Use wildcard receipt
grants only for explicit wildcard rooms. Settings that cannot be loaded, or a server never read,
leave the last good list in place for a bounded time; then it is withheld, and says so. A denied
room is absent, so the bridge drops its content before journaling. A failed self lookup empties
fetched aliases; self-reply receipts fail closed."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import stat
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Set
from pathlib import Path
from typing import Any, Literal

from nora.config_reload import ReloadFiles
from nora.domain.admitted_senders import EVERY_SENDER, AdmittedSenders
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.platform.bridge.admission import ACCESS_UNKNOWN, UnknownReason
from nora.platform.bridge.calls import (
    BridgeCalls,
    BridgeEndpoint,
    BridgeUnavailableError,
    server_listing,
)
from nora.platform.bridge.grants import ManagedGrants, ReadSenders

__all__ = [
    "DEFAULT_PROJECTION_DIR",
    "ENV_ACCOUNT_KEY",
    "ENV_BASE_URL",
    "ENV_HEALTH_PORT",
    "ENV_PLATFORM",
    "ENV_PROJECTION_DIR",
    "KEEP_LAST_GOOD_SECONDS",
    "PLATFORMS",
    "BridgeChannelDirectory",
    "BridgePlacementError",
    "ProjectionPublisher",
    "projected_room_unit",
    "run_fleet",
]

log = logging.getLogger("nora.bridge.projection")

#: The platforms contract v1 serves: the projection file is `{platform}.json`,
#: one stream `nq:in:{platform}:{account_key}` behind it.
PLATFORMS: tuple[str, ...] = ("signal", "discord", "whatsapp", "instagram", "telegram")

DEFAULT_PROJECTION_DIR = "/bridge-projection"
#: Bounded well under POLL_SECONDS so a hung bridge cannot stall a reload tick.
_BRIDGE_FETCH_TIMEOUT = 2.0
# Expire old snapshots so stale directory data cannot appear current.
_DIRECTORY_TTL_SECONDS = 30.0
#: How long the last good list stands, from when it was last confirmed, once its settings no longer
#: load: time for a person to repair them, and an end to grants that nobody can check.
KEEP_LAST_GOOD_SECONDS = 24 * 3600.0
_CONFIRM_SECONDS = 60.0

ENV_PLATFORM = "NORA_BRIDGE_PLATFORM"
ENV_ACCOUNT_KEY = "NORA_BRIDGE_ACCOUNT_KEY"
ENV_PROJECTION_DIR = "NORA_BRIDGE_PROJECTION_DIR"
ENV_BASE_URL = "NORA_BRIDGE_BASE_URL"
ENV_HEALTH_PORT = "NORA_BRIDGE_PROJECTION_PORT"

#: The exact field set the frozen contract permits — no extras, so no
#: credential, roster entry or message metadata can leak through this file.
_CONTRACT_KEYS = frozenset({
    "revision", "generated_ms", "enabled", "account_key", "rooms",
    "dm_allowed_senders", "self_aliases", "deterministic_triggers",
    "receipt_emoji", "room_receipt_senders", "music_channels",
})

#: Contract bound: revision must survive JSON round-trips in JS exactly.
_MAX_JS_SAFE_INT = (1 << 53) - 1


def _canonical(obj: Any) -> bytes:
    """Sort keys and compact JSON so unchanged snapshots remain byte-identical."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def _account_key_ok(key: str) -> bool:
    """Reject whitespace and stream delimiters to preserve exact ASCII account keys."""
    return bool(key) and key.isascii() and not any(
        ord(c) < 33 or ord(c) > 126 or c in ":/" for c in key
    )


def _revision(semantic: dict[str, Any]) -> int:
    """Hash semantic fields into 53 bits so JavaScript consumers retain exact revisions."""
    return int.from_bytes(hashlib.sha256(_canonical(semantic)).digest()[:8], "big") & (
        _MAX_JS_SAFE_INT
    )


class BridgePlacementError(RuntimeError):
    """The published admission and graph placement could not be matched."""


def _unit_artifact(target: Path) -> Path:
    return target.with_suffix(".room-units.json")


def _placement_revision(semantic: dict[str, Any], units: dict[str, str]) -> int:
    # Both files are atomic individually. Mixed generations cannot place an act.
    return _revision({**semantic, "room_units": units})


def projected_room_unit(target: Path, projection: dict[str, Any], room: str) -> str | None:
    try:
        units = json.loads(_unit_artifact(target).read_bytes())
    except (OSError, ValueError):
        raise BridgePlacementError("bridge room units unavailable") from None
    if (not isinstance(projection, dict) or set(projection) != _CONTRACT_KEYS
            or projection["enabled"] is not True
            or not isinstance(projection["rooms"], list) or not isinstance(units, dict)
            or any(r not in projection["rooms"] or not isinstance(u, str) or not u
                   for r, u in units.items())):
        raise BridgePlacementError("bridge room units invalid")
    semantic = {k: v for k, v in projection.items() if k not in {"revision", "generated_ms"}}
    if projection["revision"] != _placement_revision(semantic, units):
        raise BridgePlacementError("bridge room units revision mismatch")
    if room in projection["rooms"] and room not in units:
        raise BridgePlacementError("admitted bridge room has no unit")
    return units.get(room)


def _file_senders(policy: Any, persons: Persons, platform: str) -> AdmittedSenders:
    """Whom the files admit, by the predicate that room admission also uses."""
    rooms: dict[str, tuple[str, ...]] = {}
    for convo in policy.rooms():
        if convo.platform != platform:
            continue
        if convo.persons is None:
            rooms[convo.primary_id] = (EVERY_SENDER,)
        else:
            rooms[convo.primary_id] = tuple(sorted({
                sid for pid in convo.persons
                if policy.is_allowed(
                    platform=platform, conversation_id=convo.primary_id,
                    person_id=pid,
                )
                for sid in persons.platform_ids(platform, pid)
            }))
    return AdmittedSenders(rooms=rooms, direct=tuple(sorted({
        i for pid in persons.by_person
        if policy.may_direct(pid, suspended=persons.is_suspended(pid))
        for i in persons.platform_ids(platform, pid)
    })))


def _semantic(
    *, cfg: Any, policy: Any, senders: AdmittedSenders, platform: str,
    account_key: str, self_aliases: frozenset[str], ack_emoji: str,
) -> dict[str, Any]:
    """Exclude revision and write time from authorization content."""
    platform_cfg = getattr(cfg.platforms, platform)
    rooms = sorted(
        {cid for convo in policy.rooms() if convo.platform == platform for cid in convo.ids}
    )
    room_receipt_senders = {
        cid: list(senders.rooms.get(convo.primary_id, ()))
        for convo in policy.rooms() if convo.platform == platform for cid in convo.ids
    }
    aliases = set(self_aliases)
    if account := getattr(platform_cfg, "account", None):
        aliases.add(account)
    # Music channels are outbound destinations only and confer no additional inbound grant.
    music_channels: dict[str, str] = {}
    if platform == "discord":
        for convo in policy.conversations:
            if convo.platform != "discord" or not convo.music_channel:
                continue
            guild_id, _, _ = convo.primary_id.partition("/")
            if guild_id and (
                dest := policy.music_channel_for("discord", guild_id)
            ):
                music_channels[guild_id] = dest
    return {
        "enabled": bool(platform_cfg.enabled),
        "account_key": account_key,
        "rooms": rooms,
        "dm_allowed_senders": list(senders.direct),
        "self_aliases": sorted(aliases),
        "deterministic_triggers": (
            [cfg.engagement.trigger.text] if cfg.engagement.trigger.enabled else []
        ),
        "receipt_emoji": ack_emoji if cfg.engagement.reactions.enabled else None,
        "room_receipt_senders": room_receipt_senders,
        "music_channels": music_channels,
    }


def _withheld(account_key: str, reason: UnknownReason) -> dict[str, Any]:
    """Grants nothing and says why, so a bridge does not take it for a policy that denies."""
    return {
        ACCESS_UNKNOWN: reason,
        "enabled": False,
        "account_key": account_key,
        "rooms": [],
        "dm_allowed_senders": [],
        "self_aliases": [],
        "deterministic_triggers": [],
        "receipt_emoji": None,
        "room_receipt_senders": {},
        "music_channels": {},
    }


def _beside(said: Mapping[str, Any], servers: Set[str]) -> dict[str, Any]:
    """What a list says of everything but these servers and who Nora is."""
    def elsewhere(room: str) -> bool:
        return room.partition("/")[0] not in servers

    return {
        **{k: said[k] for k in _CONTRACT_KEYS - {"revision", "generated_ms", "self_aliases"}},
        "rooms": [room for room in said["rooms"] if elsewhere(room)],
        **{k: {room: v for room, v in said[k].items() if elsewhere(room)}
           for k in ("room_receipt_senders", "music_channels")},
    }


def _write_atomic(path: Path, data: bytes) -> None:
    """Fsync before rename and sync the directory so polling bridges never see torn data."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dirfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class _LastGood:
    """When the list was last confirmed against readable files. It is kept beside the list, so a
    publisher that starts with settings it cannot load still knows."""

    def __init__(self, target: Path) -> None:
        self._target, self._path = target, target.with_suffix(".last-good.json")

    def _confirmed(self) -> tuple[Any, float]:
        try:
            proof = json.loads(self._path.read_bytes())
            return proof["revision"], time.time() - proof["confirmed_ms"] / 1000
        except (OSError, ValueError, KeyError, TypeError):
            return None, float("inf")

    def confirm(self, revision: int) -> None:
        known, age = self._confirmed()
        if known != revision or abs(age) >= _CONFIRM_SECONDS:
            _write_atomic(self._path, _canonical(
                {"revision": revision, "confirmed_ms": int(time.time() * 1000)}) + b"\n")

    def forget(self) -> None:
        self._path.unlink(missing_ok=True)

    def standing(self, account_key: str) -> dict[str, Any] | None:
        """The list as it stands on disk, None when it is not confirmed or no longer."""
        try:
            held = json.loads(self._target.read_bytes())
        except (OSError, ValueError):
            return None
        revision, age = self._confirmed()
        good = (isinstance(held, dict) and set(held) == _CONTRACT_KEYS
                and held["account_key"] == account_key and held["revision"] == revision
                and abs(age) < KEEP_LAST_GOOD_SECONDS)
        return held if good else None


class BridgeChannelDirectory:
    """A local monotonic stamp proves read time only, so refresh within the TTL. Drop failed guild
    reads and return None for stale snapshots to deny access without inventing a roster."""

    def __init__(
        self, *, calls: BridgeCalls | None = None,
        ttl_seconds: float = _DIRECTORY_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.calls = calls
        self._ttl, self._clock = ttl_seconds, clock
        self._fetched_at = self._asked_at = 0.0
        self._channels: dict[str, dict[str, str]] = {}
        self._threads: dict[str, str] = {}
        self._needed: set[str] = set()
        self._failed: set[str] = set()
        self._told: set[str] = set()

    def _live(self) -> bool:
        return self._fetched_at > 0 and self._clock() - self._fetched_at < self._ttl

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        if not self._live():
            return None                      # stale == unavailable, deny
        return self._channels.get(guild_id)  # absent == unread/denied guild

    def guild_categories(self, *, guild_id: str) -> Mapping[str, str] | None:
        """Not known here: a category only words a room's label, and no label is published."""
        return None

    def listing_age(self, *, guild_id: str) -> float:
        return self._clock() - self._asked_at

    def parent_channel(self, *, channel_id: str) -> str | None:
        if not self._live():
            return None
        return self._threads.get(channel_id)

    @property
    def needed(self) -> set[str]:
        return set(self._needed)

    @property
    def unread(self) -> set[str]:
        """The needed servers the bridge has told nothing of since this process began. What it told
        once, the policy keeps through an outage."""
        return self._needed - self._told

    @property
    def stale(self) -> bool:
        """Health truth: a needed guild whose last read failed, a snapshot
        past TTL, or a guild never enumerated at all."""
        if not self._needed:
            return False
        return (
            bool(self._failed & self._needed)
            or not self._live()
            or bool(self._needed - set(self._channels))
        )

    async def refresh(self, guild_ids: Iterable[str]) -> None:
        """One read per needed guild → one swapped snapshot. Runs on the
        publisher tick cadence (~3s), far inside the TTL."""
        self._needed = {str(g) for g in guild_ids}
        if not self._needed or self.calls is None:
            self._failed = set(self._needed) if self.calls is None else set()
            return
        asked = self._clock()
        channels: dict[str, dict[str, str]] = {}
        threads: dict[str, str] = {}
        failed: set[str] = set()
        for guild_id in self._needed:
            try:
                async with asyncio.timeout(_BRIDGE_FETCH_TIMEOUT):
                    told = await self.calls.all_of("rooms", within=guild_id)
            except TimeoutError:
                told = None
            if told is not None:
                self._told.add(guild_id)
            if told is None or not told.found:
                failed.add(guild_id)
                log.warning("channel directory read failed for a guild")
                continue
            listing = server_listing(told.items)
            channels[guild_id] = listing.channels
            threads.update(listing.threads)
        self._channels, self._threads, self._failed = channels, threads, failed
        self._asked_at, self._fetched_at = asked, self._clock()


class ProjectionPublisher:
    """Validate current sources and refresh directory and aliases before atomic publication. Publish
    only changed semantic content. `config_loader` is injected because only the composition root
    may read config."""

    def __init__(
        self, *, platform: str, config_path: Path, out_dir: Path,
        account_key: str, config_loader: Callable[[Path], Any], ack_emoji: str,
        metrics: Metrics | None = None,
        bridge_url: str = "", credential: str = "", read_senders: ReadSenders | None = None,
    ) -> None:
        if platform not in PLATFORMS:
            raise ValueError(f"unknown bridge platform {platform!r}")
        if not _account_key_ok(account_key):
            raise ValueError(
                f"{ENV_ACCOUNT_KEY} is required: non-empty, printable ASCII, "
                "no whitespace or stream-name separators"
            )
        self.platform = platform
        self.config_path = Path(config_path)
        self.out_dir = Path(out_dir)
        self.account_key = account_key
        self._config_loader = config_loader
        self._ack_emoji = ack_emoji
        self.metrics = metrics if metrics is not None else Metrics()
        self._bridge_url, self._credential = bridge_url, credential
        self._grants = ManagedGrants(platform, read_senders)
        self._cfg: Any = None
        self._reloads: Any = None  # ReloadFiles, once `_ensure_sources` could load them
        self._directory = BridgeChannelDirectory()
        self._ask_bridge(bridge_url)
        self._self_aliases: frozenset[str] = frozenset()
        self._self_stale = True
        self._self_floor = False
        self._disabled = False
        self._key_mismatch = False
        self._write_stale = False
        self._last_good = _LastGood(self.target)
        self._settings: Literal["unread", "loaded", "kept", "withheld"] = "unread"
        self._unread_told: Literal["", "kept", "withheld"] = ""
        self.last_write_ms: int | None = None

    @property
    def target(self) -> Path:
        return self.out_dir / f"{self.platform}.json"

    @property
    def ready(self) -> bool:
        return self.unready is None

    @property
    def unready(self) -> str | None:
        """What a person has to put right before this publisher can do its work, None when nothing.
        An unreachable bridge makes it stale, never unready."""
        if self._reloads is None:
            return f"{self.platform}: the settings are not loaded"
        if self._disabled or self._key_mismatch:
            return None
        if self._directory.needed and self._directory.calls is None:
            missing = "BASE_URL" if self._credential else "PROJECTION_CREDENTIAL"
            return (f"{self.platform.upper()}_BRIDGE_{missing} is not set, and the rooms of a "
                    "server that is admitted whole are asked of the bridge")
        if self._managed and not self._grants.answered:
            return f"{self.platform}: the managed grants have not answered"
        return None

    # ---- sources -----------------------------------------------------------

    def _ask_bridge(self, url: str) -> None:
        """Ask the bridge at `url` from now on, unless it would refuse every question."""
        if url and self._credential:
            self._directory.calls = BridgeCalls(BridgeEndpoint(url, self._credential))

    def _ensure_sources(self) -> bool:
        """Require validated config plus live policy and identity; retry failed boot loads."""
        if self._cfg is None:
            try:
                self._cfg = self._config_loader(self.config_path)
            except Exception as exc:  # noqa: BLE001 — deny, keep running
                log.warning(
                    "config load refused: %s", type(exc).__name__,
                )
                return False
            if not self._bridge_url:
                self._ask_bridge(getattr(
                    getattr(self._cfg.platforms, self.platform), "base_url", None) or "")
        if self._reloads is None:
            try:
                self._reloads = ReloadFiles(
                    policy_path=self._cfg.policy_file,
                    identity_path=self._cfg.identity_file,
                    ai_peer=self._cfg.agent.name,
                    metrics=self.metrics,
                    policy_channels=self._directory,
                )
            except Exception as exc:  # noqa: BLE001 — deny, keep running
                log.warning(
                    "policy/identity load refused: %s", type(exc).__name__,
                )
                return False
        return True

    async def _senders(self) -> AdmittedSenders | None:
        """Whom the selected backend admits, or None when the managed grants cannot be read now."""
        policy = self._reloads.policy
        if not self._managed:
            return _file_senders(policy, self._reloads.persons, self.platform)
        if self._disabled:
            return AdmittedSenders(rooms={}, direct=())  # it grants nothing, so nothing is asked
        return await self._grants.senders(self._cfg, policy)

    async def _refresh_self(self) -> None:
        """Clear fetched aliases on lookup failure because retained self IDs may have rotated."""
        if self._directory.calls is None:
            self._self_aliases = frozenset()
            self._self_stale = not self._self_floor
            return
        try:
            async with asyncio.timeout(_BRIDGE_FETCH_TIMEOUT):
                accounts = await self._directory.calls.own_accounts()
        except (TimeoutError, BridgeUnavailableError) as exc:  # fail closed on identity
            self._self_aliases = frozenset()
            self._self_stale = True
            log.warning("self alias refresh failed: %s", type(exc).__name__)
            return
        self._self_aliases = frozenset(
            str(form) for account in accounts for form in account.get("accounts") or () if form)
        self._self_stale = False

    async def _refresh_directory(self) -> None:
        """Refresh only covered guilds so unrelated directory data cannot affect readiness."""
        guild_ids = {
            c.guild for c in self._reloads.policy.conversations
            if c.platform == self.platform and c.guild
        }
        await self._directory.refresh(guild_ids)

    # ---- publish -----------------------------------------------------------

    def _needs_write(self, semantic: dict[str, Any], units: dict[str, str], rev: int) -> bool:
        """Identical truth keeps both files' mtimes stable."""
        try:
            artifact = _unit_artifact(self.target)
            if any(stat.S_IMODE(path.stat().st_mode) != 0o600 for path in (self.target, artifact)):
                return True
            if json.loads(artifact.read_bytes()) != units:
                return True
            existing = json.loads(self.target.read_bytes())
        except (OSError, ValueError):
            return True
        if (not isinstance(existing, dict)
                or set(existing) != {*semantic, "revision", "generated_ms"}):
            return True
        return existing["revision"] != rev or any(existing[k] != v for k, v in semantic.items())

    def _units(self, semantic: Mapping[str, Any]) -> dict[str, str]:
        rooms = set(semantic["rooms"]) if semantic["enabled"] else set()
        return {
            room: entry.unit for entry in self._reloads.policy.rooms()
            if entry.platform == self.platform and entry.unit
            for room in entry.ids if room in rooms
        } if rooms else {}

    def _still_says(self, semantic: Mapping[str, Any], unread: Set[str]) -> bool:
        """Whether the confirmed list says of all but these servers what the settings say now."""
        held = None if self._managed else self._last_good.standing(self.account_key)
        if held is None or _beside(held, unread) != _beside(
                {**semantic, "revision": 0, "generated_ms": 0}, unread):
            return False
        try:
            units = json.loads(_unit_artifact(self.target).read_bytes())
        except (OSError, ValueError):
            return False
        now = self._units(semantic)
        whole = {c.guild: c.unit for c in self._reloads.policy.conversations
                 if c.platform == self.platform and c.guild in unread}
        return all(unit == now.get(room, whole.get(room.partition("/")[0]))
                   for room, unit in units.items())

    def _of_unread(self, semantic: dict[str, Any]) -> dict[str, Any] | None:
        """What to publish beside a server never read; None leaves the list on disk as it is."""
        unread = self._directory.unread
        if self._disabled or not unread or ACCESS_UNKNOWN in semantic:
            self._unread_told = ""
            return semantic
        said: Literal["kept", "withheld"] = (
            "kept" if self._still_says(semantic, unread) else "withheld")
        if said != self._unread_told:
            log.error("%s: the bridge has not told the rooms of a server that is admitted whole; "
                      "%s", self.platform, "the last good access list stays" if said == "kept"
                      else "no access list can be vouched for, so none is published")
        self._unread_told = said
        return None if said == "kept" else _withheld(self.account_key, "server_unread")

    def _publish(self, semantic: dict[str, Any]) -> int:
        """Publish both artifacts and mark stale whenever current truth fails to land."""
        units = self._units(semantic)
        revision = _placement_revision(semantic, units)
        try:
            if not self._needs_write(semantic, units, revision):
                self._write_stale = False    # file already holds current truth
                return revision
            generated_ms = int(time.time() * 1000)
            payload = {
                "revision": revision,
                "generated_ms": generated_ms,
                **semantic,
            }
            data = _canonical(payload) + b"\n"
            _write_atomic(_unit_artifact(self.target), _canonical(units) + b"\n")
            _write_atomic(self.target, data)
        except OSError:
            self._write_stale = True
            raise
        self._write_stale = False
        self.last_write_ms = generated_ms
        log.info("published %s revision %s", self.target.name, payload["revision"])
        return revision

    @property
    def _managed(self) -> bool:
        """Grants held in the managed stores are never served from an earlier copy."""
        return self._cfg is not None and self._cfg.identity.backend == "managed"

    def _settings_are(self, state: Literal["loaded", "kept", "withheld"]) -> None:
        if state != self._settings and state != "loaded":
            log.error(
                "%s: settings cannot be loaded; %s", self.platform,
                "the last good access list stays, for a day after it was last confirmed"
                if state == "kept" else "no access list can be vouched for, so none is published")
        self._settings = state

    def _confirm(self, revision: int) -> None:
        if self._managed:
            self._last_good.forget()
        elif not (self._directory.stale
                  or any(f["stale"] for f in self._reloads.status().values())):
            self._last_good.confirm(revision)

    async def _admitted(self) -> dict[str, Any]:
        if self._disabled:
            self._self_stale = False  # it grants nothing, so it needs no fresh evidence
        else:
            await self._refresh_directory()
            await self._refresh_self()
        senders = await self._senders()
        if senders is None:
            return _withheld(self.account_key, "grants_unreadable")
        return _semantic(
            cfg=self._cfg, policy=self._reloads.policy, senders=senders, platform=self.platform,
            account_key=self.account_key, self_aliases=self._self_aliases,
            ack_emoji=self._ack_emoji)

    async def tick(self) -> None:
        """One poll-and-publish cycle; every failure keeps the loop alive and
        fails closed through the withheld artifact or the last-good file."""
        if loaded := self._ensure_sources():
            self._settings_are("loaded")
            self._reloads.poll()  # swaps only validated candidates; last-good survives refusal
            platform_cfg = getattr(self._cfg.platforms, self.platform)
            self._self_floor = bool(getattr(platform_cfg, "account", None))
            # Match the enabled account key to configuration so the projection targets the correct
            # stream; a mismatch would name a leg the app never reads, so it publishes a deny.
            expected = getattr(platform_cfg, "account_key", None)
            self._key_mismatch = bool(
                platform_cfg.enabled
                and expected is not None
                and expected != self.account_key
            )
            self._disabled = not platform_cfg.enabled
            semantic = (_withheld(self.account_key, "account_mismatch") if self._key_mismatch
                        else self._of_unread(await self._admitted()))
            if semantic is None:
                return
        else:
            self._key_mismatch = False
            if not self._managed and self._last_good.standing(self.account_key) is not None:
                self._settings_are("kept")
                return
            self._settings_are("withheld")
            semantic = _withheld(self.account_key, "settings_unloaded")
        try:
            revision = self._publish(semantic)
            if loaded:
                self._confirm(revision)
        except OSError:
            log.exception("projection write failed; keeping previous file")

    def status(self) -> dict[str, Any]:
        """Report stale whenever the published projection may no longer reflect validated
        sources."""
        files = self._reloads.status() if self._reloads is not None else {}
        file_stale = any(f.get("stale", False) for f in files.values())
        dir_stale = self._directory.stale and not self._disabled
        any_stale = (
            file_stale or self._reloads is None or self._self_stale
            or self._write_stale or self._key_mismatch or dir_stale or self._grants.failing
        )
        return {
            "ok": not any_stale and self.last_write_ms is not None,
            "loaded": self._reloads is not None,
            "grants_unreadable": self._grants.failing,
            "settings": self._settings,
            "stale": any_stale,
            "files": files,
            "self_stale": self._self_stale,
            "write_stale": self._write_stale,
            "key_mismatch": self._key_mismatch,
            "directory": {
                "guilds": sorted(self._directory.needed),
                "stale": dir_stale,
            },
            "last_write_ms": self.last_write_ms,
        }

    async def close(self) -> None:
        if self._directory.calls is not None:
            await self._directory.calls.close()

    async def run(self, *, health_port: int = 0) -> None:
        """The long-running loop: tick on the existing reload cadence, forever,
        whether or not the app process exists. Optional /health + /metrics."""
        health = (
            asyncio.create_task(self._serve_health(health_port))
            if health_port else None
        )
        try:
            while True:
                try:
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("projection tick failed")
                await asyncio.sleep(self._grants.pause())
        finally:
            if health is not None:
                health.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await health
            await self.close()

    # ---- observability -----------------------------------------------------

    async def _serve_health(self, port: int) -> None:
        from aiohttp import web

        app = web.Application()
        app.router.add_get("/health", self._health)
        app.router.add_get("/live", _live)
        app.router.add_get("/ready", _ready_route([self]))
        app.router.add_get("/metrics", self._metrics)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        # All interfaces: this endpoint is read by a healthcheck from OUTSIDE
        # the container (compose), never published to the host.
        site = web.TCPSite(runner, "0.0.0.0", port)  # noqa: S104
        await site.start()
        log.info("projection health on :%s", port)
        await asyncio.Event().wait()

    async def _health(self, _request: Any) -> Any:
        from aiohttp import web

        st = self.status()
        return web.json_response(
            {"ok": st["ok"], "detail": None if st["ok"] else "stale", **st},
            status=200 if st["ok"] else 503,
        )

    async def _metrics(self, _request: Any) -> Any:
        from aiohttp import web

        return web.Response(text=self.metrics.render())


async def _live(_request: Any) -> Any:
    """Probe liveness for restarts because stale grants can fail readiness."""
    from aiohttp import web

    return web.json_response({"live": True})


def _ready_route(pubs: list[ProjectionPublisher]) -> Callable[[Any], Awaitable[Any]]:
    """What the container's healthcheck asks: a deployment whose settings do not load is refused."""
    from aiohttp import web

    async def ready(_request: Any) -> Any:
        wrong = [reason for p in pubs if (reason := p.unready) is not None]
        return web.json_response(
            {"ready": not wrong, **({"reason": "; ".join(wrong)} if wrong else {})},
            status=503 if wrong else 200)

    return ready


async def run_fleet(
    publishers: Iterable[ProjectionPublisher], *, health_port: int = 0,
    metrics: Metrics | None = None,
) -> None:
    """Share one process while isolating each publisher's loop, output and freshness state.
    /health is 200 only when every publisher is fresh; /live answers while the process serves."""
    pubs = list(publishers)
    aggregate = (
        asyncio.create_task(_serve_fleet_health(pubs, health_port, metrics))
        if health_port else None
    )
    try:
        await asyncio.gather(*(p.run() for p in pubs))
    finally:
        if aggregate is not None:
            aggregate.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await aggregate


async def _serve_fleet_health(
    pubs: list[ProjectionPublisher], port: int, metrics: Metrics | None,
) -> None:
    from aiohttp import web

    async def health(_request: Any) -> Any:
        platforms = {p.platform: p.status() for p in pubs}
        ok = all(st["ok"] for st in platforms.values())
        return web.json_response(
            {"ok": ok, "platforms": platforms}, status=200 if ok else 503)

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/live", _live)
    app.router.add_get("/ready", _ready_route(pubs))
    if metrics is not None:
        async def rendered(_request: Any) -> Any:
            return web.Response(text=metrics.render())

        app.router.add_get("/metrics", rendered)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)  # noqa: S104
    await site.start()
    log.info("fleet projection health on :%s (%d platforms)", port, len(pubs))
    await asyncio.Event().wait()
