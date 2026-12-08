"""The WIRE FORM of one outbound message: her text, plus what rides beside it."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from nora.obs.tracing import span

from ..domain.models import PersonRef
from ..domain.ports import (
    LinkPreview,
    LinkPreviewSource,
    Mention,
    Roster,
    RosterSource,
    Styled,
    TextStyle,
)
from ..domain.utf16 import utf16_len
from ..persons import Persons
from .egress import scan_identifiers

log = logging.getLogger("nora.agent.outbound")

# The longest handle this will consider, in characters. Not a safety bound (the
# vocabulary is operator-authored and closed) but a bound on the work done per
# `@` in a message, so a reply full of stray at-signs cannot turn into a
# quadratic scan of every alias in the file.
MAX_HANDLE_CHARS = 48

# A URL in her own text, for the preview card. Deliberately narrow: `http(s)` only (a
# `data:`/`file:` URL is not something a preview should ever chase), and stopping at
# whitespace or a bracket.
_URL = re.compile(r"https?://[^\s<>\"'　]+")

# Trailing characters that end a sentence rather than a URL, ASCII and CJK
# both. `)` is included even though a URL may legitimately contain one: a
# preview that misses is cosmetic, a preview whose url is not a substring of
# the body renders nothing at all.
_URL_TAIL = "。，、！？：；)）]】>》.,!?:;'\""  # noqa: RUF001 - CJK punctuation is the point


@dataclass(frozen=True)
class Outbound:
    """One message as it goes on the wire: the FINAL text, plus its decoration."""

    styled: Styled
    mentions: tuple[Mention, ...] = ()
    preview: LinkPreview | None = None

    @property
    def text(self) -> str:
        return self.styled.text

    @property
    def styles(self) -> tuple[TextStyle, ...]:
        return self.styled.styles


def _is_word(ch: str) -> bool:
    """ASCII word character: the only alphabet a handle boundary is asserted in."""
    return ch.isascii() and (ch.isalnum() or ch == "_")


#: An Instagram messaging fbid: bare digits, no `+` and no hyphens, the same
#: shape as a Discord snowflake. Kept as its own name rather than reusing
#: `_SNOWFLAKE_RE` because the two are the same REGEX and not the same RULE: a
#: change to Discord's id grammar must not re-grammar Instagram's.
_INSTAGRAM_FBID_RE = re.compile(r"[0-9]{5,25}")


def _preferred_recipient(ids: frozenset[str], *, platform: str) -> str | None:
    """The id form to put on the wire, out of the ones the ROSTER confirmed."""
    if platform == "discord":
        snowflakes = sorted(v for v in ids if _SNOWFLAKE_RE.fullmatch(v))
        return snowflakes[0] if snowflakes else None
    if platform == "instagram":
        # The same shape as Discord's: an Instagram fbid is a bare digit string,
        # so it matches NEITHER pattern below.
        #
        # Two id kinds exist for an Instagram account and only ONE is a mention:
        # `fbid` (interop_messaging_user_fbid) is what a mention carries, `igid` is
        # the public id that profile and story reads take. Both are bare digits,
        # so no length or prefix rule separates them. The ROSTER is what
        # disambiguates: it reports the messaging id, and `_recipient` has already
        # intersected away everything it did not.
        fbids = sorted(v for v in ids if _INSTAGRAM_FBID_RE.fullmatch(v))
        return fbids[0] if fbids else None
    uuids = sorted(v for v in ids if _UUID_RE.fullmatch(v))
    if uuids:
        return uuids[0]
    numbers = sorted(v for v in ids if _E164_RE.fullmatch(v))
    return numbers[0] if numbers else None


# Deliberately re-stated here rather than imported from `nora.agent.egress`: those
# patterns exist to REFUSE a string, and are tuned to fire on a substring anywhere in a
# sentence (`\b`-anchored, `+`-required). These two decide that a WHOLE id is of a known
# form before it is sent, so they are `fullmatch`-shaped.
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                      r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_E164_RE = re.compile(r"\+\d{8,15}")

# A Discord snowflake: an unsigned integer, decimal, no leading `+` and no
# hyphens, an id form `_UUID_RE`/`_E164_RE` do not accept. Not shared with them,
# for the same reason they do not share one with each other: this one's job is
# "is this a whole snowflake", not "does a snowflake appear somewhere".
_SNOWFLAKE_RE = re.compile(r"\d+")


def first_url(text: str) -> str | None:
    """The first http(s) URL in `text`, as a substring of `text`, or None."""
    match = _URL.search(text)
    if match is None:
        return None
    url = match.group(0).rstrip(_URL_TAIL)
    return url or None


class OutboundComposer:
    """Turns one final reply string into its `Outbound`. Constructed per turn."""

    def __init__(
        self,
        *,
        platform: str,
        conversation_id: str,
        persons: Persons | None = None,
        metrics: Any,
        access: Any = None,
        roster_source: RosterSource | None = None,
        preview_source: LinkPreviewSource | None = None,
        content_checks: bool = True,
    ) -> None:
        self._content_checks = content_checks
        self._platform = platform
        self._conversation_id = conversation_id
        self._access = access
        self._persons = (persons if persons is not None
                         else access.persons_view())
        self._metrics = metrics
        self._roster_source = roster_source
        self._preview_source = preview_source
        # `None` means "build lazily from `access`" — the managed vocabulary
        # is an async read, so it is fetched on the first resolvable handle.
        self._handles = (
            _handle_index(self._persons.by_person.values())
            if access is None else None
        )
        self._roster: Roster | None = None

    async def compose(self, styled: Styled) -> Outbound:
        """`styled` plus its decoration. Never raises; never returns other text."""
        mentions = await self._mentions(styled.text)
        preview = await self._preview(styled.text)
        return Outbound(styled=styled, mentions=mentions, preview=preview)

    # ------------------------------------------------------------------ mentions

    async def _mentions(self, text: str) -> tuple[Mention, ...]:
        found = await self._scan(text)
        if not found:
            return ()                    # the common message: no roster read
        out: list[Mention] = []
        for start_char, handle_len, person_id in found:
            recipient = await self._recipient(person_id)
            if recipient is None:
                continue                 # counted at the point of refusal
            out.append(Mention(
                start=utf16_len(text[:start_char]),
                # `1 +` is the `@` itself: the range Signal replaces is the
                # whole handle AS WRITTEN, sigil included, or the rendered chip
                # lands next to an orphan `@`.
                length=utf16_len(text[start_char:start_char + 1 + handle_len]),
                recipient=recipient,
                # Instagram-only (`Mention.handle`'s own docstring): the account's
                # OWN username, if the operator recorded one beside this exact
                # fbid. Looked up here, not in `send.py`, because this method
                # already resolved `recipient` against THIS room's live roster, so
                # `nora.platform.instagram.send` gets a value already tied to the
                # right account. `None` on every other platform and on Instagram
                # until an operator opts a person in; both leave the span exactly
                # as Nora wrote it.
                handle=(
                    await self._instagram_handle(recipient)
                    if self._platform == "instagram" else None
                ),
            ))
            self._metrics.inc("nora_outbound_mentions_total", outcome="sent")
        return tuple(out)

    async def _instagram_handle(self, fbid: str) -> str | None:
        if self._access is not None:
            return await self._access.instagram_handle(fbid)
        return self._persons.instagram_handle(fbid)

    async def _vocabulary(self) -> dict[str, str | None]:
        if self._handles is None:
            self._handles = _handle_index(await self._access.person_refs())
        return self._handles

    async def _scan(self, text: str) -> list[tuple[int, int, str]]:
        """Every `@handle` in `text` as `(index of @, handle length, person_id)`."""
        if "@" not in text:
            return []
        handles = await self._vocabulary()
        out: list[tuple[int, int, str]] = []
        i = 0
        while (i := text.find("@", i)) != -1:
            if i > 0 and (_is_word(text[i - 1]) or text[i - 1] == "@"):
                # `a@b.com`, and a doubled `@@`. An `@` glued to a word is an
                # address or a handle from somewhere else, never a mention.
                i += 1
                continue
            match = self._match_handle(text, i + 1, handles)
            if match is None:
                i += 1
                continue
            handle, person_id = match
            out.append((i, len(handle), person_id))
            i += 1 + len(handle)
        return out

    def _match_handle(
        self, text: str, at: int, handles: dict[str, str | None],
    ) -> tuple[str, str] | None:
        window = text[at:at + MAX_HANDLE_CHARS].casefold()
        for handle in handles:                  # pre-sorted longest first
            if not window.startswith(handle):
                continue
            end = at + len(handle)
            if end < len(text) and _is_word(handle[-1]) and _is_word(text[end]):
                continue                        # `@miles` inside `@mikeson`
            person_id = handles[handle]
            if person_id is None:
                # An AMBIGUOUS handle — two people answer to it. Refused rather
                # than resolved to either: tagging the wrong member of a family
                # group is a worse outcome than tagging nobody, and there is no
                # tie-break available that is not a guess.
                self._metrics.inc("nora_outbound_mentions_total", outcome="ambiguous")
                return None
            return handle, person_id
        return None

    async def _recipient(self, person_id: str) -> str | None:
        ids = (
            await self._access.platform_ids(self._platform, person_id)
            if self._access is not None
            else self._persons.platform_ids(self._platform, person_id)
        )
        if not ids:
            self._metrics.inc("nora_outbound_mentions_total", outcome="unresolved")
            return None
        roster = await self._read_roster()
        if not roster.available:
            self._metrics.inc(
                "nora_outbound_mentions_total", outcome="roster_unavailable",
            )
            return None
        for member in roster.members:
            shared = ids & member
            if not shared:
                continue
            recipient = _preferred_recipient(shared, platform=self._platform)
            if recipient is None:
                # In the room, but every id form the platform gave for them is
                # one signal-cli's RECIPIENT grammar would not take. Counted under
                # `unresolved`: the operator's action is the same as for an
                # unmapped person (fix identity.toml), and `rule`/`outcome` values
                # are append-only like the metric names (DEC-33).
                self._metrics.inc("nora_outbound_mentions_total", outcome="unresolved")
            return recipient
        self._metrics.inc("nora_outbound_mentions_total", outcome="not_in_room")
        return None

    async def _read_roster(self) -> Roster:
        """The room's membership, read at most once per composer."""
        if self._roster is not None:
            return self._roster
        if self._roster_source is None:
            self._roster = Roster(available=False)
            return self._roster
        try:
            self._roster = await self._roster_source.roster(
                conversation_id=self._conversation_id,
            )
        except Exception:                       # a mention is decoration
            log.exception("roster read raised while composing a mention")
            self._roster = Roster(available=False)
        return self._roster

    # ------------------------------------------------------------------- preview

    async def _preview(self, text: str) -> LinkPreview | None:
        if self._preview_source is None:
            return None
        url = first_url(text)
        if url is None:
            return None
        try:
            with span("link_preview"):
                preview = await self._preview_source.preview_for(url=url)
        except Exception:                       # a card is decoration
            log.exception("preview source raised; sending without a card")
            self._metrics.inc("nora_link_previews_total", outcome="unavailable")
            return None
        if preview is None:
            self._metrics.inc("nora_link_previews_total", outcome="unavailable")
            return None
        # R-18 on somebody ELSE's text. `scan_identifiers`, NOT `scan_reply`
        # (the distinction is `nora.agent.egress`'s, DEC-30): the identifier
        # floor applies to everything that leaves, including a fetched page's
        # title, because a number rendered in a card is in the room exactly as
        # much as one she typed. The model-name half does not, because that rule
        # is «she does not SAY what she runs on» and a third party's page title
        # is not her saying anything; screening it would drop the preview of any
        # page about LLMs.
        kind = scan_identifiers(
            f"{preview.title} {preview.description}", content_checks=self._content_checks
        )
        if kind:
            log.error("preview_blocked: %s in the fetched card for %s", kind, preview.url)
            self._metrics.inc("nora_egress_blocks_total", kind=kind)
            self._metrics.inc("nora_link_previews_total", outcome="blocked")
            return None
        self._metrics.inc("nora_link_previews_total", outcome="attached")
        return preview


def _handle_index(refs: Iterable[PersonRef]) -> dict[str, str | None]:
    """Every name Nora may be tagged with, longest first, `None` if ambiguous. Built from
    `name`, `first_name` and `aliases`, the SAME three fields
    `nora.agent.room.RoomView.find` matches a lookup target on.
    """
    claims: dict[str, set[str]] = {}
    for ref in refs:
        person_id = ref.person_id
        for raw in (ref.name, ref.first_name, *ref.aliases):
            handle = (raw or "").strip().casefold()
            if not handle or len(handle) > MAX_HANDLE_CHARS:
                continue
            claims.setdefault(handle, set()).add(person_id)
    ordered = sorted(claims, key=len, reverse=True)
    return {
        handle: (next(iter(claims[handle])) if len(claims[handle]) == 1 else None)
        for handle in ordered
    }
# Retained citation: R-6
# Retained citation: DEC-42
# Retained citation: R-5
# Retained citation: R-5
# Retained citation: R-22
