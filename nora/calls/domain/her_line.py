"""One line of hers while it is said: which of her sound may be heard yet, and what of her words was
heard. Her words are read by the main process as they come; sound runs ahead of what was read by a
short bound and no more, so nothing long is ever heard that nobody could read."""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field

#: Bytes of her sound in a second.
SECOND = 2 * 24_000
_WORD_END = re.compile(r"[^\w]|[\u3400-\u9fff]")


@dataclass(slots=True)
class HerLine:
    id: str
    lead: float
    text: str = ""
    #: What of `text` was read and may be shown.
    read: str = ""
    #: The line got no further: she was interrupted, or may not say it.
    cut: bool = False
    #: The model has given all of it.
    whole: bool = False
    played: int = 0
    received: int = 0
    first_played_at: float | None = None
    #: Since when sound waits for words to be read; None while none does.
    waits_since: float | None = None
    _held: deque[bytes] = field(default_factory=deque)
    #: Each growth of the words with how much sound had come by then; those not read yet.
    _marks: list[tuple[int, str]] = field(default_factory=list)
    _unread: deque[tuple[int, str]] = field(default_factory=deque)
    _covered: int = 0

    def say(self, words: str) -> None:
        self.text += words
        self._marks.append((self.received, self.text))
        self._unread.append((self.received, self.text))

    def sound(self, sound: bytes) -> None:
        self.received += len(sound)
        if not self.cut:
            self._held.append(sound)

    def was_read(self) -> None:
        """The oldest words not read yet were read."""
        if self._unread:
            self._covered, self.read = self._unread.popleft()

    def may_play(self, now: float) -> bytes:
        """The sound that may be heard now."""
        room = self._covered + int(self.lead * SECOND) - self.played
        out = bytearray()
        while self._held and len(out) < room:
            piece = self._held.popleft()
            fits = (room - len(out)) // 2 * 2
            out += piece[:fits]
            if piece[fits:]:
                self._held.appendleft(piece[fits:])
                break
        if out and self.first_played_at is None:
            self.first_played_at = now
        self.played += len(out)
        self.waits_since = (self.waits_since or now) if self._held else None
        return bytes(out)

    def stop(self) -> None:
        self.cut = True
        self._held.clear()
        self.waits_since = None

    def ends_at(self) -> float:
        """When the last of what was played so far has been heard."""
        return (self.first_played_at or 0.0) + self.played / SECOND

    def heard(self, ms: float) -> str:
        """The words of the first `ms` of its sound, of those that were read: the last word begun
        counts as said."""
        said = self._up_to(ms * SECOND / 1000)
        return said if len(said) <= len(self.read) else self.read

    def _up_to(self, until: float) -> str:
        before, text = 0, ""
        for at, longer in self._marks:
            if at > until:
                part = (until - before) / (at - before) if at > before else 0.0
                more = longer[len(text):]
                end = _WORD_END.search(more, round(len(more) * part))
                return text + (more[:end.end()] if end and part > 0 else "")
            before, text = at, longer
        return text
