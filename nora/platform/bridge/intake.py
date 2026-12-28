"""Hand a bridge's journal over to Nora's `intake` instead of the queue: one operation per event,
a place in the journal kept on disk, and the events Nora refuses as broken set aside as evidence
beside it. Each answer is sorted by what it says of the event, never guessed."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp

from .envelope import MAX_EVENT_ID_CHARS, Envelope, wire_ok
from .journal import replace_durably

log = logging.getLogger("nora.platform.bridge.intake")

#: Long enough for a loaded Nora to record one event; a timeout is sent again, never dropped.
POST_TIMEOUT_SECONDS = 30.0
#: Rejections that say the installation is wrong, not the event: kept and sent again.
_INSTALLATION_REASONS = frozenset({"unknown_version", "unknown_kind"})
_REFUSED_STATUS = {400: "unreadable", 401: "not_signed_in", 403: "refused", 404: "not_served"}
_JSON = {"Content-Type": "application/json"}


class EventSetAside(Exception):  # noqa: N818 — an outcome, not a fault
    """Nora refused this event itself, so it is kept as evidence and the next one goes on."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class IntakeRefusedError(RuntimeError):
    """Nora refused the installation, not the event: kept, sent again, reported unhealthy."""


class IntakeUnavailableError(RuntimeError):
    """Whether Nora took the event is not known: kept and sent again."""


