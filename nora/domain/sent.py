"""What a message was sent with, told apart from its words. A stored message names a picture, a
voice note or a file by a marker such as `[image a3f2c1]`, which is there for Nora: a person is
told the words and, of each marker, what kind of thing it was."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, get_args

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
    #: The graph id of the message it came with, for Nora alone, where it may have bytes.
    carrier: str = ""

    @property
    def marker(self) -> str:
        """How Nora reads it in a transcript."""
        label = {"voice": "voice note", "gif": "GIF"}.get(self.kind, self.kind)
        return render_placeholder(label, self.handle, self.description or "")


@dataclass(frozen=True, slots=True)
class SentPicture:
    """A picture or a video of a message as the gallery shows it to one person: its id there, its
    measures upright, a video's length, and its small copy as key, hash, width and height. `id`
    and keys grant nothing."""

    id: str
    is_video: bool
    width: int | None = None
    height: int | None = None
    seconds: float | None = None
    small: tuple[str, str, int, int] | None = None


class SentPictures(Protocol):
    async def __call__(
        self, viewer: str, asked: Collection[tuple[str, str]],
    ) -> Mapping[tuple[str, str], SentPicture]:
        """Those of `asked`, each a `SentThing`'s `carrier` and `handle`, that `viewer` may see
        now; one they may not see is missing like one there never was."""
        ...


def words_and_sent(body: str) -> tuple[str, tuple[SentThing, ...]]:
    """A message's words without their markers, and what each marker stands for, in order."""
    return _MARKER.sub("", body).strip(), tuple(
        SentThing(_LABELS.get(found[1], found[1]), found[3] or None, found[2] or "")  # type: ignore[arg-type]
        for found in _MARKER.finditer(body))
