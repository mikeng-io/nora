"""Whether somebody or a program wrote into a picture beside its pixels, told by walking the parts
its format is made of: a comment's own mark is too short to be looked for in all of its bytes."""

from __future__ import annotations

from collections.abc import AsyncIterator

_PNG, _JPEG = b"\x89PNG\r\n\x1a\n", b"\xff\xd8"
_PNG_WORDS = frozenset({b"tEXt", b"zTXt", b"iTXt", b"eXIf"})


class _MalformedError(ValueError):
    """The bytes are not of the format they begin as."""


class _Walk:
    """The bytes of a file in order, of which no more is held than one piece and what is asked."""

    def __init__(self, pieces: AsyncIterator[bytes]) -> None:
        self._pieces, self._held = pieces, b""
        #: Where in what is held the walk stands: a step only moves it, as a copy at each step of
        #: a picture made of tiny parts would take seconds.
        self._at = 0

    async def _more(self) -> None:
        piece = await anext(self._pieces, None)
        if piece is None:
            raise _MalformedError
        self._held, self._at = self._held[self._at:] + piece, 0

    async def take(self, count: int) -> bytes:
        while len(self._held) - self._at < count:
            await self._more()
        self._at += count
        return self._held[self._at - count:self._at]

    def back(self, count: int) -> None:
        """Stand again before the last `count` bytes, of those taken last."""
        self._at -= count

    async def number(self, size: int) -> int:
        return int.from_bytes(await self.take(size), "big")

    async def skip(self, count: int) -> None:
        while (left := len(self._held) - self._at) < count:
            count -= left
            self._at = len(self._held)
            await self._more()
        self._at += count

    async def go_past(self, mark: bytes) -> None:
        """Go to just after the next `mark`, one byte long."""
        while (at := self._held.find(mark, self._at)) < 0:
            self._at = len(self._held)
            await self._more()
        self._at = at + 1


async def _in_png(walk: _Walk) -> bool:
    await walk.skip(len(_PNG))
    while True:
        size, kind = await walk.number(4), await walk.take(4)
        if kind in _PNG_WORDS:
            return True
        if kind == b"IEND":
            return False
        await walk.skip(size + 4)  # and its checksum


async def _in_gif(walk: _Walk) -> bool:
    async def colours(flags: int) -> None:
        if flags & 0x80:
            await walk.skip(3 << (flags & 7) + 1)

    async def blocks() -> None:
        while size := await walk.number(1):
            await walk.skip(size)

    await walk.skip(10)
    flags = await walk.number(1)
    await walk.skip(2)
    await colours(flags)
    while (kind := await walk.take(1)) != b"\x3b":
        if kind == b"\x21":
            if await walk.take(1) == b"\xfe":
                return True
        elif kind == b"\x2c":
            await walk.skip(8)
            await colours(await walk.number(1))
            await walk.skip(1)
        else:
            raise _MalformedError
        await blocks()
    return False


async def _in_jpeg(walk: _Walk) -> bool:
    await walk.skip(len(_JPEG))
    if await walk.take(1) != b"\xff":
        raise _MalformedError
    while True:
        while (kind := await walk.number(1)) == 0xFF:
            pass  # A mark may be filled up with these.
        if kind == 0xFE:
            return True
        if kind == 0xD9:
            return False
        size = await walk.number(2)
        if size < 2:
            raise _MalformedError
        await walk.skip(size - 2)
        if kind != 0xDA:
            if await walk.take(1) != b"\xff":
                raise _MalformedError
            continue
        # The pixels go on to the next mark that is neither filled up nor a restart.
        while True:
            await walk.go_past(b"\xff")
            after = await walk.take(1)
            if after != b"\x00" and not b"\xd0" <= after <= b"\xd7":
                walk.back(len(after))
                break


async def holds_comment(media_type: str, pieces: AsyncIterator[bytes]) -> bool:
    """Whether a picture holds words of its own. One that is not made as its type says may, and a
    type that has no such part does not."""
    walks = {"image/png": _in_png, "image/gif": _in_gif, "image/jpeg": _in_jpeg}
    if (walk := walks.get(media_type)) is None:
        return False
    try:
        return await walk(_Walk(pieces))
    except _MalformedError:
        return True
