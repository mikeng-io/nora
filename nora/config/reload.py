"""Validate a changed identity/policy file before publishing one new snapshot.

The stable facades inherit the existing value's methods. Only dataclass field
reads go through the holder, so even a method captured at composition reads the
current snapshot. Poll and swap contain no await: readers on the process event
loop cannot observe a partially published value.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import tomllib
from collections.abc import Awaitable, Callable
from dataclasses import fields
from pathlib import Path
from typing import Any, Generic, Protocol, TypeVar, cast

from nora.domain.config_reload import record_reload
from nora.domain.ports import ChannelDirectory
from nora.domain.resource_registry import DiscoveredRooms
from nora.obs.metrics import Metrics
from nora.persons import Persons, PersonsError, load_persons
from nora.policy import Policy, PolicyError, load_policy

T = TypeVar("T")

log = logging.getLogger("nora.config.reload")
# ponytail: small local files, synchronously hashed every 3s; use a worker only
# if measured file size or event-loop latency makes this read material.
POLL_SECONDS = 3.0
#: The boot revision write's first retry and its backoff ceiling.
BOOT_RETRY_SECONDS = 1.0
BOOT_RETRY_MAX_SECONDS = 30.0


class _Live(Generic[T]):
    _field_names: frozenset[str]

    def __init__(self, value: T) -> None:
        object.__setattr__(self, "_current", value)

    @property
    def current(self) -> T:
        return cast("T", object.__getattribute__(self, "_current"))

    def swap(self, value: T) -> None:
        object.__setattr__(self, "_current", value)

    def __getattribute__(self, name: str) -> Any:
        if name in object.__getattribute__(self, "_field_names"):
            return getattr(object.__getattribute__(self, "_current"), name)
        return object.__getattribute__(self, name)


class LivePolicy(_Live[Policy], Policy):
    _field_names = frozenset(f.name for f in fields(Policy))
    _record: Callable[[], Awaitable[object]] | None = None

    def follow(self, record: Callable[[], Awaitable[object]]) -> None:
        """`record` swaps in what is on record whenever that is another than what is held."""
        object.__setattr__(self, "_record", record)

    @property
    def on_record(self) -> bool:
        """Whether Nora's record says what the policy is, and no file."""
        return self._record is not None

    async def refresh(self) -> None:
        if self._record is not None:
            await self._record()


class LivePersons(_Live[Persons], Persons):
    _field_names = frozenset(f.name for f in fields(Persons))


class RestartRequiredError(ValueError):
    """A field's consumer is built at boot; refuse this entire candidate."""


class ReloadRefusedError(ValueError):
    """A candidate that is read well and must not be applied; its text is ours, safe to log."""


#: The agent's config.toml: its path and the bytes it was parsed from.
BootConfig = tuple[Path, bytes]


class Recorder(Protocol):
    """Awaited before a reload that changes the text goes live; raising
    refuses the reload, so live state never runs ahead of its record."""

    async def record_reload(self, file: str, path: Path, content: str) -> None: ...

    async def recorded_contents(self, file: str) -> list[str]: ...


def _lists_rooms(content: str) -> bool:
    try:
        return bool(tomllib.loads(content).get("conversations"))
    except ValueError:
        return False


async def _answer_nothing_allowed(
    policy: Policy, recorder: Recorder, *, platforms_on: bool,
    sleep: Callable[[float], Awaitable[object]],
) -> None:
    """With a platform on, an emptied file would end every waiting message as refused."""
    if policy.conversations:
        return
    delay = BOOT_RETRY_SECONDS
    while True:
        try:
            listed = any(map(_lists_rooms, await recorder.recorded_contents("policy.toml")))
            break
        except Exception:  # unknown is not "never": nothing is served until it is read
            log.exception("whether an earlier policy.toml listed rooms cannot be read; retrying")
            await sleep(delay)
            delay = min(delay * 2, BOOT_RETRY_MAX_SECONDS)
    if listed and platforms_on:
        raise PolicyError(
            "policy.toml lists no conversation and an earlier one recorded here did. Nora does "
            "not start on it, so that what waits for her keeps waiting. Put the rooms back, or "
            "switch every platform off.")
    log.warning("policy.toml lists no conversation, so Nora answers no room%s",
                ". An earlier one recorded here listed rooms" if listed else "")


