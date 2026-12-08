"""Outbound content that must never be DROPPED — the mirror of `nora.agent.egress`."""

from __future__ import annotations

import logging
import re
from urllib.parse import unquote_plus

from nora.domain.media import MediaBlob
from nora.domain.ports import OutboundAttachment

log = logging.getLogger("nora.links")

# Below this an anchor is not evidence that she named the place. Two characters
# is the floor rather than a comfortable four because Cantonese place names are
# routinely two (譚仔, 泰斗, 池記) — the length that would be reckless in English
# is the common case here (and `\w` reasoning does not fit the scripts Nora
# writes in, as `strip_markdown` also accounts for).
_MIN_ANCHOR = 2

# Appended to a reply when `document_publish` was called this turn and none stored a document.
UNSAVED_DOCUMENT_NOTE = "(No document was saved.)"


def own_document_link_pattern(public_url: str) -> re.Pattern[str]:
    """Match document links for `public_url`, with an optional locale prefix."""
    host = public_url.split("://", 1)[-1].strip("/")
    return re.compile(
        rf"(?<![A-Za-z0-9.-])(?:https?://)?(?:www\.)?{re.escape(host)}(?::\d+)?/"
        rf"(?:[a-z]{{2}}(?:-[A-Za-z0-9]{{2,8}})*/)?documents/([0-9a-f]{{6,}})(?![0-9A-Za-z])",
        re.IGNORECASE,
    )


