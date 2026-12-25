"""Domain contracts for capability-declared mutative social acts."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal, Protocol, runtime_checkable

#: Destination act guarantee vocabulary matching `nora.memory.domain.acts.Guarantee`.
ActGuarantee = Literal["idempotent_effect", "read_back", "unknown"]

#: Code-verified classification of a mutative social target.
TargetProvenance = Literal["unit_member", "user_explicit", "untrusted_external"]

#: What the write bridge knows of one act by its id. `uncertain` ended without the platform's
#: answer; `unknown` may still be on its way to the bridge.
ActProgress = Literal["in_flight", "done", "not_done", "uncertain", "unknown"]

#: Whether an account may act; `unavailable` when nobody could say.
HaltState = Literal["clear", "halted", "unavailable"]

#: Occasions recognised by social action permit checks.
ActionOccasion = Literal["called", "proactive", "reflection", "subagent", "public_summons"]


class WriteCap(StrEnum):
    """Supported social action verbs: engagement, relationship and publication."""

    LIKE = "like"
    UNLIKE = "unlike"
    SAVE = "save"
    UNSAVE = "unsave"
    FOLLOW = "follow"
    UNFOLLOW = "unfollow"
    APPROVE_REQUEST = "approve_request"
    REJECT_REQUEST = "reject_request"
    #: Authorised account-scoped read hosted on `social_relation`; never an act.
    LIST_REQUESTS = "list_requests"
    #: A top-level comment on a post or reel.
    COMMENT = "comment"


TIER1_CAPS: frozenset[WriteCap] = frozenset(
    {WriteCap.LIKE, WriteCap.UNLIKE, WriteCap.SAVE, WriteCap.UNSAVE}
)
TIER2_MUTATIVE_CAPS: frozenset[WriteCap] = frozenset(
    {
        WriteCap.FOLLOW,
        WriteCap.UNFOLLOW,
        WriteCap.APPROVE_REQUEST,
        WriteCap.REJECT_REQUEST,
    }
)
TIER2_CAPS: frozenset[WriteCap] = TIER2_MUTATIVE_CAPS | frozenset({WriteCap.LIST_REQUESTS})
TIER3_CAPS: frozenset[WriteCap] = frozenset({WriteCap.COMMENT})
MUTATIVE_CAPS: frozenset[WriteCap] = TIER1_CAPS | TIER2_MUTATIVE_CAPS | TIER3_CAPS
#: Whom she may act on by herself: the unit's listed members with social reading on.
ProactiveAudience = Literal["members"]
#: What a story takes; only a post can be saved.
STORY_CAPS: frozenset[WriteCap] = frozenset({WriteCap.LIKE, WriteCap.UNLIKE})
#: A story frame as Instagram writes its id, `<media id>_<owner's account id>`.
STORY_ID_RE = re.compile(r"[1-9][0-9]{0,19}_[1-9][0-9]{0,18}")


class ActionFailureKind(StrEnum):
    """Typed failure classification returned by a social action adapter."""

    #: Checkpoint, challenge or 429 pushback activating durable account-wide halt.
    HALT = "halt"
    RATE_LIMITED = "rate_limited"
    NOT_FOUND = "not_found"
    UNSUPPORTED = "unsupported"
    REFUSED = "refused"
    #: Timeout with unknown destination state; never blindly retried.
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"


#: Upstream answers that mean the platform is pushing back and the account must stop writing.
HALT_CODES: frozenset[str] = frozenset({
    "checkpoint", "challenge", "needs_human", "login_required", "writes_blocked", "http_429",
})

#: A refusal made before the platform was asked, so the act certainly did not happen.
REFUSAL_CODES: frozenset[str] = frozenset({
    "unauthorized", "bad_json", "bad_body", "missing_fields", "invalid_account",
    "invalid_params", "verb_not_allowed", "invalid_target", "missing_token", "missing_secret",
    "expired", "binding_mismatch", "bad_signature", "replayed_nonce", "refused", "invalid_text",
})

#: The closed vocabulary that may be logged, stored or shown. Other text never leaves a bridge.
ACTION_CODES: frozenset[str] = HALT_CODES | REFUSAL_CODES | frozenset({
    "account_halted", "halt_store_unreadable", "rate_limited", "not_found", "unsupported",
    "unavailable", "unreachable", "nonce_store_unavailable", "timeout", "uncertain",
    "auth_failed",
})


def closed_code(code: object, default: str = "unavailable") -> str:
    """Map bridge or platform text onto the closed vocabulary."""
    return code if isinstance(code, str) and code in ACTION_CODES else default


@dataclass(frozen=True, slots=True)
class RateLimit:
    """Hard per-account, per-verb rate and spacing bounds."""

    max_calls: int
    window_seconds: float
    min_spacing_seconds: float = 0.0
    jitter_seconds: float = 0.0
    #: The ceiling over any 24 hours; None leaves the window as the only one.
    max_per_day: int | None = None

    def __post_init__(self) -> None:
        if self.max_calls < 1 or self.window_seconds <= 0:
            raise ValueError("rate limit requires positive max_calls and window_seconds")
        if self.max_per_day is not None and self.max_per_day < 1:
            raise ValueError("a daily ceiling must be positive")
        if self.min_spacing_seconds < 0 or self.jitter_seconds < 0:
            raise ValueError("spacing and jitter must be non-negative")


#: Instagram accepts no idempotency key. A like and a follow leave a state to read back; a comment
#: whose answer was lost is never told apart from one that was not posted.
INSTAGRAM_ACT_GUARANTEES: MappingProxyType[WriteCap, ActGuarantee] = MappingProxyType({
    WriteCap.LIKE: "read_back",
    WriteCap.UNLIKE: "read_back",
    WriteCap.SAVE: "unknown",
    WriteCap.UNSAVE: "unknown",
    WriteCap.FOLLOW: "read_back",
    WriteCap.UNFOLLOW: "read_back",
    WriteCap.APPROVE_REQUEST: "unknown",
    WriteCap.REJECT_REQUEST: "unknown",
    WriteCap.COMMENT: "unknown",
})
INSTAGRAM_WRITE_CAPS: frozenset[WriteCap] = frozenset(WriteCap)

#: The longest wait, spacing plus jitter, and the call behind it stay below the adapter's 30 s.
INSTAGRAM_RATE_LIMITS: MappingProxyType[WriteCap, RateLimit] = MappingProxyType({
    **dict.fromkeys(
        sorted(TIER1_CAPS),
        RateLimit(10, 3600.0, min_spacing_seconds=10.0, jitter_seconds=4.0, max_per_day=30)),
    **dict.fromkeys(
        (WriteCap.FOLLOW, WriteCap.UNFOLLOW),
        RateLimit(5, 3600.0, min_spacing_seconds=15.0, jitter_seconds=5.0)),
    **dict.fromkeys(
        (WriteCap.APPROVE_REQUEST, WriteCap.REJECT_REQUEST),
        RateLimit(10, 3600.0, min_spacing_seconds=5.0, jitter_seconds=3.0)),
    WriteCap.COMMENT: RateLimit(
        2, 3600.0, min_spacing_seconds=15.0, jitter_seconds=5.0, max_per_day=5),
})


@dataclass(frozen=True, slots=True)
class ActionAuthority:
    """Exact 5-tuple authority binding caller, account, network, verb and target."""

    caller: str
    account: str
    network: str
    verb: WriteCap
    canonical_target_id: str
    occasion: ActionOccasion = "called"
    confirmation_id: str | None = None
    #: What her own records call the target; the canonical id is never shown to a model.
    target_label: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if (
            not self.caller
            or not self.account
            or not self.network
            or not self.canonical_target_id
        ):
            raise ValueError("action authority requires caller, account, network and target")
        if self.confirmation_id is not None and not self.confirmation_id.strip():
            raise ValueError("confirmation_id must be non-empty when present")

    def matches(
        self,
        *,
        caller: str,
        account: str,
        network: str,
        verb: WriteCap,
        canonical_target_id: str,
    ) -> bool:
        """Exact 5-tuple match preventing verb or target substitution."""
        return (
            self.caller == caller
            and self.account == account
            and self.network == network
            and self.verb is verb
            and self.canonical_target_id == canonical_target_id
        )

    def deterministic_event_id(self, *, pass_id: str) -> str:
        """Stable identity of this verb on this target in one pass. The confirmation is left
        out: confirming an act already started in the pass must not start it again."""
        payload = json.dumps(
            (
                self.network,
                self.account,
                self.verb.value,
                self.canonical_target_id,
                self.caller,
                self.occasion,
                pass_id,
            ),
            separators=(",", ":"),
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
        return f"social-act:{digest}"


@dataclass(frozen=True, slots=True)
class ActionToken:
    """Short-lived, HMAC-signed, non-replayable per-action authorisation envelope."""

    account: str
    network: str
    verb: str
    canonical_target_id: str
    occasion: str
    act_id: str
    expires_at: int
    nonce: str
    signature: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "account": self.account,
            "network": self.network,
            "verb": self.verb,
            "canonical_target_id": self.canonical_target_id,
            "occasion": self.occasion,
            "act_id": self.act_id,
            "expires_at": self.expires_at,
            "nonce": self.nonce,
            "signature": self.signature,
        }

    @classmethod
    def from_dict(cls, raw: object) -> ActionToken | None:
        if not isinstance(raw, Mapping):
            return None
        strings = (
            "account",
            "network",
            "verb",
            "canonical_target_id",
            "occasion",
            "act_id",
            "nonce",
            "signature",
        )
        for key in strings:
            val = raw.get(key)
            if not isinstance(val, str) or not val:
                return None
        expires_at = raw.get("expires_at")
        if isinstance(expires_at, bool) or not isinstance(expires_at, int) or expires_at <= 0:
            return None
        return cls(
            account=raw["account"],
            network=raw["network"],
            verb=raw["verb"],
            canonical_target_id=raw["canonical_target_id"],
            occasion=raw["occasion"],
            act_id=raw["act_id"],
            expires_at=expires_at,
            nonce=raw["nonce"],
            signature=raw["signature"],
        )


def _canonical_token_payload(
    *,
    account: str,
    network: str,
    verb: str,
    canonical_target_id: str,
    occasion: str,
    act_id: str,
    expires_at: int,
    nonce: str,
    text: str = "",
) -> bytes:
    # A publication's token is good for its exact words alone.
    words = (hashlib.sha256(text.encode("utf-8")).hexdigest(),) if text else ()
    return json.dumps(
        (account, network, verb, canonical_target_id, occasion, act_id, expires_at, nonce, *words),
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")


def sign_action_token(
    *,
    secret: bytes,
    account: str,
    network: str,
    verb: str,
    canonical_target_id: str,
    occasion: str,
    act_id: str,
    expires_at: int,
    nonce: str | None = None,
    text: str = "",
) -> ActionToken:
    """Mint an HMAC-SHA256-signed, non-replayable per-action authorisation envelope."""
    if not secret:
        raise ValueError("action token signing requires a non-empty secret")
    if expires_at <= 0:
        raise ValueError("expires_at must be a positive epoch timestamp")
    chosen_nonce = nonce if nonce is not None else secrets.token_hex(16)
    if not chosen_nonce:
        raise ValueError("nonce must be non-empty")
    payload = _canonical_token_payload(
        account=account,
        network=network,
        verb=verb,
        canonical_target_id=canonical_target_id,
        occasion=occasion,
        act_id=act_id,
        expires_at=expires_at,
        nonce=chosen_nonce,
        text=text,
    )
    signature = hmac.new(secret, payload, hashlib.sha256).hexdigest()
    return ActionToken(
        account=account,
        network=network,
        verb=verb,
        canonical_target_id=canonical_target_id,
        occasion=occasion,
        act_id=act_id,
        expires_at=expires_at,
        nonce=chosen_nonce,
        signature=signature,
    )


def verify_action_token(
    token: ActionToken,
    *,
    secret: bytes,
    now_s: int,
    expected_account: str,
    expected_network: str,
    expected_verb: str,
    expected_target_id: str,
    expected_occasion: str,
    expected_act_id: str,
    expected_text: str = "",
    seen_nonces: MutableMapping[str, int] | None = None,
) -> tuple[bool, str]:
    """Independently verify signature, expiry, nonce replay and exact tuple binding."""
    if not secret:
        return False, "missing_secret"
    if token.expires_at <= now_s:
        return False, "expired"
    if (
        token.account != expected_account
        or token.network != expected_network
        or token.verb != expected_verb
        or token.canonical_target_id != expected_target_id
        or token.occasion != expected_occasion
        or token.act_id != expected_act_id
    ):
        return False, "binding_mismatch"
    expected_sig = hmac.new(
        secret,
        _canonical_token_payload(
            account=token.account,
            network=token.network,
            verb=token.verb,
            canonical_target_id=token.canonical_target_id,
            occasion=token.occasion,
            act_id=token.act_id,
            expires_at=token.expires_at,
            nonce=token.nonce,
            text=expected_text,
        ),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(token.signature, expected_sig):
        return False, "bad_signature"
    if seen_nonces is not None:
        expired = [k for k, exp in seen_nonces.items() if exp <= now_s]
        for k in expired:
            del seen_nonces[k]
        if token.nonce in seen_nonces:
            return False, "replayed_nonce"
        seen_nonces[token.nonce] = token.expires_at
    return True, "ok"


@dataclass(frozen=True, slots=True)
class ActionOutcome:
    """Adapter result for one mutative social action call."""

    ok: bool
    failure: ActionFailureKind | None = None
    detail: str = ""
    state_verified: bool | None = None

    def __post_init__(self) -> None:
        if self.ok and self.failure is not None:
            raise ValueError("successful action outcome cannot carry a failure kind")
        if not self.ok and self.failure is None:
            raise ValueError("failed action outcome requires a failure kind")


@dataclass(frozen=True, slots=True)
class PendingFollowRequest:
    """One pending requester's handle; never their display name or platform id."""

    username: str


