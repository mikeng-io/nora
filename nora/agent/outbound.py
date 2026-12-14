"""Decorate only the screened final text because later changes would invalidate mention offsets and
bypass disclosure checks. Keep unresolved names plain because an unroutable mention can cost the
whole send. Read the roster only for a resolvable handle."""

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

# Cap candidate length to bound scanning work over the closed handle vocabulary.
MAX_HANDLE_CHARS = 48

# Preview only HTTP(S) URLs to avoid local and inline resources.
_URL = re.compile(r"https?://[^\s<>\"'　]+")

# Trim ASCII and CJK sentence punctuation, `)` included although a URL may contain one: a missed
# preview is cosmetic.
_URL_TAIL = "。，、！？：；)）]】>》.,!?:;'\""  # noqa: RUF001 - CJK punctuation is the point


@dataclass(frozen=True)
class Outbound:
    """Treat styled text as authoritative so mention offsets and previews refer to exactly what
    ships."""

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
    """Enforce boundaries only between ASCII word characters to allow adjacent CJK."""
    return ch.isascii() and (ch.isalnum() or ch == "_")


# Keep separate rules so a change to Discord snowflakes cannot alter Instagram ID matching.
_INSTAGRAM_FBID_RE = re.compile(r"[0-9]{5,25}")


def _preferred_recipient(ids: frozenset[str], *, platform: str) -> str | None:
    """Require a roster-confirmed wire ID. Signal prefers ACI over E.164."""
    if platform == "discord":
        snowflakes = sorted(v for v in ids if _SNOWFLAKE_RE.fullmatch(v))
        return snowflakes[0] if snowflakes else None
    if platform == "instagram":
        # Only the messaging ID can address an Instagram recipient despite multiple numeric ID
        # forms.
        fbids = sorted(v for v in ids if _INSTAGRAM_FBID_RE.fullmatch(v))
        return fbids[0] if fbids else None
    uuids = sorted(v for v in ids if _UUID_RE.fullmatch(v))
    if uuids:
        return uuids[0]
    numbers = sorted(v for v in ids if _E164_RE.fullmatch(v))
    # Any other form (a bare Signal username) is None: signal-cli would parse it as a number and
    # fail the whole send.
    return numbers[0] if numbers else None


# Validate whole recipient IDs separately because egress patterns favor matching substrings.
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                      r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_E164_RE = re.compile(r"\+\d{8,15}")

# Discord expects a bare decimal snowflake rather than a Signal phone or UUID.
_SNOWFLAKE_RE = re.compile(r"\d+")


def first_url(text: str) -> str | None:
    """Return the first HTTP(S) substring verbatim or None. Signal requires the preview URL to
    appear in the message."""
    match = _URL.search(text)
    if match is None:
        return None
    url = match.group(0).rstrip(_URL_TAIL)
    return url or None


class OutboundComposer:
    """Decorate one turn's replies with a roster cache scoped to that turn. Without a roster source
    nothing is tagged; without a preview source there is no card."""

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
        """Keep approved text and styles unchanged even when optional decoration fails. A text
        transformation belongs in `render_markdown`, since the styles already index this text."""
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
                # Use the username tied to the recorded Instagram messaging ID. None leaves other
                # platforms and accounts without a configured handle unchanged.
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
        """Match known handles longest first without overlap and keep character offsets."""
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
                # Leave ambiguous handles untagged to avoid mentioning the wrong person.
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
                # Roster membership alone does not guarantee a wire-compatible recipient.
                self._metrics.inc("nora_outbound_mentions_total", outcome="unresolved")
            return recipient
        self._metrics.inc("nora_outbound_mentions_total", outcome="not_in_room")
        return None

    async def _read_roster(self) -> Roster:
        """Cache one roster read per turn and degrade lookup errors to missing decoration."""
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
        # Check third-party preview titles for identifiers because the room sees them. Rules about
        # what Nora says do not apply to page authors.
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
    """Index the same names and aliases used for tagging, longest first. None marks ambiguity."""
    # Aliases are safe here, unlike for senders: the text is Nora's own and the match is then
    # narrowed to the room's roster.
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
