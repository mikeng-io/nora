"""Pure policy helpers for social action authority matching, link parsing and provenance."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal
from urllib.parse import urlsplit

from nora.domain.instagram_links import is_handle, parse_link
from nora.domain.social_actions import (
    TIER1_CAPS,
    ActionAuthority,
    ActionOccasion,
    PendingFollowRequest,
    ResolvedSocialItem,
    TargetProvenance,
    WriteCap,
)

ActionStatus = Literal["ok", "nothing_found", "ambiguous", "refused", "unavailable"]

_SHORTENER_AND_REDIRECT_HOSTS: frozenset[str] = frozenset(
    {
        "bit.ly",
        "buff.ly",
        "goo.gl",
        "ig.me",
        "instagr.am",
        "is.gd",
        "l.instagram.com",
        "linktr.ee",
        "ow.ly",
        "rb.gy",
        "t.co",
        "tinyurl.com",
    }
)
_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)
_AT_HANDLE_RE = re.compile(r"(?<![A-Za-z0-9._])@([A-Za-z0-9._]{1,30})(?![A-Za-z0-9._])")

_VERB_PATTERNS: MappingProxyType[WriteCap, re.Pattern[str]] = MappingProxyType(
    {
        WriteCap.UNLIKE: re.compile(r"\bunlike\b", re.IGNORECASE),
        WriteCap.LIKE: re.compile(
            r"(?<!\blook\s)(?<!\blooks\s)(?<!\bis\s)(?<!\bare\s)"
            r"(?<!\bwas\s)(?<!\bwere\s)(?<!\bsomething\s)(?<!\bjust\s)\blike\b(?!\s*\?)",
            re.IGNORECASE,
        ),
        WriteCap.UNSAVE: re.compile(r"\bunsave\b", re.IGNORECASE),
        WriteCap.SAVE: re.compile(r"\bsave\b", re.IGNORECASE),
        WriteCap.UNFOLLOW: re.compile(r"\bunfollow\b", re.IGNORECASE),
        WriteCap.FOLLOW: re.compile(r"\bfollow\b(?!\s+requests?\b)", re.IGNORECASE),
        WriteCap.APPROVE_REQUEST: re.compile(
            r"\b(?:approve|accept)\b(?:\s+(?:the\s+|their\s+|this\s+|that\s+)?(?:follow\s+)?request)?",
            re.IGNORECASE,
        ),
        WriteCap.REJECT_REQUEST: re.compile(
            r"\b(?:reject|decline|deny)\b(?:\s+(?:the\s+|their\s+|this\s+|that\s+)?(?:follow\s+)?request)?",
            re.IGNORECASE,
        ),
    }
)


@dataclass(frozen=True, slots=True)
class TurnActionContext:
    """Verified turn-scoped context supplied by code, never by model output."""

    caller_id: str
    unit_id: str | None
    room_id: str
    occasion: ActionOccasion
    pass_id: str
    user_message_text: str = ""
    unit_members: frozenset[str] = frozenset()
    authorized_actions: tuple[ActionAuthority, ...] = ()
    confirmations: tuple[ActionAuthority, ...] = ()
    known_items: Mapping[str, ResolvedSocialItem] = field(
        default_factory=lambda: MappingProxyType({})
    )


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
    needs_confirmation: bool = False


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    """Resolved canonical target paired with its code-verified provenance."""

    canonical_target_id: str
    provenance: TargetProvenance
    author_person_id: str | None = None
    is_recorded_item: bool = False
    match_tokens: tuple[str, ...] = ()


def is_shortened_or_redirect(url: str) -> bool:
    """Reject known shortener/redirect hosts and redirect-carrying query strings."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return True
    host = (parts.hostname or "").lower()
    if host in _SHORTENER_AND_REDIRECT_HOSTS:
        return True
    return bool(
        parts.query
        and any(
            key in parts.query.lower() for key in ("u=", "url=", "redirect=", "next=", "target=")
        )
    )


def extract_instagram_post_codes(text: str) -> frozenset[str]:
    """Extract canonical Instagram post/reel shortcodes from the user's own message."""
    codes: set[str] = set()
    for match in _URL_RE.findall(text or ""):
        cleaned = match.rstrip(".,;:!?)'\"")
        if is_shortened_or_redirect(cleaned):
            continue
        parsed = parse_link(cleaned)
        if parsed is not None and parsed.kind in ("post", "reel"):
            codes.add(parsed.key)
    return frozenset(codes)


def extract_instagram_handles(text: str) -> frozenset[str]:
    """Extract canonical Instagram handles from the user's own message."""
    handles: set[str] = set()
    for handle in _AT_HANDLE_RE.findall(text or ""):
        if is_handle(handle):
            handles.add(handle.casefold())
    for match in _URL_RE.findall(text or ""):
        cleaned = match.rstrip(".,;:!?)'\"")
        if is_shortened_or_redirect(cleaned):
            continue
        parsed = parse_link(cleaned)
        if parsed is not None and parsed.kind == "profile":
            handles.add(parsed.key.casefold())
    return frozenset(handles)


def match_authority(
    candidates: tuple[ActionAuthority, ...],
    *,
    caller: str,
    account: str,
    network: str,
    verb: WriteCap,
    canonical_target_id: str,
    confirmation_id: str | None,
    require_confirmation_id: bool,
) -> ActionAuthority | None:
    """Find an exact 5-tuple authority match among pre-authorised or confirmed tuples."""
    for item in candidates:
        if not item.matches(
            caller=caller,
            account=account,
            network=network,
            verb=verb,
            canonical_target_id=canonical_target_id,
        ):
            continue
        if require_confirmation_id and not item.confirmation_id:
            continue
        if confirmation_id and item.confirmation_id != confirmation_id:
            continue
        return item
    return None


def derive_message_authority(
    *,
    message_text: str,
    caller: str,
    account: str,
    network: str,
    verb: WriteCap,
    target: ResolvedTarget,
) -> ActionAuthority | None:
    """Establish unambiguous exact 5-tuple authority strictly from the human's own message."""
    if not message_text.strip():
        return None
    detected_verbs = [
        cap for cap, pattern in _VERB_PATTERNS.items() if pattern.search(message_text)
    ]
    if detected_verbs != [verb]:
        return None
    if verb in TIER1_CAPS:
        codes = extract_instagram_post_codes(message_text)
        target_code = target.canonical_target_id.removeprefix("post:")
        if codes and codes != frozenset({target_code}):
            return None
        if not codes and not any(
            tok and tok.casefold() in message_text.casefold() for tok in target.match_tokens
        ):
            return None
    else:
        handles = extract_instagram_handles(message_text)
        target_tokens = {t.casefold() for t in target.match_tokens if t}
        if handles and not (handles <= target_tokens):
            return None
        if not handles and not any(
            re.search(rf"\b{re.escape(tok)}\b", message_text, re.IGNORECASE)
            for tok in target.match_tokens
            if tok
        ):
            return None
    return ActionAuthority(
        caller=caller,
        account=account,
        network=network,
        verb=verb,
        canonical_target_id=target.canonical_target_id,
        occasion="called",
    )


__all__ = [
    "ActionStatus",
    "ResolvedTarget",
    "SocialActionResult",
    "TurnActionContext",
    "derive_message_authority",
    "extract_instagram_handles",
    "extract_instagram_post_codes",
    "is_shortened_or_redirect",
    "match_authority",
]
