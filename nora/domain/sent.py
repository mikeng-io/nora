"""What a message was sent with, told apart from its words. A stored message names a picture, a
voice note or a file by a marker such as `[image a3f2c1]`, which is there for Nora: a person is
told the words and, of each marker, what kind of thing it was."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, get_args

from nora.domain.media import HANDLE_CHARS, render_placeholder

SentKind = Literal[
    "image", "gif", "video", "audio", "voice", "document", "file", "sticker", "poll"]
#: The labels that are not the word of their kind.
_LABELS: dict[str, SentKind] = {
    "cover image": "image", "generated image": "image", "voice note": "voice", "GIF": "gif"}
_WORDS = "|".join((*_LABELS, *(kind for kind in get_args(SentKind) if kind != "gif")))
#: A marker as any writer stores it, in the syntax Python and Postgres share. Only a GIF of
#: Nora's says what it shows; a file she sent again or from her computer says so behind it.
SENT_MARKER = (
    rf"\[({_WORDS})(?: ([0-9a-f]{{{HANDLE_CHARS}}}))?(?:: ([^\]\n]*))?\]"
    r"(?: \((?:resent|from your computer)\))?")
_MARKER = re.compile(rf"[ \t]*{SENT_MARKER}")


@dataclass(frozen=True, slots=True)
class SentThing:
    """One thing a message was sent with, and what it shows where that is known."""

    kind: SentKind
    description: str | None = None
    #: The start of its content hash, for Nora alone: it never leaves on an API.
    handle: str = ""

    @property
    def marker(self) -> str:
        """How Nora reads it in a transcript."""
        label = {"voice": "voice note", "gif": "GIF"}.get(self.kind, self.kind)
        return render_placeholder(label, self.handle, self.description or "")


def words_and_sent(body: str) -> tuple[str, tuple[SentThing, ...]]:
    """A message's words without their markers, and what each marker stands for, in order."""
    return _MARKER.sub("", body).strip(), tuple(
        SentThing(_LABELS.get(found[1], found[1]), found[3] or None, found[2] or "")  # type: ignore[arg-type]
        for found in _MARKER.finditer(body))