@dataclass(frozen=True, slots=True)
class RequestsReadResult:
    """Three-state result for the account-scoped `list_requests` read."""

    status: Literal["ok", "nothing_found", "unavailable"]
    requests: tuple[PendingFollowRequest, ...] = ()
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ResolvedSocialItem:
    """One member's recorded post, reel or story, as the social stream's record names it."""

    network: str
    canonical_target_id: str
    author_person_id: str
    #: When a story ends; None for what stays.
    expires_at: datetime | None = None


@runtime_checkable
class RecordedSocialItems(Protocol):
    """Resolve a graph item to a post, reel or story this unit recorded and may still read. Hidden,
    gone, opted-out and other units' items answer None; an ended story answers with its end."""

    async def recorded_item(
        self, *, graph_id: str, unit: str,
    ) -> ResolvedSocialItem | None: ...


@dataclass(frozen=True, slots=True)
class PublicWords:
    """What the public occasion made of one post: the words to post, or why there are none.
    `silent` is Nora's own choice; `unwritten` is a post or a turn that failed."""

    text: str = ""
    missing: Literal["silent", "unwritten"] | None = None

    def __post_init__(self) -> None:
        if bool(self.text) is (self.missing is not None):
            raise ValueError("public words are either there or missing for a reason")


#: Writes a comment of Nora's own. It is told the post's code and nothing else, so nothing the unit
#: knows can reach the words.
PublicWriter = Callable[[str], Awaitable[PublicWords]]


