"""Turn facts, resolved targets and link rules for social actions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from nora.domain.instagram_links import instagram_handle_in, instagram_post_code
from nora.domain.social_actions import (
    ActionOccasion,
    PendingFollowRequest,
    TargetProvenance,
)

ActionStatus = Literal["ok", "nothing_found", "ambiguous", "refused", "unavailable"]

_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)
_AT_HANDLE_RE = re.compile(r"(?<![A-Za-z0-9._])@([A-Za-z0-9._]{1,30})(?![A-Za-z0-9._])")
#: What follows it is what somebody else wrote.
_FORWARDED = "[forwarded message]"
#: A shared post or file as the line shows it. Its caption is somebody else's words.
_PLACEHOLDER_RE = re.compile(r"\[[^\]]*\]?")
_TRAILING = ".,;:!?)'\""


@dataclass(frozen=True, slots=True)
class TurnActionContext:
    """Verified turn-scoped context supplied by code, never by model output."""

    caller_id: str
    unit_id: str | None
    room_id: str
    occasion: ActionOccasion
    #: The engagement pass, or the triggering message when no pass is open. Empty is unknown.
    pass_id: str
    user_message_text: str = ""
    #: The caller's own earlier messages that this turn was shown, for «like it» after a link.
    earlier_texts: tuple[str, ...] = ()
    #: The message mentions somebody besides Nora, so it may be addressed to them.
    mentions_others: bool = False
    #: The platform says the message mentions Nora's own account.
    mentions_nora: bool = False
    #: The room's platform; an act records its room only when it is known.
    platform: str | None = None


@dataclass(frozen=True, slots=True)
class SocialActionResult:
    """Normalized execution result mapped to three-state tool responses."""

    status: ActionStatus
    reason: str
    network: str = ""
    verb: str = ""
    act_id: str | None = None
    verdict: str | None = None
    requests: tuple[PendingFollowRequest, ...] = ()
    #: Set only with `confirmation_required`: the code, and the exact words to ask for.
    confirmation_id: str | None = None
    confirmation_words: str | None = None
    #: What a publication said.
    words: str | None = None


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    """Resolved canonical target paired with its code-verified provenance."""

    canonical_target_id: str
    provenance: TargetProvenance
    author_person_id: str | None = None
    #: What her own records may call the target. Never a platform account id.
    label: str = ""
    is_recorded_item: bool = False
    #: The casefolded handle or room names by which a command may name this target.
    handle: str | None = None
    names: frozenset[str] = frozenset()


def extract_instagram_post_codes(text: str) -> frozenset[str]:
    """Every canonical post or reel shortcode the caller's own words link."""
    own = _PLACEHOLDER_RE.sub(" ", text.partition(_FORWARDED)[0])
    links = (match.rstrip(_TRAILING) for match in _URL_RE.findall(own))
    return frozenset(code for link in links if (code := instagram_post_code(link)))


def extract_instagram_handles(text: str) -> frozenset[str]:
    """Every handle the caller's own message names, as @handle or a profile link."""
    named = [f"@{handle}".rstrip(".") for handle in _AT_HANDLE_RE.findall(text or "")]
    named += [match.rstrip(_TRAILING) for match in _URL_RE.findall(text or "")]
    return frozenset(handle for name in named if (handle := instagram_handle_in(name)))


__all__ = [
    "ActionStatus",
    "ResolvedTarget",
    "SocialActionResult",
    "TurnActionContext",
    "extract_instagram_handles",
    "extract_instagram_post_codes",
]
