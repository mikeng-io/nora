"""Publish bridge grants using the app's validated policy and live directory. Use wildcard receipt
grants only for explicit wildcard rooms. Settings that cannot be loaded leave the last good list in
place for a bounded time; then it is withheld, and says so. A denied room is absent, so the bridge
drops its content before journaling. A failed self lookup empties fetched aliases; self-reply
receipts fail closed."""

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
from collections.abc import Awaitable, Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Literal

import aiohttp

from nora.config_reload import POLL_SECONDS, ReloadFiles
from nora.domain.admitted_senders import EVERY_SENDER, AdmittedSenders, SendersUnreadableError
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.platform.bridge.admission import ACCESS_UNKNOWN, UnknownReason

__all__ = [
    "DEFAULT_PROJECTION_DIR",
    "ENV_ACCOUNT_KEY",
    "ENV_API_TOKEN",
    "ENV_BASE_URL",
    "ENV_BRIDGE_PORT",
    "ENV_HEALTH_PORT",
    "ENV_PLATFORM",
    "ENV_PROJECTION_DIR",
    "ENV_READS_URL",
    "ENV_SELF_URL",
    "ENV_TOKEN_FALLBACK",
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
#: Past this the managed grants count as unreadable, so a hanging store leaves no old list standing.
_GRANTS_SECONDS = 5.0

#: Reads the managed grants for one platform: the loaded config, the live policy, the platform.
ReadSenders = Callable[[Any, Any, str], Awaitable[AdmittedSenders]]

ENV_PLATFORM = "NORA_BRIDGE_PLATFORM"
ENV_ACCOUNT_KEY = "NORA_BRIDGE_ACCOUNT_KEY"
ENV_PROJECTION_DIR = "NORA_BRIDGE_PROJECTION_DIR"
ENV_SELF_URL = "NORA_BRIDGE_SELF_URL"
ENV_BASE_URL = "NORA_BRIDGE_BASE_URL"
ENV_READS_URL = "NORA_BRIDGE_READS_URL"
ENV_BRIDGE_PORT = "NORA_BRIDGE_PORT"
ENV_API_TOKEN = "NORA_BRIDGE_API_TOKEN"  # noqa: S105 — names an env var, not a secret
ENV_TOKEN_FALLBACK = "NORA_BRIDGE_TOKEN"  # noqa: S105 — contract: API_TOKEN first, TOKEN second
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

    def stands(self, account_key: str) -> bool:
        try:
            held = json.loads(self._target.read_bytes())
        except (OSError, ValueError):
            return False
        revision, age = self._confirmed()
        return (isinstance(held, dict) and set(held) == _CONTRACT_KEYS
                and held["account_key"] == account_key and held["revision"] == revision
                and abs(age) < KEEP_LAST_GOOD_SECONDS)


class BridgeChannelDirectory:
    """A local monotonic stamp proves read time only, so refresh within the TTL. Drop failed guild
    reads and return None for stale snapshots to deny access without inventing a roster."""

    def __init__(
        self, *, reads_url: str | None, token: str | None = None,
        ttl_seconds: float = _DIRECTORY_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url, self._token = reads_url, token
        self._ttl, self._clock = ttl_seconds, clock
        self._fetched_at = self._asked_at = 0.0
        self._channels: dict[str, dict[str, str]] = {}
        self._threads: dict[str, str] = {}
        self._needed: set[str] = set()
        self._failed: set[str] = set()

    def _live(self) -> bool:
        return self._fetched_at > 0 and self._clock() - self._fetched_at < self._ttl

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        if not self._live():
            return None                      # stale == unavailable, deny
        return self._channels.get(guild_id)  # absent == unread/denied guild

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

    async def refresh(
        self, session: aiohttp.ClientSession, guild_ids: Iterable[str],
    ) -> None:
        """One read per needed guild → one swapped snapshot. Runs on the
        publisher tick cadence (~3s), far inside the TTL."""
        self._needed = {str(g) for g in guild_ids}
        if not self._needed or self._url is None:
            self._failed = set(self._needed) if self._url is None else set()
            return
        headers = (
            {"Authorization": f"Bearer {self._token}"} if self._token else {}
        )
        asked = self._clock()
        channels: dict[str, dict[str, str]] = {}
        threads: dict[str, str] = {}
        failed: set[str] = set()
        for guild_id in self._needed:
            try:
                async with session.post(
                    self._url, headers=headers,
                    json={"op": "channels", "params": {"guild_id": guild_id}},
                ) as resp:
                    resp.raise_for_status()
                    body = await resp.json()
                if not body.get("available"):
                    failed.add(guild_id)
                    continue
                value = body.get("value") or {}
                gmap = value.get("channels")
                if isinstance(gmap, dict):
                    channels[guild_id] = {str(k): str(v) for k, v in gmap.items()}
                tmap = value.get("threads")
                if isinstance(tmap, dict):
                    threads.update({str(k): str(v) for k, v in tmap.items()})
            except Exception as exc:  # noqa: BLE001 — a guild read fails closed
                failed.add(guild_id)
                log.warning(
                    "channel directory read failed for a guild: %s",
                    type(exc).__name__,
                )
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
        self_url: str | None = None, self_token: str | None = None,
        reads_url: str | None = None, read_senders: ReadSenders | None = None,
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
        self.self_url = self_url
        self._reads_url = reads_url
        self._read_senders = read_senders
        self._grants_unreadable = False
        self._self_token = self_token
        self._cfg: Any = None
        self._reloads: Any = None  # ReloadFiles, once `_ensure_sources` could load them
        self._directory = BridgeChannelDirectory(
            reads_url=reads_url, token=self_token,
        )
        self._self_aliases: frozenset[str] = frozenset()
        self._self_stale = True
        self._self_floor = False
        self._disabled = False
        self._key_mismatch = False
        self._write_stale = False
        self._last_good = _LastGood(self.target)
        self._settings: Literal["unread", "loaded", "kept", "withheld"] = "unread"
        self._session: aiohttp.ClientSession | None = None
        self.last_write_ms: int | None = None

    @property
    def target(self) -> Path:
        return self.out_dir / f"{self.platform}.json"

    @property
    def ready(self) -> bool:
        """Its settings are loaded and the managed grants readable. An unreachable bridge makes it
        stale, never unready."""
        return self._reloads is not None and not self._grants_unreadable

    # ---- sources -----------------------------------------------------------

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
            if self._reads_url is None:
                base = getattr(
                    getattr(self._cfg.platforms, self.platform), "base_url", None,
                )
                if base:
                    self._directory._url = f"{base}/v1/reads"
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
        try:
            if self._read_senders is None:
                raise SendersUnreadableError("no-reader")
            async with asyncio.timeout(_GRANTS_SECONDS):
                senders = await self._read_senders(self._cfg, policy, self.platform)
        except Exception as exc:  # noqa: BLE001 — whatever it is, nobody may be admitted by it
            if not self._grants_unreadable:
                log.error("%s: the managed grants cannot be read (%s); nobody is admitted",
                          self.platform, type(exc).__name__)
            self._grants_unreadable = True
            return None
        self._grants_unreadable = False
        return senders

    async def _refresh_self(self) -> None:
        """Clear fetched aliases on lookup failure because retained self IDs may have rotated."""
        if self.self_url is None:
            self._self_aliases = frozenset()
            self._self_stale = not self._self_floor
            return
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=_BRIDGE_FETCH_TIMEOUT),
            )
        try:
            headers = (
                {"Authorization": f"Bearer {self._self_token}"}
                if self._self_token else {}
            )
            async with self._session.get(self.self_url, headers=headers) as resp:
                resp.raise_for_status()
                body = await resp.json()
            got = {body.get("primary"), body.get("self_id")} | set(
                body.get("aliases") or ()
            )
            self._self_aliases = frozenset(str(v) for v in got if v)
            self._self_stale = False
        except Exception as exc:  # noqa: BLE001 — fail closed on identity
            self._self_aliases = frozenset()
            self._self_stale = True
            log.warning("self alias refresh failed: %s", type(exc).__name__)

    async def _refresh_directory(self) -> None:
        """Refresh only covered guilds so unrelated directory data cannot affect readiness."""
        guild_ids = {
            c.guild for c in self._reloads.policy.conversations
            if c.platform == self.platform and c.guild
        }
        if guild_ids and self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=_BRIDGE_FETCH_TIMEOUT),
            )
        if self._session is not None:
            await self._directory.refresh(self._session, guild_ids)
        else:
            self._directory._needed = guild_ids  # never-read => stale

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

    def _publish(self, semantic: dict[str, Any]) -> int:
        """Publish both artifacts and mark stale whenever current truth fails to land."""
        rooms = set(semantic["rooms"]) if semantic["enabled"] else set()
        units = {
            room: entry.unit for entry in self._reloads.policy.rooms()
            if entry.platform == self.platform and entry.unit
            for room in entry.ids if room in rooms
        } if rooms else {}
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
        elif not any(f["stale"] for f in self._reloads.status().values()):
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
                        else await self._admitted())
        else:
            self._key_mismatch = False
            if not self._managed and self._last_good.stands(self.account_key):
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
            or self._write_stale or self._key_mismatch or dir_stale or self._grants_unreadable
        )
        return {
            "ok": not any_stale and self.last_write_ms is not None,
            "loaded": self._reloads is not None,
            "grants_unreadable": self._grants_unreadable,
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
        if self._session is not None:
            await self._session.close()
            self._session = None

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
                await asyncio.sleep(POLL_SECONDS)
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
        ok = all(p.ready for p in pubs)
        return web.json_response({"ready": ok}, status=200 if ok else 503)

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