@runtime_checkable
class SocialActionAdapter(Protocol):
    """Capability-declared mutative social adapter behind an isolated write boundary."""

    network: str
    account: str
    write_caps: frozenset[WriteCap]
    guarantees: Mapping[WriteCap, ActGuarantee]
    rate_limits: Mapping[WriteCap, RateLimit]

    async def execute(
        self,
        *,
        verb: WriteCap,
        canonical_target_id: str,
        token: ActionToken,
        idempotency_key: str | None = None,
        words: str = "",
    ) -> ActionOutcome:
        """`words` is what a publication says, and empty for every other verb."""
        ...

    async def verify_state(
        self, *, verb: WriteCap, canonical_target_id: str
    ) -> bool | None: ...

    async def act_progress(self, *, act_id: str) -> ActProgress:
        """What became of an act whose answer was lost; `unknown` when that cannot be read."""
        ...

    async def list_requests(self, *, limit: int = 20) -> RequestsReadResult: ...

    async def halt_state(self) -> HaltState: ...


__all__ = [
    "ACTION_CODES",
    "HALT_CODES",
    "INSTAGRAM_ACT_GUARANTEES",
    "INSTAGRAM_RATE_LIMITS",
    "INSTAGRAM_WRITE_CAPS",
    "MUTATIVE_CAPS",
    "REFUSAL_CODES",
    "STORY_CAPS",
    "STORY_ID_RE",
    "TIER1_CAPS",
    "TIER2_CAPS",
    "TIER2_MUTATIVE_CAPS",
    "TIER3_CAPS",
    "ActGuarantee",
    "ActProgress",
    "ActionAuthority",
    "ActionFailureKind",
    "ActionOccasion",
    "ActionOutcome",
    "ActionToken",
    "HaltState",
    "PendingFollowRequest",
    "ProactiveAudience",
    "PublicWords",
    "PublicWriter",
    "RateLimit",
    "RecordedSocialItems",
    "RequestsReadResult",
    "ResolvedSocialItem",
    "SocialActionAdapter",
    "TargetProvenance",
    "WriteCap",
    "closed_code",
    "sign_action_token",
    "verify_action_token",
]
