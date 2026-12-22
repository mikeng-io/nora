"""Keep the raw source tuple private and stable across envelope versions. Use an opaque HMAC event
ID publicly so rotation changes aliases without changing canonical identity."""

from __future__ import annotations

import hashlib
import hmac
import math
from dataclasses import dataclass, field
from typing import Any

ENVELOPE_VERSION = 2
#: v1 kinds — every one carries a `NormalizedMessage` in `message` (a summons
#: message may be an empty shell; that is the utterance path's own rule).
V1_KINDS = frozenset({"message", "edit", "delete", "reaction", "summons"})
# Observations describe source objects and must remain distinct from utterances.
KINDS = V1_KINDS | frozenset({
    "message_metadata", "poll", "room", "membership", "pin", "artifact",
})
_SEP = "\x1f"
#: How deep an envelope may nest: a bridge's reach 8, and Nora's door reads about 195.
MAX_NESTING = 32
#: The longest event id Nora's door takes as an operation's id; an id is `v<n>:` and 64 hex digits.
MAX_EVENT_ID_CHARS = 128
_INT_LIMIT = 2**63


def _plain_text(text: str) -> bool:
    """No NUL, which Postgres stores nowhere, and no lone surrogate, which is not UTF-8."""
    if "\x00" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def wire_ok(value: Any) -> bool:
    """Whether `value` has a strict JSON form that Nora's door reads and Postgres stores: string
    keys, finite numbers, integers within 64 bits, text without NUL or lone surrogate, and
    nesting within MAX_NESTING. A bridge sends nothing else, and Nora records nothing else."""
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, dict | list) and depth > MAX_NESTING:
            return False
        if isinstance(item, dict):
            if not all(isinstance(k, str) and _plain_text(k) for k in item):
                return False
            stack.extend((v, depth + 1) for v in item.values())
        elif isinstance(item, list):
            stack.extend((v, depth + 1) for v in item)
        elif isinstance(item, str):
            if not _plain_text(item):
                return False
        elif isinstance(item, bool) or item is None:
            continue
        elif isinstance(item, int):
            if not -_INT_LIMIT <= item < _INT_LIMIT:
                return False
        elif not (isinstance(item, float) and math.isfinite(item)):
            return False
    return True


def canonical_source_key(
    platform: str, account_key: str, conversation_id: str, kind: str, upstream: str
) -> str:
    """The key-version-independent source identity. `upstream` is the platform's
    own transition identity (message id + revision, receipt identity, ...)."""
    if kind not in KINDS:
        raise ValueError(f"unknown bridge kind {kind!r}")
    parts = (platform, account_key, conversation_id, kind, upstream)
    if any(_SEP in p or not p for p in parts):
        raise ValueError("source identity parts must be non-empty and separator-free")
    return _SEP.join(parts)


def canonical_digest(source_key: str) -> str:
    """The DB-level uniqueness digest — unkeyed on purpose: uniqueness must be
    independent of the correlation-key version."""
    return hashlib.sha256(source_key.encode()).hexdigest()


def event_id(source_key: str, *, key: bytes, key_version: int) -> str:
    """`v{key_version}:{hmac}` — an opaque, unguessable alias of the source."""
    digest = hmac.new(key, source_key.encode(), hashlib.sha256).hexdigest()
    return f"v{key_version}:{digest}"


@dataclass(frozen=True)
class Envelope:
    """The complete stream field payload (docs/design/platform/README.md)."""

    platform: str
    account_key: str
    kind: str
    source_key: str  # canonical tuple, private
    event_id: str
    conversation_id: str
    conversation_type: str
    sender_id: str
    sender_name: str | None
    sent_ms: int | None  # upstream author time; None = bridge never saw it
    received_ms: int  # bridge-local receive time
    queued_ms: int  # enqueue time (== received_ms unless journal replay)
    time_quality: str  # "upstream" | "bridge_local"
    # Serialized NormalizedMessage fields, or None for a v2 envelope whose
    # event is a pure observation — never a fake utterance or an empty
    # speaker line.
    message: dict[str, Any] | None
    # Serialized typed `Observation` (rehydrate.py's observation form): the
    # sidecar a source event carries next to (a poll created as a message)
    # or instead of (a vote, a member join, a pin) an utterance.
    observation: dict[str, Any] | None = None
    attachments: tuple[dict[str, Any], ...] = ()
    trace: dict[str, str] = field(default_factory=dict)  # traceparent/tracestate only
    receipt: dict[str, str] | None = None  # optional enqueue receipt {emoji}
    # The admission-projection revision the bridge applied to this event; the
    # app re-checks CURRENT policy before acting — this is provenance, not authority.
    admission_rev: int | None = None

    def version(self) -> int:
        """Use v2 for observation sidecars and kinds a v1 consumer cannot interpret, so an old app
        keeps accepting ordinary messages during a mixed-version rollout."""
        if self.observation is not None or self.kind not in V1_KINDS:
            return 2
        return 1

    def to_fields(self) -> dict[str, Any]:
        return {
            "v": self.version(),
            "platform": self.platform,
            "account_key": self.account_key,
            "kind": self.kind,
            "source_key": self.source_key,
            "event_id": self.event_id,
            "conversation_id": self.conversation_id,
            "conversation_type": self.conversation_type,
            "sender_id": self.sender_id,
            "sender_name": self.sender_name,
            "sent_ms": self.sent_ms,
            "received_ms": self.received_ms,
            "queued_ms": self.queued_ms,
            "time_quality": self.time_quality,
            "message": self.message,
            "observation": self.observation,
            "attachments": list(self.attachments),
            "trace": self.trace,
            "receipt": self.receipt,
            "admission_rev": self.admission_rev,
        }

    @classmethod
    def from_fields(cls, fields: dict[str, Any]) -> Envelope:
        """Accept every emitted version to keep older journals replayable after upgrades. Any other
        version is a retained failure at the boundary, never a best-effort parse."""
        v = fields.get("v")
        if v == 1:
            if fields.get("observation") is not None:
                raise ValueError("v1 envelope cannot carry observation")
            if not fields.get("message"):
                raise ValueError("v1 envelope requires message")
        elif v == 2:
            if str(fields.get("kind")) not in KINDS:
                raise ValueError(f"unknown bridge kind {fields.get('kind')!r}")
            if fields.get("observation") is None and not fields.get("message"):
                raise ValueError("v2 envelope needs message or observation")
        else:
            raise ValueError(f"unsupported envelope version {v!r}")
        trace = fields.get("trace") or {}
        trace = {k: v for k, v in trace.items() if k in ("traceparent", "tracestate")}
        message = fields.get("message")
        observation = fields.get("observation")
        return cls(
            platform=str(fields["platform"]),
            account_key=str(fields["account_key"]),
            kind=str(fields["kind"]),
            source_key=str(fields["source_key"]),
            event_id=str(fields["event_id"]),
            conversation_id=str(fields["conversation_id"]),
            conversation_type=str(fields["conversation_type"]),
            sender_id=str(fields["sender_id"]),
            sender_name=fields.get("sender_name"),
            sent_ms=fields.get("sent_ms"),
            received_ms=int(fields["received_ms"]),
            queued_ms=int(fields["queued_ms"]),
            time_quality=str(fields.get("time_quality") or "bridge_local"),
            message=None if message is None else dict(message),
            observation=None if observation is None else dict(observation),
            attachments=tuple(dict(a) for a in fields.get("attachments") or ()),
            trace=trace,
            receipt=fields.get("receipt"),
            admission_rev=fields.get("admission_rev"),
        )
