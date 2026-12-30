"""Record platform observations separately so state changes never invent speakers. Keep event
identity distinct from object and state keys because add, remove and add are three events on one
object. Use source order only where proven and label arrival order separately.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, get_args

from nora.domain.models import EditTarget
from nora.domain.observation_payload import ObservationPayload, Operation
from nora.domain.offers import OfferPayload

#: The observation payload contract version the wire `contract` field carries.
#: Bumped only when a payload shape changes incompatibly; an unrecognized
#: contract is a retained failure, never a best-effort parse.
OBSERVATION_CONTRACT = 1

ObjectKind = Literal[
    "reaction", "message_metadata", "poll", "room", "membership", "pin",
    "artifact", "offer",
]
OBJECT_KINDS: tuple[str, ...] = get_args(ObjectKind)
OPERATIONS: tuple[str, ...] = get_args(Operation)

#: Who acted, per the source — distinct from the subject an observation is
#: about (a moderator removes a member: actor known-or-not, subject the member).
ActorStatus = Literal["known", "anonymous", "not_supplied", "not_applicable"]
ACTOR_STATUSES: tuple[str, ...] = (
    "known", "anonymous", "not_supplied", "not_applicable",
)

#: Known gaps mean unavailable, including Instagram polls on mautrix-meta v0.2609.0. Absence
#: from this set does not establish support.
UNSUPPORTED_KINDS: dict[str, frozenset[str]] = {
    "instagram": frozenset({"poll"}),
}

#: Where `occurred_ms` came from. `unknown`: the source gave no time and the
#: observation carries no fabricated one.
TimeQuality = Literal["upstream", "bridge_local", "unknown"]

#: The legal operations per object kind — the discriminated half of the
#: union's validation. An op outside this table fails closed at the boundary.
KIND_OPERATIONS: dict[str, frozenset[str]] = {
    # add/remove are per-actor deltas; clear empties a covered emoji/actor
    # scope; snapshot carries counts/known reactors, never fabricated history.
    "reaction": frozenset({"add", "remove", "clear", "snapshot"}),
    # A message's own metadata (forward origin, expiry, view-once, shared refs). create on first
    # sight, revise on a changed report, withdraw when the source retracts it.
    "message_metadata": frozenset({"create", "revise", "withdraw"}),
    # Definition changes, selections and snapshots have distinct payloads. Clear only the
    # covered votes.
    "poll": frozenset(
        {"create", "revise", "withdraw", "add", "remove", "clear", "snapshot"}
    ),
    # Changed typed fields (title/topic/permissions/thread lifecycle); a
    # snapshot replaces only its covered field set.
    "room": frozenset({"create", "revise", "withdraw", "snapshot"}),
    # add/remove/revise are subject deltas; snapshot is a member-set read in
    # the scope the source declares (`covered`, e.g. "channel" vs "guild").
    "membership": frozenset({"add", "remove", "revise", "snapshot"}),
    # add/remove pin or unpin a target; snapshot reads the room's pin set.
    "pin": frozenset({"add", "remove", "snapshot"}),
    # A shared post/artifact reference: custody and metadata, never the bytes.
    "artifact": frozenset({"create", "revise", "withdraw"}),
    # Nora's own offer (create) and each pick of its options (revise).
    "offer": frozenset({"create", "revise"}),
}


@dataclass(frozen=True)
class SourceScope:
    """Private account and room scope. Keep threads within their parent room to preserve
    ownership.
    """

    platform: str
    account_key: str
    conversation_id: str
    thread: str = ""

    def key(self) -> tuple[str, str, str, str]:
        return (
            self.platform, self.account_key, self.conversation_id, self.thread,
        )


@dataclass(frozen=True)
class Coverage:
    """Limit completeness to the exact collection or window the source attests to."""

    complete: bool = True
    covered: str = "event"
    gaps: tuple[str, ...] = ()
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"complete": self.complete, "covered": self.covered,
                "gaps": list(self.gaps), "reason": self.reason}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Coverage:
        return cls(complete=bool(d.get("complete", True)),
                   covered=str(d.get("covered") or "event"),
                   gaps=tuple(str(g) for g in d.get("gaps") or ()),
                   reason=str(d.get("reason") or ""))


def _pairs(d: dict[str, int] | None) -> tuple[tuple[str, int], ...]:
    return tuple(sorted((str(k), int(v)) for k, v in (d or {}).items()))


def _pairs_to_dict(
    pairs: tuple[tuple[str, int], ...] | dict[str, int],
) -> dict[str, int]:
    return dict(pairs)


def _target_dict(t: EditTarget | None) -> dict[str, Any] | None:
    if t is None:
        return None
    return {"message_id": t.message_id, "sent_ts": t.sent_ts,
            "mentions_known": t.mentions_known}


def _target_of(d: dict[str, Any] | None) -> EditTarget | None:
    if not d:
        return None
    return EditTarget(message_id=str(d.get("message_id") or ""),
                      sent_ts=d.get("sent_ts"),
                      mentions_known=bool(d.get("mentions_known", True)))


def _target_key(t: EditTarget) -> str:
    """Encode either edit-target scheme consistently for indexing and relinking."""
    if t.message_id:
        return f"id:{t.message_id}"
    return f"ts:{t.sent_ts}"


def target_key(target: EditTarget | None, *, author_id: str = "") -> str | None:
    if target is None:
        return None
    key = _target_key(target)
    return f"{key}:author:{author_id}" if not target.message_id and author_id else key


def target_from_key(key: str | None) -> EditTarget | None:
    """`target_key`'s inverse — the same two schemes back to an
    `EditTarget`. Anything else is malformed stored data, not a guess."""
    if not key:
        return None
    scheme, _, rest = key.partition(":")
    if scheme == "id" and rest:
        return EditTarget(message_id=rest)
    if scheme == "ts" and rest:
        return EditTarget(sent_ts=int(rest.partition(":author:")[0]))
    raise ValueError(f"malformed target_key {key!r}")


@dataclass(frozen=True)
class ReactionPayload(ObservationPayload):
    """For a clear, an empty scope covers everything the source observed. For snapshots,
    reactors=None means no identities were supplied. Aggregate counts cannot identify actors.
    """

    emoji: str = ""
    covered_emojis: tuple[str, ...] = ()
    covered_actors: tuple[str, ...] = ()
    counts: tuple[tuple[str, int], ...] = ()
    reactors: tuple[str, ...] | None = None
    kind: str = field(default="reaction", init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "counts", _pairs(dict(self.counts)))
        if self.reactors is not None:
            object.__setattr__(self, "reactors", tuple(self.reactors))

    def validate(self, operation: Operation) -> None:
        if operation in ("add", "remove") and not self.emoji:
            raise ValueError("reaction delta requires emoji")
        if operation == "snapshot" and not (
            self.counts or self.reactors is not None
        ):
            raise ValueError("reaction snapshot requires counts or reactors")
        if operation in ("add", "remove") and (
            self.counts or self.reactors is not None
        ):
            raise ValueError("reaction delta cannot carry snapshot fields")

    def to_dict(self) -> dict[str, Any]:
        return {"emoji": self.emoji,
                "covered_emojis": list(self.covered_emojis),
                "covered_actors": list(self.covered_actors),
                "counts": _pairs_to_dict(self.counts),
                "reactors": (None if self.reactors is None
                             else list(self.reactors))}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ReactionPayload:
        reactors = d.get("reactors")
        return cls(emoji=str(d.get("emoji") or ""),
                   covered_emojis=tuple(d.get("covered_emojis") or ()),
                   covered_actors=tuple(d.get("covered_actors") or ()),
                   counts=_pairs(d.get("counts")),
                   reactors=(None if reactors is None else tuple(reactors)))


@dataclass(frozen=True)
class MessageMetadataPayload(ObservationPayload):
    """The message's own source constraints: forward origin, expiry and
    view-once flags as reported, shared-object refs. Flags are source
    constraints; they authorize no durable media capture beyond policy."""

    forward_origin: str | None = None
    expires_in_ms: int | None = None
    view_once: bool | None = None
    shared_refs: tuple[str, ...] = ()
    kind: str = field(default="message_metadata", init=False)

    def validate(self, operation: Operation) -> None:
        if operation == "create" and not (
            self.forward_origin is not None or self.expires_in_ms is not None
            or self.view_once is not None or self.shared_refs
        ):
            raise ValueError("metadata create must carry at least one field")

    def to_dict(self) -> dict[str, Any]:
        return {"forward_origin": self.forward_origin,
                "expires_in_ms": self.expires_in_ms,
                "view_once": self.view_once,
                "shared_refs": list(self.shared_refs)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MessageMetadataPayload:
        return cls(forward_origin=d.get("forward_origin"),
                   expires_in_ms=d.get("expires_in_ms"),
                   view_once=d.get("view_once"),
                   shared_refs=tuple(d.get("shared_refs") or ()))


@dataclass(frozen=True)
class PollPayload(ObservationPayload):
    """Keep option refs stable across relabeling so votes survive revisions. A voter revision
    replaces the full selection. An empty tuple withdraws the vote and None is invalid. Counts
    never synthesize voters, and a multi-select total is not a unique-person count.
    """

    question: str | None = None
    options: tuple[tuple[str, str], ...] = ()
    multi_select: bool | None = None
    anonymous: bool | None = None
    state: str = ""  # "" | "open" | "closed" | "withdrawn"
    close_ms: int | None = None
    parent_ref: str = ""
    voter_ref: str = ""
    option_ref: str = ""
    selected: tuple[str, ...] | None = None
    option_counts: tuple[tuple[str, int], ...] = ()
    voter_count: int | None = None
    voters: tuple[tuple[str, tuple[str, ...]], ...] | None = None
    kind: str = field(default="poll", init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "options", tuple(self.options))
        object.__setattr__(self, "option_counts",
                         _pairs(dict(self.option_counts)))
        if self.selected is not None:
            object.__setattr__(self, "selected", tuple(dict.fromkeys(self.selected)))
        if self.voters is not None:
            object.__setattr__(
                self, "voters",
                tuple((str(v), tuple(dict.fromkeys(o))) for v, o in dict(self.voters).items()))

    def validate(self, operation: Operation) -> None:
        if operation == "create" and not self.options:
            raise ValueError("poll create requires options")
        if operation in ("add", "remove") and not (
            self.voter_ref and self.option_ref
        ):
            raise ValueError("poll delta requires voter_ref and option_ref")
        if operation == "revise" and self.voter_ref and self.selected is None:
            raise ValueError("voter revise requires selected ([] = withdrawn)")
        if operation == "revise" and self.voter_ref and (
            self.question is not None or self.options or self.state
        ):
            raise ValueError("voter revise cannot carry definition fields")
        if operation == "snapshot" and not (
            self.option_counts or self.voter_count is not None
            or self.voters is not None
        ):
            raise ValueError("poll snapshot requires counts or a voter set")
        if self.state and self.state not in ("open", "closed", "withdrawn"):
            raise ValueError(f"unknown poll state {self.state!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "options": [{"ref": r, "label": lbl} for r, lbl in self.options],
            "multi_select": self.multi_select, "anonymous": self.anonymous,
            "state": self.state, "close_ms": self.close_ms,
            "parent_ref": self.parent_ref,
            "voter_ref": self.voter_ref, "option_ref": self.option_ref,
            "selected": (None if self.selected is None
                         else list(self.selected)),
            "option_counts": _pairs_to_dict(self.option_counts),
            "voter_count": self.voter_count,
            "voters": (None if self.voters is None
                       else {v: list(o) for v, o in self.voters}),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PollPayload:
        voters = d.get("voters")
        selected = d.get("selected")
        return cls(
            question=d.get("question"),
            options=tuple((str(o["ref"]), str(o.get("label") or ""))
                          for o in d.get("options") or ()),
            multi_select=d.get("multi_select"), anonymous=d.get("anonymous"),
            state=str(d.get("state") or ""), close_ms=d.get("close_ms"),
            parent_ref=str(d.get("parent_ref") or ""),
            voter_ref=str(d.get("voter_ref") or ""),
            option_ref=str(d.get("option_ref") or ""),
            selected=None if selected is None else tuple(selected),
            option_counts=_pairs(d.get("option_counts")),
            voter_count=d.get("voter_count"),
            voters=(None if voters is None else tuple(
                (str(v), tuple(o for o in opts))
                for v, opts in voters.items())),
        )


@dataclass(frozen=True)
class RoomPayload(ObservationPayload):
    """Changed typed room/thread fields. `fields` carries only what the source
    reported changed — an absent field is unchanged; a field explicitly nulled
    is cleared. A snapshot replaces its covered field set only."""

    fields: dict[str, Any] = field(default_factory=dict)
    kind: str = field(default="room", init=False)

    def validate(self, operation: Operation) -> None:
        if operation in ("create", "revise", "snapshot") and not self.fields:
            raise ValueError(f"room {operation} requires fields")

    def to_dict(self) -> dict[str, Any]:
        return {"fields": dict(self.fields)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RoomPayload:
        return cls(fields=dict(d.get("fields") or {}))


@dataclass(frozen=True)
class MembershipEntry:
    subject: str
    role: str = ""
    state: str = "member"  # member | left | invited | banned | unknown

    def to_dict(self) -> dict[str, Any]:
        return {"subject": self.subject, "role": self.role,
                "state": self.state}


@dataclass(frozen=True)
class MembershipPayload(ObservationPayload):
    """Treat each membership collection separately because a guild snapshot cannot establish
    channel membership. Subsets need their own collection.
    """

    role: str = ""
    state: str = ""
    members: tuple[MembershipEntry, ...] = ()
    covered: str = ""
    kind: str = field(default="membership", init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "members",
            tuple(m if isinstance(m, MembershipEntry)
                  else MembershipEntry(**m) for m in self.members))

    def validate(self, operation: Operation) -> None:
        if operation == "snapshot" and not self.covered:
            raise ValueError("member snapshot requires covered scope")
        if operation in ("add", "remove", "revise") and self.members:
            raise ValueError("member delta carries no member set")

    def to_dict(self) -> dict[str, Any]:
        return {"role": self.role, "state": self.state,
                "covered": self.covered,
                "members": [m.to_dict() for m in self.members]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MembershipPayload:
        return cls(
            role=str(d.get("role") or ""), state=str(d.get("state") or ""),
            covered=str(d.get("covered") or ""),
            members=tuple(
                MembershipEntry(subject=str(m["subject"]),
                                role=str(m.get("role") or ""),
                                state=str(m.get("state") or "member"))
                for m in d.get("members") or ()))


@dataclass(frozen=True)
class PinPayload(ObservationPayload):
    """The room's pin set (object_ref is the set's scope). add/remove carry
    `message` — the pinned/unpinned target as the platform addresses it.
    snapshot carries the pin set the source reports in its covered scope."""

    message: EditTarget | None = None
    pins: tuple[EditTarget, ...] = ()
    kind: str = field(default="pin", init=False)

    def validate(self, operation: Operation) -> None:
        if operation in ("add", "remove") and self.message is None:
            raise ValueError("pin delta requires message")
        if operation == "snapshot" and self.message is not None:
            raise ValueError("pin snapshot carries pins, not message")

    def to_dict(self) -> dict[str, Any]:
        return {"message": _target_dict(self.message),
                "pins": [_target_dict(p) for p in self.pins]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PinPayload:
        return cls(message=_target_of(d.get("message")),
                   pins=tuple(t for t in (
                       _target_of(p) for p in d.get("pins") or ())
                       if t is not None))


@dataclass(frozen=True)
class ArtifactPayload(ObservationPayload):
    """Metadata implies neither custody nor perception. A thumbnail is only a preview."""

    artifact_kind: str = ""  # post | reel | file | contact | location | ...
    metadata: dict[str, Any] = field(default_factory=dict)
    custody: str = "declared"
    perception_ref: str = ""
    preview: bool = False
    kind: str = field(default="artifact", init=False)

    def validate(self, operation: Operation) -> None:
        if not self.artifact_kind:
            raise ValueError("artifact requires artifact_kind")
        if self.custody not in ("declared", "held", "unavailable"):
            raise ValueError(f"unknown custody {self.custody!r}")

    def to_dict(self) -> dict[str, Any]:
        return {"artifact_kind": self.artifact_kind,
                "metadata": dict(self.metadata), "custody": self.custody,
                "perception_ref": self.perception_ref,
                "preview": self.preview}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ArtifactPayload:
        return cls(artifact_kind=str(d.get("artifact_kind") or ""),
                   metadata=dict(d.get("metadata") or {}),
                   custody=str(d.get("custody") or "declared"),
                   perception_ref=str(d.get("perception_ref") or ""),
                   preview=bool(d.get("preview")))


PAYLOAD_TYPES: dict[str, type[ObservationPayload]] = {
    "reaction": ReactionPayload,
    "message_metadata": MessageMetadataPayload,
    "poll": PollPayload,
    "room": RoomPayload,
    "membership": MembershipPayload,
    "pin": PinPayload,
    "artifact": ArtifactPayload,
    "offer": OfferPayload,
}


def payload_from_dict(kind: str, d: dict[str, Any]) -> ObservationPayload:
    try:
        cls = PAYLOAD_TYPES[kind]
    except KeyError:
        raise ValueError(f"unknown observation kind {kind!r}") from None
    return cls.from_dict(d)


@dataclass(frozen=True)
class Observation:
    """Preserve the source target independently of the acting account and subject. None means
    the source named no target."""

    object_kind: ObjectKind
    scope: SourceScope
    object_ref: str
    operation: Operation
    payload: ObservationPayload
    target: EditTarget | None = None
    target_author_id: str = ""
    subject_ref: str = ""
    actor_id: str = ""
    actor_status: ActorStatus = "not_supplied"
    occurred_ms: int | None = None
    received_ms: int = 0
    time_quality: TimeQuality = "unknown"
    source_revision: str | None = None
    source_position: int | None = None
    revision_scope: str = ""
    coverage: Coverage = field(default_factory=Coverage)
    by_bot: bool = False  # as `NormalizedMessage.by_bot`: recorded, and wakes nobody

    def __post_init__(self) -> None:
        if self.object_kind not in OBJECT_KINDS:
            raise ValueError(f"unknown object_kind {self.object_kind!r}")
        if self.operation not in KIND_OPERATIONS[self.object_kind]:
            raise ValueError(
                f"operation {self.operation!r} invalid for {self.object_kind}")
        if self.actor_status not in ACTOR_STATUSES:
            raise ValueError(f"unknown actor_status {self.actor_status!r}")
        if self.time_quality not in ("upstream", "bridge_local", "unknown"):
            raise ValueError(f"unknown time_quality {self.time_quality!r}")
        if not self.object_ref:
            raise ValueError("object_ref is required")
        if self.actor_status == "known" and not self.actor_id:
            raise ValueError("actor_status known requires actor_id")
        if self.actor_id and self.actor_status == "not_applicable":
            raise ValueError("actor_id contradicts actor_status not_applicable")
        if self.occurred_ms is None and self.time_quality == "upstream":
            raise ValueError("upstream time_quality requires occurred_ms")
        if self.source_position is not None and not self.revision_scope:
            raise ValueError("source_position requires revision_scope")
        self.payload.validate(self.operation)