class LinkCarry:
    """Links minted for THIS turn, and the reply text with the dropped ones put back."""

    def __init__(self) -> None:
        # url -> the anchors that would justify appending it, in offer order.
        # Keyed by URL rather than by anchor because the unit of output is the
        # link: two names for one place must not append two lines.
        self._offered: dict[str, list[str]] = {}
        # Our own documents (R-100). `None` until a documents tool arms it with the public origin,
        # which is also the only time stripping is possible: no origin, no document links exist.
        self._doc_pattern: re.Pattern[str] | None = None
        self._doc_handles: set[str] = set()            # handed to her this turn, may be repeated
        self._doc_receipts: dict[str, str] = {}        # handle -> url, published this turn
        self._stripped = 0
        self._documents_added = 0
        self._document_called = False                  # `document_publish` was called this turn
        self._document_tried = False                   # ... with a spec, so a save was attempted
        self._document_saved = False                   # ... and one call stored a document
        self._unsaved_noted = False                    # a sent message carries the note
        # Links code hands the room with this turn's message (a finished job's result URL):
        # appended when missing, until a sent message carries them.
        self._attached: list[str] = []
        # Media code hands the room with this turn's message (a finished video clip's bytes),
        # with the custody handles its audit row records: carried until a message holding them
        # is sent.
        self._media: list[OutboundAttachment] = []
        self._media_blobs: list[MediaBlob] = []

    def claim_documents(self, public_url: str) -> None:
        """Arm the document rule for this turn with the origin documents are linked under.
        A tool calls this when it is built, so the rule holds from the first reply, including
        a reply written after a publish that never returned `ok`."""
        if public_url and self._doc_pattern is None:
            self._doc_pattern = own_document_link_pattern(public_url)

    def document_called(self) -> None:
        """`document_publish` was called this turn, with or without a spec."""
        self._document_called = True

    def document_tried(self) -> None:
        """`document_publish` was called with a spec this turn, whatever it returned."""
        self._document_called = self._document_tried = True

    def document_saved(self) -> None:
        """A `document_publish` call stored a document this turn."""
        self._document_saved = True

    def mint_document(self, url: str, *, published: bool) -> None:
        """Record a document URL a tool returned. `published` means it was saved THIS turn, so
        the link is added to the reply; a read or a restore only lets her repeat it."""
        pattern = self._doc_pattern
        match = pattern.search(url or "") if pattern is not None else None
        if match is None:
            return
        handle = match.group(1).lower()
        self._doc_handles.add(handle)
        if published:
            self._doc_receipts[handle] = url.strip()

    def attach(self, url: str) -> None:
        """A link the room must receive with this turn's message, carried by code rather than
        copied by the model: a finished video's signed URL is long and one wrong character
        breaks its signature."""
        url = (url or "").strip()
        if url and url not in self._attached:
            self._attached.append(url)

    def carry_media(
        self, attachment: OutboundAttachment, blobs: tuple[MediaBlob, ...] = (),
    ) -> None:
        """Media the room must receive with this turn's message, carried by code: a finished
        video clip, which the model is told is attached and cannot attach itself."""
        if attachment not in self._media:
            self._media.append(attachment)
            self._media_blobs.extend(b for b in blobs if b not in self._media_blobs)

    @property
    def pending_media(self) -> tuple[tuple[OutboundAttachment, ...], tuple[MediaBlob, ...]]:
        """The carried attachments and their custody handles, not yet in a sent message."""
        return tuple(self._media), tuple(self._media_blobs)

    def media_sent(self) -> None:
        """A message carrying the pending media reached the room."""
        self._media.clear()
        self._media_blobs.clear()

    @property
    def documents_added(self) -> int:
        """How many document links `apply` has added, apart from place links, for the metric."""
        return self._documents_added

    def mark_sent(self, text: str) -> None:
        """A message carrying these documents' links reached the room: they are not added to the
        next message of the turn. A link that was due but not in what was sent (a refusal, a GIF
        with no words) stays pending, so the next message still carries it."""
        if UNSAVED_DOCUMENT_NOTE in (text or ""):
            self._unsaved_noted = True
        self._attached = [url for url in self._attached if url not in (text or "")]
        pattern = self._doc_pattern
        if pattern is None or not self._doc_receipts:
            return
        for match in pattern.finditer(text or ""):
            self._doc_receipts.pop(match.group(1).lower(), None)

    def scrub(self, text: str) -> str:
        """`text` with the document links no tool handed her removed, and nothing added: for the
        copy of a reply that is recorded rather than sent (a GIF caption, its audit row)."""
        if not text or self._doc_pattern is None:
            return text
        return self._remove_documents(text, self._doc_pattern)[0]

    @property
    def stripped(self) -> int:
        """How many made-up document links `apply` has removed, for the metric."""
        return self._stripped

    def offer(self, *, anchor: str, url: str) -> None:
        """Record that `url` is the link for a place the group may hear named as `anchor`."""
        anchor = (anchor or "").strip()
        url = (url or "").strip()
        if not url or len(anchor) < _MIN_ANCHOR:
            return
        self._offered.setdefault(url, [])
        if anchor not in self._offered[url]:
            self._offered[url].append(anchor)

    @property
    def offered(self) -> tuple[str, ...]:
        """Every url offered this turn, in offer order. For tests and logging."""
        return tuple(self._offered)

    def apply(self, text: str, *, final: bool = False) -> tuple[str, int]:
        """`text` with every earned-but-missing link appended, and how many were added."""
        added = 0
        if text and self._doc_pattern is not None:
            text, added = self._apply_documents(text, self._doc_pattern)
        if text and self._attached:
            missing = [url for url in self._attached if url not in text]
            if missing:
                text = text.rstrip() + "\n" + "\n".join(missing)
                added += len(missing)
        if text and self._offered:
            haystack = text.casefold()
            decoded = unquote_plus(text)
            additions = [
                url for url, anchors in self._offered.items()
                if not _present(url, text, decoded)
                and any(a.casefold() in haystack for a in anchors)
            ]
            if additions:
                log.info("reply_links_carried: %d link(s) the reply had earned and dropped",
                         len(additions))
                text = text.rstrip() + "\n" + "\n".join(additions)
                added += len(additions)
        return self._note_unsaved(text, final), added

    def _note_unsaved(self, text: str, final: bool) -> str:
        """`text` with the not-saved note added once, when `document_publish` was called this
        turn and no call stored a document. The note is true whatever the reply says."""
        if (not text.strip() or not self._document_called or self._document_saved
                or not (self._document_tried or final)
                or self._unsaved_noted or UNSAVED_DOCUMENT_NOTE in text):
            return text
        log.warning("reply_document_not_saved: document_publish was called and stored nothing")
        return text.rstrip() + "\n\n" + UNSAVED_DOCUMENT_NOTE

    def _remove_documents(self, text: str, pattern: re.Pattern[str]) -> tuple[str, int]:
        """`text` without the document links she was not handed, and how many were removed. The
        label of a Markdown link stays when its target goes."""
        removed = 0

        def drop(match: re.Match[str]) -> str:
            nonlocal removed
            if match.group(1).lower() in self._doc_handles:
                return match.group(0)
            removed += 1
            return ""

        # `[label](url)`: a removed target must not leave `[label]()` behind, so the label stays.
        def drop_target(match: re.Match[str]) -> str:
            nonlocal removed
            if match.group(2).lower() in self._doc_handles:
                return match.group(0)
            removed += 1
            return match.group(1)

        markdown = re.compile(r"\[([^\]]*)\]\(\s*" + pattern.pattern + r"\s*\)", re.IGNORECASE)
        text = markdown.sub(drop_target, text)
        text = pattern.sub(drop, text)
        if removed:
            # Only what the removal itself can leave behind: a run of blank lines and the ends.
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
        return text, removed

    def _apply_documents(self, text: str, pattern: re.Pattern[str]) -> tuple[str, int]:
        """Remove every document link she was not handed, then add the link of each document
        published this turn that this reply does not carry and no earlier message did. Returns the
        text and how many links were added."""
        text, removed = self._remove_documents(text, pattern)
        if removed:
            self._stripped += removed
            log.warning("reply_document_links_stripped: %d link(s) she was never handed", removed)
        present = {m.group(1).lower() for m in pattern.finditer(text)}
        missing = [url for handle, url in self._doc_receipts.items() if handle not in present]
        if not missing:
            return text, 0
        self._documents_added += len(missing)
        return text.rstrip() + "\n" + "\n".join(missing), len(missing)


def _present(url: str, text: str, decoded: str) -> bool:
    """Whether the reply already carries `url`, as sent or percent-decoded."""
    return url in text or unquote_plus(url) in decoded