def _write_atomically(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    replace_durably(tmp, path)


def _record_digest(record: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


class IntakeSpool:
    """What the bridge keeps for this route, in one directory beside its journal: how far it has
    handed over, the events set aside, and the file whose presence asks to send them again."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.position_path = directory / "position.json"
        self.set_aside_path = directory / "set-aside.jsonl"
        self.resend_path = directory / "resend"
        self._set_aside: list[dict[str, Any]] | None = None

    def load_position(self, records: list[dict[str, Any]]) -> int:
        """How far the journal was handed over. A lost, damaged or foreign position is 0, which is
        safe because a repeat acts once."""
        try:
            saved = json.loads(self.position_path.read_text())
            offset = saved["offset"]
            if (type(offset) is int and 0 < offset <= len(records)
                    and saved["last"] == _record_digest(records[offset - 1])):
                return offset
        except FileNotFoundError:
            return 0
        except (OSError, ValueError, KeyError, TypeError):
            pass
        log.warning("intake position unreadable or not this journal's; sending from the start")
        return 0

    def save_position(self, offset: int, last: Mapping[str, Any]) -> None:
        """Save, durably, that the journal is handed over up to `offset`, ending at `last`."""
        self.directory.mkdir(parents=True, exist_ok=True)
        _write_atomically(self.position_path, json.dumps(
            {"offset": offset, "last": _record_digest(last)}).encode())

    def forget_position(self) -> None:
        """The journal holds nothing that was handed over any more."""
        self.position_path.unlink(missing_ok=True)

    def _held(self) -> list[dict[str, Any]]:
        if self._set_aside is None:
            held: list[dict[str, Any]] = []
            try:
                lines = self.set_aside_path.read_text().splitlines()
            except FileNotFoundError:
                lines = []
            for line in lines:
                try:
                    held.append(json.loads(line))
                except ValueError:
                    # A torn last append; kept so that no rewrite loses it.
                    held.append({"unreadable": line})
            self._set_aside = held
        return self._set_aside

    def set_aside(self, envelope: Envelope, reason: str, *, at_ms: int) -> None:
        """Keep a refused event as evidence, durably, before the journal moves past it."""
        self.directory.mkdir(parents=True, exist_ok=True)
        entry = {"at_ms": at_ms, "reason": reason, "envelope": envelope.to_fields()}
        held = self._held()
        line = json.dumps(entry, separators=(",", ":")).encode() + b"\n"
        with self.set_aside_path.open("a+b") as fh:
            if fh.seek(0, os.SEEK_END) > 0:
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    line = b"\n" + line  # a torn last line stays a line of its own
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        held.append(entry)

    def keep_only(self, entries: list[dict[str, Any]]) -> None:
        """Rewrite the set-aside events as `entries`, durably."""
        self.directory.mkdir(parents=True, exist_ok=True)
        _write_atomically(self.set_aside_path, b"".join(
            json.dumps(e, separators=(",", ":")).encode() + b"\n" for e in entries))
        self._set_aside = list(entries)

    def set_aside_entries(self) -> list[dict[str, Any]]:
        return list(self._held())

    def report(self, now_ms: int) -> dict[str, Any]:
        """How many are set aside and the oldest's age in seconds: counts only, no content, and
        neither while the disk will not say."""
        try:
            held = self._held()
        except OSError:
            return {"set_aside": None, "set_aside_oldest_seconds": None}
        oldest = min((e["at_ms"] if type(e.get("at_ms")) is int else now_ms for e in held),
                     default=None)
        return {"set_aside": len(held),
                "set_aside_oldest_seconds": None if oldest is None
                else max(0, now_ms - oldest) / 1000}


def _reason(body: Mapping[str, Any]) -> str:
    payload = body.get("payload")
    reason = payload.get("reason") if isinstance(payload, Mapping) else None
    return reason if isinstance(reason, str) and reason else "rejected"


def sendable(envelope: Envelope) -> bool:
    """Whether the door can read this event at all. One it cannot would be answered 400, which
    says the installation is wrong and holds the journal for ever, so it is set aside unsent."""
    return 0 < len(envelope.event_id) <= MAX_EVENT_ID_CHARS and wire_ok(envelope.to_fields())


class IntakeProducer:
    """`StreamProducer`'s twin over `intake`: `enqueue` returns only once Nora's record of the
    event is durable, raises `EventSetAside` once the event is kept as evidence, and otherwise
    raises, keeping it to be sent again."""

    def __init__(self, *, url: str, credential: str, spool: IntakeSpool,
                 timeout: float = POST_TIMEOUT_SECONDS) -> None:
        self._submit = url.rstrip("/") + "/v1/intake/operations"
        self._headers = {"Authorization": f"Bearer {credential}"}
        self.spool = spool
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None
        #: Why Nora last refused the installation; None once she takes an event.
        self.refused: str | None = None

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _post(self, envelope: Envelope) -> tuple[int, dict[str, Any] | None]:
        session = self._session
        if session is None or session.closed:
            session = self._session = aiohttp.ClientSession(timeout=self._timeout)
        body = json.dumps({"id": envelope.event_id, "kind": "event",
                           "envelope": envelope.to_fields()},
                          separators=(",", ":"), allow_nan=False).encode()
        try:
            # A redirect would hand the event to whoever it names: a refusal, never followed.
            async with session.post(self._submit, data=body, allow_redirects=False,
                                    headers={**self._headers, **_JSON}) as resp:
                try:
                    answer = await resp.json(content_type=None)
                except ValueError:
                    answer = None
                return resp.status, answer if isinstance(answer, dict) else None
        except (TimeoutError, aiohttp.ClientError) as exc:
            raise IntakeUnavailableError(type(exc).__name__) from exc

    def _refuse(self, why: str) -> IntakeRefusedError:
        if self.refused != why:
            log.error("intake refused this bridge (%s); keeping its journal", why)
        self.refused = why
        return IntakeRefusedError(why)

    async def hand_over(self, envelope: Envelope) -> str:
        """The canonical id once Nora holds the event, or the exception its answer calls for."""
        if not sendable(envelope):
            raise EventSetAside("broken")
        status, answer = await self._post(envelope)
        if 300 <= status < 400:
            raise self._refuse("redirected")
        if status == 413:
            raise EventSetAside("too_large")
        if status in _REFUSED_STATUS:
            raise self._refuse(_REFUSED_STATUS[status])
        outcome = answer.get("outcome") if answer is not None else None
        if outcome == "complete":
            payload = answer.get("payload") if answer is not None else None
            canonical = payload.get("event_id") if isinstance(payload, Mapping) else None
            if not isinstance(canonical, str) or not canonical:
                raise IntakeUnavailableError("complete without an event id")
            self.refused = None
            return canonical
        if outcome == "rejected" and answer is not None:
            reason = _reason(answer)
            if reason in _INSTALLATION_REASONS:
                raise self._refuse(reason)
            raise EventSetAside(reason)
        if outcome == "denied":
            raise self._refuse("denied")
        raise IntakeUnavailableError(str(outcome or status))

    async def enqueue(self, envelope: Envelope) -> tuple[str, str]:
        """`StreamProducer.enqueue`'s contract: `("intake", canonical id)` once handed over."""
        try:
            return "intake", await self.hand_over(envelope)
        except EventSetAside as aside:
            self.spool.set_aside(envelope, aside.reason, at_ms=int(time.time() * 1000))
            log.warning("intake set an event aside (%s)", aside.reason)
            raise

    async def resend_set_aside(self) -> None:
        """When the operator asks, by creating the spool's `resend` file, send every set-aside
        event again: one Nora now takes leaves the evidence, the rest stay. Stops, asked still,
        at the first answer that keeps an event."""
        if not self.spool.resend_path.exists():
            return
        entries = self.spool.set_aside_entries()
        kept: list[dict[str, Any]] = []
        for i, entry in enumerate(entries):
            try:
                await self.hand_over(Envelope.from_fields(entry["envelope"]))
            except EventSetAside as aside:
                kept.append({**entry, "reason": aside.reason})
            except (KeyError, TypeError, ValueError, AttributeError):
                kept.append(entry)
            except (IntakeRefusedError, IntakeUnavailableError):
                self.spool.keep_only(kept + entries[i:])
                return
        self.spool.keep_only(kept)
        self.spool.resend_path.unlink(missing_ok=True)

    def report(self) -> dict[str, Any]:
        """What the bridge's health says of this route: counts and a closed reason, no content."""
        return {"intake_refused": self.refused,
                **self.spool.report(int(time.time() * 1000))}


INTAKE_URL_ENV = "NORA_BRIDGE_INTAKE_URL"
INTAKE_CREDENTIAL_ENV = "NORA_BRIDGE_INTAKE_CREDENTIAL"
REDIS_URL_ENV = "NORA_REDIS_URL"


def inbound_route(environ: Mapping[str, str]) -> str:
    """`queue` or `intake`, whichever the bridge's settings name; both or neither refuses to start,
    since a bridge with two hand-overs or none would lose or split its journal."""
    redis, intake = bool(environ.get(REDIS_URL_ENV)), bool(environ.get(INTAKE_URL_ENV))
    if redis == intake:
        raise SystemExit(f"set exactly one of {REDIS_URL_ENV} or {INTAKE_URL_ENV}")
    if intake and not environ.get(INTAKE_CREDENTIAL_ENV):
        raise SystemExit(f"{INTAKE_URL_ENV} needs {INTAKE_CREDENTIAL_ENV}")
    return "intake" if intake else "queue"


@dataclass(frozen=True)
class IntakeSettings:
    """The `intake` route a bridge's settings name; its credential never shows in a repr."""

    url: str
    credential: str = field(repr=False)

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> IntakeSettings | None:
        """None for the queue, and a refusal to start for both routes or neither."""
        if inbound_route(environ) == "queue":
            return None
        return cls(environ[INTAKE_URL_ENV], environ[INTAKE_CREDENTIAL_ENV])

    def producer(self, journal_path: Path) -> IntakeProducer:
        """An intake producer whose spool is a directory beside the journal."""
        spool = IntakeSpool(journal_path.with_name(journal_path.name + ".intake"))
        return IntakeProducer(url=self.url, credential=self.credential, spool=spool)
