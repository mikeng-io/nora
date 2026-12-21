"""Route social reads by platform and operation so backend selection and availability remain
independent of model judgment.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Literal

from ...domain.ports import (
    InstagramAccountLookup,
    SocialItemProvider,
    SocialProvider,
    SocialSubjectIndex,
)
from .readings import READS_WITH_READINGS, TurnLook
from .results import (
    AMBIGUOUS,
    NO_ACCOUNT,
    NO_SUCH_HANDLE,
    REFUSED,
    UNAVAILABLE,
    not_set_up,
)

log = logging.getLogger("nora.social.router")

#: Check bridge routes first and never fall through to OpenCLI. Move a verb only when its bridge
#: route works and remove it from OpenCLI in the same change.
EXCEPTION_ROUTES: frozenset[tuple[str, str]] = frozenset({
    ("instagram", "story"),
    ("instagram", "profile"),
    ("instagram", "posts"),
    # `instagram_search`: `GET /accounts?query=`. No Instagram read has two
    # backends.
    ("instagram", "search"),
    # `instagram_read` with a post or reel link: `GET /posts/{code}`.
    ("instagram", "post"),
})

#: Keep named inputs separate from resolved people because only the latter carry room-specific
#: identity.
TargetKind = Literal["named", "person", "handle"]
TARGET_NAMED: TargetKind = "named"
TARGET_PERSON: TargetKind = "person"
TARGET_HANDLE: TargetKind = "handle"

#: Require declared resolution for each input kind because accepting an unresolved story target
#: would bypass reach checks.
SUBJECT_INPUTS: frozenset[tuple[str, str, str]] = frozenset({
    ("x", "post", TARGET_NAMED),
    ("x", "profile", TARGET_NAMED),
    ("x", "posts", TARGET_NAMED),
    ("x", "search", TARGET_NAMED),
    # Use public LinkedIn ids or queries directly without resolving them against private
    # identities.
    ("linkedin", "profile", TARGET_NAMED),
    ("linkedin", "experience", TARGET_NAMED),
    ("linkedin", "posts", TARGET_NAMED),
    ("linkedin", "company", TARGET_NAMED),
    ("linkedin", "search", TARGET_NAMED),
    ("instagram", "search", TARGET_NAMED),
    ("instagram", "post", TARGET_NAMED),
    ("instagram", "profile", TARGET_PERSON),
    ("instagram", "posts", TARGET_PERSON),
    ("instagram", "posts", TARGET_HANDLE),
    ("instagram", "story", TARGET_PERSON),
    ("instagram", "profile", TARGET_HANDLE),
    ("instagram", "story", TARGET_HANDLE),
})

#: Authorize by read type because stories require a listed subject regardless of how the account
#: was named.
TIER_ZERO_READS: frozenset[tuple[str, str]] = frozenset({
    ("instagram", "story"),
})

#: Every `(platform, what)` a resolution row names — what the router could
#: ever dispatch.
_SERVABLE_ROWS: frozenset[tuple[str, str]] = frozenset(
    (platform, what) for platform, what, _kind in SUBJECT_INPUTS
)

#: The rows that cannot be served without a person index: every row with a
#: `person` input (resolution) and every Tier 0 read (reach). Derived, so the
#: constructor's check below cannot drift from the two tables it guards.
_NEEDS_INDEX: frozenset[tuple[str, str]] = frozenset(
    {(platform, what) for platform, what, kind in SUBJECT_INPUTS if kind == TARGET_PERSON}
    | TIER_ZERO_READS
)

#: Missing username lookup disables handle reads without granting access or disabling
#: person-based reads.
_HANDLE_ROWS: frozenset[tuple[str, str]] = frozenset(
    (platform, what) for platform, what, kind in SUBJECT_INPUTS if kind == TARGET_HANDLE
)


class SocialRouter(SocialProvider):
    """Route each read to one independently configured backend. Either backend may be absent."""

    def __init__(
        self,
        *,
        default: SocialProvider | None,
        exceptions: Mapping[tuple[str, str], SocialProvider] | None = None,
        subjects: SocialSubjectIndex | None = None,
        accounts: InstagramAccountLookup | None = None,
    ) -> None:
        unknown = sorted(set(exceptions or {}) - EXCEPTION_ROUTES)
        if unknown:
            # Reject undeclared routes at construction because a wiring mistake might otherwise
            # surface only on a rare read.
            raise ValueError(
                f"{unknown} is not on the social exception list "
                f"{sorted(EXCEPTION_ROUTES)} — an Instagram verb moves to the "
                "bridge only when its route works end to end "
                "(docs/design/platform/instagram.md)"
            )
        self._default = default
        self._exceptions: Mapping[tuple[str, str], SocialProvider] = (
            MappingProxyType(dict(exceptions or {}))
        )
        self._subjects = subjects
        self._accounts = accounts
        if accounts is None and any(self._provider_for(row) for row in _HANDLE_ROWS):
            # Said once at boot, like an unwired backend: a handle or a link
            # to a profile or a story will answer `unavailable`.
            log.info(
                "social router: no username lookup composed; handles and links "
                "are unavailable",
            )
        # Which rows have no backend is a CONFIGURATION fact, fixed here, so it
        # is said once at boot and not as a warning on every call — a flag
        # left off would otherwise fill the log with one line per question.
        unwired = sorted(
            row for row in (_SERVABLE_ROWS | EXCEPTION_ROUTES)
            if self._provider_for(row) is None
        )
        if unwired:
            log.info("social router: no backend composed for %s", unwired)
        if subjects is None:
            # Require an index before serving person or restricted reads because fallback cannot
            # establish identity or reach.
            ungoverned = sorted(
                row for row in _NEEDS_INDEX if self._provider_for(row) is not None
            )
            if ungoverned:
                raise ValueError(
                    f"{ungoverned} needs the person index (a person input, or "
                    "a Tier 0 reach check) and a backend for it is wired, but "
                    "no SocialSubjectIndex was given — the person index is the "
                    "only thing that may resolve a subject or decide reach "
                    "(docs/design/platform/instagram.md)"
                )

    def _provider_for(self, row: tuple[str, str]) -> SocialProvider | None:
        """Share backend selection between construction and reads to prevent inconsistent checks."""
        if row in EXCEPTION_ROUTES:
            return self._exceptions.get(row)
        return self._default

    async def read(
        self, *, platform: str, what: str, target: str, limit: int,
        target_kind: TargetKind = TARGET_NAMED,
        room_people: frozenset[str] | None = None,
        look: TurnLook | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Pick without I/O first so absent wiring reports unavailable. Resolve and authorize
        before dispatch. A missing roster makes story handles unavailable. Callers enforce asked
        turns because only they know provenance.
        """
        provider = self._provider_for((platform, what))
        if provider is None:
            # Report missing wiring directly because an unsupported fallback can look like an
            # answer about the person.
            return not_set_up(platform)
        authorized = await self._authorize(
            platform=platform, what=what, target=target, target_kind=target_kind,
            room_people=room_people,
        )
        if isinstance(authorized, dict):
            return authorized
        # The one argument the port does not carry, handed on only to the
        # rows that read media, so no other backend ever sees it.
        if cursor is not None and (platform, what) != ("instagram", "posts"):
            return dict(UNAVAILABLE)
        reads_media = look is not None and (platform, what) in READS_WITH_READINGS
        media: dict[str, Any] = {"look": look} if reads_media else {}
        if cursor is not None:
            media["cursor"] = cursor
        try:
            return await provider.read(
                platform=platform, what=what, target=authorized, limit=limit, **media,
            )
        except Exception:
            # Report a backend exception as unavailable. Never retry on the other backend.
            log.exception("social backend raised")
            return dict(UNAVAILABLE)

    async def read_items(
        self, *, platform: str, what: str, target: str, limit: int,
        target_kind: TargetKind = TARGET_NAMED,
    ) -> dict[str, Any]:
        """The read's items as fields, for code that compares them (a watch). The same backend
        choice, resolution and reach as `read`, decided again on every call; a backend that
        cannot list items is unavailable."""
        provider = self._provider_for((platform, what))
        if provider is None:
            return not_set_up(platform)
        authorized = await self._authorize(
            platform=platform, what=what, target=target, target_kind=target_kind,
        )
        if isinstance(authorized, dict):
            return authorized
        if not isinstance(provider, SocialItemProvider):
            return dict(UNAVAILABLE)
        try:
            return await provider.read_items(
                platform=platform, what=what, target=authorized, limit=limit,
            )
        except Exception:
            log.exception("social backend raised")
            return dict(UNAVAILABLE)

    async def _authorize(
        self, *, platform: str, what: str, target: str, target_kind: str,
        room_people: frozenset[str] | None = None,
    ) -> str | dict[str, Any]:
        """Resolve before checking reach because authorization applies to the resolved person."""
        if (platform, what, target_kind) not in SUBJECT_INPUTS:
            # Reject unlisted combinations because no resolution rule establishes the target
            # they could safely read.
            log.error(
                "social router: no resolution for %s/%s by %s",
                platform, what, target_kind,
            )
            return dict(UNAVAILABLE)
        if target_kind == TARGET_HANDLE:
            return await self._resolve_handle(
                platform=platform, what=what, username=target, room_people=room_people,
            )
        if target_kind == TARGET_NAMED:
            # Pass named inputs unchanged because no restricted read accepts this input kind.
            return target
        if self._subjects is None:
            # Refuse missing indexes even after construction because identity and reach cannot
            # be inferred.
            log.error("social router: a person-keyed row with no subject index")
            return dict(UNAVAILABLE)
        try:
            # Resolve a unique account before authorization because reach belongs to a person.
            # Distinguish missing from ambiguous accounts.
            igids = await self._subjects.igids_for(person_id=target)
            if igids is None:
                return dict(UNAVAILABLE)
            if not igids:
                return dict(NO_ACCOUNT)
            if len(igids) > 1:
                return dict(AMBIGUOUS)
            (igid,) = igids
            # REACH, keyed on the read and never on the input kind: a story
            # is opened only for a listed person (a privacy choice), a
            # profile needs no reach check.
            if (platform, what) in TIER_ZERO_READS and not await self._subjects.is_tier_zero(
                person_id=target,
            ):
                return dict(REFUSED)
        except Exception:
            # The port documents both methods as never raising and as failing
            # CLOSED; this is the belt for those braces, and it lands on
            # `unavailable` rather than on a read.
            log.exception("social subject index raised")
            return dict(UNAVAILABLE)
        return igid

    async def _resolve_handle(
        self, *, platform: str, what: str, username: str,
        room_people: frozenset[str] | None,
    ) -> str | dict[str, Any]:
        """Look up the handle invisibly so reach is checked by id before fetching the story."""
        # Every refusal has one payload, so a story link is no oracle for her other rooms.
        if self._accounts is None:
            # Said once at construction. «I couldn't check», never a boundary.
            return dict(UNAVAILABLE)
        if (platform, what) in TIER_ZERO_READS and room_people is None:
            # No roster to scope the reach check to: «I couldn't check», and
            # nothing is looked up.
            return dict(UNAVAILABLE)
        try:
            found = await self._accounts.igid_for_username(username=username)
        except Exception:
            # The port never raises; this is the belt for those braces.
            log.exception("instagram username lookup raised")
            return dict(UNAVAILABLE)
        if found.status == "none":
            return dict(NO_SUCH_HANDLE)
        if found.status != "found" or not found.igid:
            return dict(UNAVAILABLE)
        igid = found.igid
        if (platform, what) not in TIER_ZERO_READS:
            return igid
        if self._subjects is None:
            # Unreachable through the constructor (a story row needs the
            # index); fail-closed if it is ever reached.
            log.error("social router: a Tier 0 handle read with no subject index")
            return dict(UNAVAILABLE)
        try:
            person = await self._subjects.person_for_igid(igid=igid)
            # Refuse outsiders and strangers alike so a link cannot reveal membership.
            if person is None or person not in (room_people or frozenset()):
                return dict(REFUSED)
            if not await self._subjects.is_tier_zero(person_id=person):
                return dict(REFUSED)
        except Exception:
            log.exception("social subject index raised")
            return dict(UNAVAILABLE)
        return igid