class FileReload(Generic[T]):
    def __init__(
        self, path: Path, holder: _Live[T], loader: Callable[[Path], T],
        validate: Callable[[T], None], metrics: Metrics, *, name: str | None = None,
        boot: bytes | None = None,
    ) -> None:
        self.path, self.holder, self.loader = path, holder, loader
        self.validate, self.metrics = validate, metrics
        self.name = name or path.name
        self.recorder: Recorder | None = None
        # `boot`: the bytes the holder was parsed from, never a second read
        self._seen, data = (self._read() if boot is None else (
            (self.path.stat().st_mtime_ns, hashlib.sha256(boot).digest()), boot))
        self._applied = self._seen
        #: the text this holder booted with: what its boot revision records
        self.boot_text = data.decode("utf-8", "replace")

    def _fingerprint(self) -> tuple[int, bytes]:
        return self._read()[0]

    def _read(self) -> tuple[tuple[int, bytes], bytes]:
        mtime = self.path.stat().st_mtime_ns
        data = self.path.read_bytes()
        return (mtime, hashlib.sha256(data).digest()), data

    def _candidate(self) -> tuple[T, tuple[int, bytes], bytes] | None:
        # A changed file that loaded and validated; None if unchanged or refused.
        data = b""
        try:
            signature, data = self._read()
        except OSError as exc:
            signature = (-1, type(exc).__name__.encode())
        if signature == self._seen:
            return None
        unchanged = signature[1] == self._seen[1]
        self._seen = signature
        if unchanged:
            return None
        try:
            candidate = self.loader(self.path)
            if self._fingerprint() != signature:
                raise ValueError("file changed while being validated")
            self.validate(candidate)
        except RestartRequiredError as exc:
            log.warning("%s reload requires restart: %s", self.path.name, exc)
            record_reload(self.metrics, self.path.name, "restart_required")
        except ReloadRefusedError as exc:
            log.warning("%s reload refused: %s; the last good one stays", self.path.name, exc)
            record_reload(self.metrics, self.path.name, "refused")
        except Exception as exc:  # noqa: BLE001 — retain the last good state on any validation failure
            # Loader exceptions may quote private TOML values. Name the error
            # class, never serialize their input or a source path into logs.
            log.warning("%s reload refused: %s", self.path.name, type(exc).__name__)
            record_reload(self.metrics, self.path.name, "refused")
        else:
            return candidate, signature, data
        return None

    def _swap(self, candidate: T, signature: tuple[int, bytes]) -> None:
        self.holder.swap(candidate)
        self._applied = signature
        record_reload(self.metrics, self.path.name, "applied")

    def poll(self) -> None:
        """Reload now. Only for a holder with no recorder: a recorded one
        reloads through `apoll`, which writes the record first."""
        if self.recorder is not None:
            raise RuntimeError(f"{self.name} is recorded; reload it through apoll")
        if (found := self._candidate()) is not None:
            self._swap(found[0], found[1])

    async def apoll(self) -> None:
        """Reload now, recording a changed text before it goes live. A failed
        record refuses the reload (counted `unrecorded`); the next poll retries."""
        if (found := self._candidate()) is None:
            return
        candidate, signature, data = found
        if self.recorder is not None and signature[1] != self._applied[1]:
            try:
                await self.recorder.record_reload(
                    self.name, self.path, data.decode("utf-8", "replace"))
            except Exception:  # the old state stays live and the next poll retries
                log.exception("%s reload not recorded; refused", self.name)
                record_reload(self.metrics, self.path.name, "unrecorded")
                self._seen = self._applied
                return
        self._swap(candidate, signature)  # no await between the record and the swap

    def status(self) -> dict[str, object]:
        try:
            signature = self._fingerprint()
            return {"stale": signature[1] != self._applied[1]}
        except OSError:
            return {"stale": True}

    async def run(self) -> None:
        while True:
            await asyncio.sleep(POLL_SECONDS)
            await self.apoll()


def _read_once(path: Path, error: type[Exception], name: str, *, strict: bool) -> bytes | None:
    # Strict (the agent's boot record): read once or refuse, never a later re-read.
    # Otherwise None leaves the loader to read again and name the failure.
    try:
        return Path(path).expanduser().read_bytes()
    except OSError as exc:
        if not strict:
            return None
        reason = ("not found" if isinstance(exc, FileNotFoundError)
                  else f"not readable ({exc.strerror})")
        raise error(f"{name} file {reason}: {path}") from None


