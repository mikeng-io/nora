"""`SocialRouter` — one `SocialProvider` in front of two, dispatching per `(platform, what)`."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Literal

from ...domain.ports import InstagramAccountLookup, SocialProvider, SocialSubjectIndex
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

#: The rows the instagram-bridge serves, frozen: `(platform, what)` pairs that resolve
#: against this list FIRST and never fall through to the OpenCLI default. The name is
#: historical (module docstring); the admission rule is: an Instagram verb joins when
#: its bridge route works end to end, and leaves OpenCLI in the same change.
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

#: The three input kinds a target can arrive as. * `named` — a string a person in the
#: conversation typed: an X handle, a post URL or id, a search query, the shortcode of a
#: pasted Instagram post link.
TargetKind = Literal["named", "person", "handle"]
TARGET_NAMED: TargetKind = "named"
TARGET_PERSON: TargetKind = "person"
TARGET_HANDLE: TargetKind = "handle"

#: RESOLUTION, keyed on `(platform, what, input kind)`: every triple a tool may send,
#: and so how its target becomes what a backend is handed. TOTAL by test —
#: `tests/unit/test_social_router.py` derives the servable rows from
#: `READ_ONLY_ALLOWLIST | EXCEPTION_ROUTES` and requires each to appear here — and
#: fail-closed by construction: a triple not listed is `unavailable`.
SUBJECT_INPUTS: frozenset[tuple[str, str, str]] = frozenset({
    ("x", "post", TARGET_NAMED),
    ("x", "profile", TARGET_NAMED),
    ("x", "posts", TARGET_NAMED),
    ("x", "search", TARGET_NAMED),
    # LinkedIn (DEC-201): a person's public id or a
    # company's slug from a pasted link, or a handle a person typed, or a
    # search query. All `named`: sent as given, never resolved, and no
    # LinkedIn read has a reach check. What holds LinkedIn's privacy line is
    # the asked-turn rule in the tools, since a read is a profile visit.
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

#: AUTHORIZATION, keyed on the READ alone: the reads with a Tier 0 reach check. Only a
#: story, as a privacy choice: Nora does not open the stories of people the operator has
#: not listed.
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

#: The rows a `handle` can reach, which the username lookup resolves. Unlike
#: the index, a missing lookup is not a boot error: it grants nothing, since
#: every `handle` read without it answers `unavailable`, and the `person`
#: path of the same rows keeps working.
_HANDLE_ROWS: frozenset[tuple[str, str]] = frozenset(
    (platform, what) for platform, what, kind in SUBJECT_INPUTS if kind == TARGET_HANDLE
)


class SocialRouter(SocialProvider):
    """Dispatch per `(platform, what)`; itself a `SocialProvider`."""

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
            # A composition root cannot invent an exception row. The list is a
            # design decision (module docstring); letting a caller pass an
            # arbitrary pair would move the routing rule from code somebody
            # reviews to a wiring line somebody edits, which is how the "two
            # parallel integrations" failure actually arrives. Raising at
            # CONSTRUCTION, not at read time: this is a boot-time wiring
            # error, and a mis-wired router that only misbehaves on one rare
            # verb is worse than one that refuses to start.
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
            # A person-keyed row is resolved, and a Tier 0 row authorized, by
            # the person index and by nothing else. Composing a backend that
            # serves one WITHOUT an index would leave the check to a fallback
            # — and the only two fallbacks are «allow», which is an
            # unauthorized read, and «deny», which is a boundary reported for
            # a wiring gap. Neither is a thing to discover in production, so
            # it is a boot error instead.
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
        """The ONE backend for a row, or None. Exception rows resolve against
        `EXCEPTION_ROUTES` and never fall through to `default` — that is the no-failover
        rule, expressed once so the constructor's check and `read` cannot disagree about
        which backend a row would reach.
        """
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
        """Route one read. NEVER raises (R-5), NEVER fails over."""
        provider = self._provider_for((platform, what))
        if provider is None:
            # Not wired. For an exception row this is also the no-failover
            # rule doing its work: the request does NOT fall through to
            # `default`, which is a backend that must not serve it, so sending
            # it there would produce a refusal that reads like an answer about
            # the subject.
            #
            # A STABLE answer, and no log line: this is configuration (the
            # backend's flag is off), said once at construction. «I couldn't
            # read that just now» would invite a retry that cannot help.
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
            # Every implementation is documented never to raise; this is the
            # belt for those braces. It lands on `unavailable` and NOT on the
            # other backend — a raising backend is exactly the case where
            # "try the other one" is most tempting and most wrong.
            log.exception("social backend raised")
            return dict(UNAVAILABLE)

    async def _authorize(
        self, *, platform: str, what: str, target: str, target_kind: str,
        room_people: frozenset[str] | None = None,
    ) -> str | dict[str, Any]:
        """Resolution, then the reach check, before dispatch. Returns the `target` the
        backend should be given, or the PAYLOAD to answer instead.
        """
        if (platform, what, target_kind) not in SUBJECT_INPUTS:
            # No resolution row. A triple reaching a backend without one is a
            # vocabulary that grew without a resolution decision — the exact
            # drift the table exists to make impossible — so it is not
            # served. `unavailable`, and logged at ERROR because somebody has
            # to fix it.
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
            # Allowed as-is, and the index is deliberately NOT consulted.
            # «Never resolved implicitly» is the clause that code
            # below the tool can actually hold: whether a human typed this
            # handle is a fact about the conversation, but whether Nora
            # invented it is a fact about this line. No Tier 0 read admits a
            # `named` input (`SUBJECT_INPUTS`), so no reach check is skipped.
            return target
        if self._subjects is None:
            # Unreachable through the constructor, which refuses this pairing
            # at boot. Kept because it is the fail-closed half of that check
            # and costs one branch: a router reaching here with no index must
            # not read.
            log.error("social router: a person-keyed row with no subject index")
            return dict(UNAVAILABLE)
        try:
            # RESOLVE before AUTHORIZE: a tier is a property of a person, so
            # there is nothing to authorize until the subject is one account.
            # Four answers, and each is a different sentence for the model:
            #   * `None` — the index could not be read: `unavailable`;
            #   * no igid on file: `nothing_found`, saying so (NO_ACCOUNT);
            #   * several: `ambiguous`, and NEVER a pick;
            #   * exactly one: that is the account.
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
        """A typed handle or a link's username → the igid to read, or the payload to answer
        instead.
        """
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
            if person is None or person not in (room_people or frozenset()):
                return dict(REFUSED)
            if not await self._subjects.is_tier_zero(person_id=person):
                return dict(REFUSED)
        except Exception:
            log.exception("social subject index raised")
            return dict(UNAVAILABLE)
        return igid
# Retained citation: DEC-201
# Retained citation: DEC-201
# Retained citation: R-27