def validate_pair(persons: Persons, ai_peer: str) -> None:
    if ai_peer in persons.by_person:
        raise ValueError("identity.toml uses the id reserved for Nora's own aiPeer")


class ReloadFiles:
    def __init__(
        self, *, policy_path: Path, identity_path: Path, ai_peer: str, metrics: Metrics,
        validate_persons: Callable[[Persons], object] = lambda _: None,
        policy_channels: ChannelDirectory | None = None, strict_boot: bool = False,
        discovered_rooms: DiscoveredRooms | None = None, platforms_on: bool = True,
    ) -> None:
        # Each file read once: the bytes parsed are the bytes the boot records.
        identity_bytes = _read_once(identity_path, PersonsError, "persons", strict=strict_boot)
        policy_bytes = _read_once(policy_path, PolicyError, "policy", strict=strict_boot)
        self.persons = LivePersons(load_persons(identity_path, source=identity_bytes))
        if discovered_rooms is None and policy_channels is not None:
            discovered_rooms = DiscoveredRooms()
        self.discovered_rooms = discovered_rooms
        #: Runs after each look at the files, for what follows them. It never raises.
        self.after: Callable[[], Awaitable[object]] | None = None
        self.platforms_on = platforms_on

        def policy_loader(path: Path, source: bytes | None = None) -> Policy:
            return load_policy(path, channels=policy_channels, discovery=self.discovered_rooms,
                               source=source)

        self.policy = LivePolicy(policy_loader(policy_path, policy_bytes))
        validate_pair(self.persons, ai_peer)
        validate_persons(self.persons)
        boot_policy = self.policy.current

        def check_policy(candidate: Policy) -> None:
            # Nothing allowed is a first set-up only: an emptied file would have the bridges drop
            # what arrives, for good.
            if self.policy.conversations and not candidate.conversations:
                raise ReloadRefusedError("it lists no conversation and the running one does")
            if candidate.registry.primary_unit() != boot_policy.registry.primary_unit():
                raise RestartRequiredError("policy.units primary unit")
            if candidate.declared_units != boot_policy.declared_units:
                raise RestartRequiredError("policy.units")

        def check_persons(candidate: Persons) -> None:
            validate_pair(candidate, ai_peer)
            validate_persons(candidate)

        self.files = (
            FileReload(policy_path, self.policy, policy_loader, check_policy, metrics,
                       name="policy.toml", boot=policy_bytes),
            FileReload(identity_path, self.persons, load_persons, check_persons, metrics,
                       name="identity.toml", boot=identity_bytes),
        )

    async def record_with(
        self, recorder: Recorder, *, boot_config: BootConfig | None = None,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        """Record every reload that changes either file before it goes live.
        With `boot_config` (the agent's path and the bytes it parsed), first
        record what it booted with, retrying until durable; nothing serves before."""
        if boot_config is not None:
            # Asked first: a file she does not start on is never recorded as one she ran on.
            await _answer_nothing_allowed(
                self.policy, recorder, platforms_on=self.platforms_on, sleep=sleep)
            path, data = boot_config
            boot = [("config.toml", path, data.decode("utf-8", "replace")),
                    *((f.name, f.path, f.boot_text) for f in self.files)]
            delay = BOOT_RETRY_SECONDS
            while boot:
                try:
                    await recorder.record_reload(*boot[0])
                except Exception:  # retried: the agent serves nothing unrecorded
                    log.exception("boot revision of %s not recorded; retrying", boot[0][0])
                    self.files[0].metrics.inc("nora_revision_record_failures_total",
                                              kind="config")
                    await sleep(delay)
                    delay = min(delay * 2, BOOT_RETRY_MAX_SECONDS)
                    continue
                boot.pop(0)
        for file in self.files:
            file.recorder = recorder

    def poll(self) -> None:
        for file in self.files:
            file.poll()

    async def apoll(self) -> None:
        for file in self.files:
            await file.apoll()
        await self.follow()

    async def follow(self) -> None:
        """Have the registry's rows say what the file says now, while the file is what counts."""
        if self.after is not None and not self.policy.on_record:
            await self.after()

    def status(self) -> dict[str, dict[str, object]]:
        return {file.path.stem: file.status() for file in self.files}

    async def run(self) -> None:
        while True:
            await asyncio.sleep(POLL_SECONDS)
            await self.apoll()
