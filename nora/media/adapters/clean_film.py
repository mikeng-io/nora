"""Reads a written film back, box by box, and says what it is, or refuses it. Whatever is not on
the short lists here is refused, so what a new version of the tool writes, or a kind of note nobody
thought of, gives no copy. ISO/IEC 14496-12 and -15 say what the boxes hold."""

# ponytail: what an encoder wrote inside the coded sound itself, as its own name, is not seen: only
# decoding it would show it, and only encoding the sound anew would take it out.

from __future__ import annotations

from collections.abc import Iterator

from nora.media.domain.clean_film import FilmFacts

_BRANDS = frozenset({b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"avc1", b"mp41", b"mp42",
                     b"dby1"})
#: Whole boxes that say nothing of the film: whose tracks they are, and an empty list of notes.
_HANDLERS = {
    bytes(8) + b"vide" + bytes(12) + b"VideoHandler\0": "video",
    bytes(8) + b"soun" + bytes(12) + b"SoundHandler\0": "sound",
}
_IN_THIS_FILE = bytes.fromhex("00000000000000010000000c75726c2000000001")
_NO_NOTES = (b"\0\0\0\x35meta" + bytes(4) + b"\0\0\0\x21hdlr" + bytes(8) + b"mdirappl" + bytes(9)
             + b"\0\0\0\x08ilst")
_NO_LANGUAGE = 0x55C4
#: What a track's table may hold beside what it has to: when each sample is shown, which of them a
#: player can start at or leave out, and where the sound settles.
_TABLES = frozenset({b"ctts", b"stss", b"sdtp", b"sgpd", b"sbgp", b"stco", b"co64"})
#: How long each box of numbers is, so that none has words behind them: always the same, or by its
#: version, or so many bytes for each row, whose number stands at that place.
_LONG = {b"vmhd": 12, b"smhd": 8, b"pasp": 8, b"clap": 32, b"btrt": 12, b"fiel": 2, b"mdcv": 24,
         b"clli": 4, b"amve": 8, b"colr": 11}
_LONG_BY_VERSION = {b"mvhd": (100, 112), b"tkhd": (84, 96), b"mdhd": (24, 36)}
_ROWS = {b"stts": (4, 8), b"ctts": (4, 8), b"stss": (4, 4), b"stsc": (4, 12), b"stco": (4, 4),
         b"co64": (4, 8)}
#: How far before a place a player has to begin: the only groups a sound track may say it has.
_GROUPS = (b"roll", b"prol")
#: What may stand beside the setup of a picture track: its colours, light and shape, in numbers.
_LOOKS = frozenset({b"colr", b"pasp", b"clap", b"btrt", b"fiel", b"mdcv", b"clli", b"amve"})
#: The units of a stream that are its pictures and their setup. Notes, among them those a camera
#: hides its place in, and units without a meaning are not among them.
_PICTURE_UNITS = {
    b"avc1": frozenset({1, 5, 7, 8}),
    b"hvc1": frozenset({*range(10), *range(16, 22), 32, 33, 34}),
}
#: The one unit of H.264 a player can begin at by itself. Others need a note, and those are gone.
_BEGINS = 5
#: More samples, or units in them, than any film has; reading them would keep others waiting.
_MOST_UNITS = 1_000_000
_AAC = 0x40
#: The setup of a sound track is a few bytes; a longer one has room for words.
_MOST_SOUND_SETUP = 16
#: What one sample of AAC holds at most, in bytes for each channel, and the channels by the number
#: that stands for them. A film that lists its own channels instead has room for words there.
_MOST_SOUND = 768
_CHANNELS = {**{n: n for n in range(1, 7)}, 7: 8, 11: 7, 12: 8, 14: 8}
_SOUND_ENDS = bytes.fromhex("068080800102")


class UncleanError(ValueError):
    """The film holds what it should not, or what nobody can tell."""


def _require(said: bool) -> None:
    if not said:
        raise UncleanError


def _number(piece: memoryview, at: int, size: int = 4) -> int:
    _require(at >= 0 and at + size <= len(piece))
    return int.from_bytes(piece[at:at + size], "big")


def _boxes(piece: memoryview) -> Iterator[tuple[bytes, memoryview]]:
    at = 0
    while at < len(piece):
        size, kind, head = _number(piece, at), bytes(piece[at + 4:at + 8]), 8
        if size == 1:
            size, head = _number(piece, at + 8, 8), 16
        _require(head <= size <= len(piece) - at)
        yield kind, piece[at + head:at + size]
        at += size


def _is_as_long_as_it_says(kind: bytes, inside: memoryview) -> bool:
    """Whether a box of numbers ends with the last of them; True for every other box."""
    if kind in _LONG:
        return len(inside) == _LONG[kind]
    if kind in _LONG_BY_VERSION:
        version = _number(inside, 0, 1)
        return version < 2 and len(inside) == _LONG_BY_VERSION[kind][version]
    if kind == b"elst":
        return len(inside) == 8 + _number(inside, 4) * (20 if _number(inside, 0, 1) else 12)
    if kind in _ROWS:
        at, each = _ROWS[kind]
        return len(inside) == at + 4 + each * _number(inside, at)
    if kind == b"sgpd":  # Its second version, whose rows are two bytes each.
        return (_number(inside, 0) == 1 << 24 and bytes(inside[4:8]) in _GROUPS
                and _number(inside, 8) == 2 and len(inside) == 16 + 2 * _number(inside, 12))
    if kind == b"sbgp":
        return (_number(inside, 0) == 0 and bytes(inside[4:8]) in _GROUPS
                and len(inside) == 12 + 8 * _number(inside, 8))
    return True


def _only(
    piece: memoryview, *needed: bytes, beside: frozenset[bytes] = frozenset(),
) -> dict[bytes, memoryview]:
    """The boxes of `piece`: each of `needed`, perhaps some of `beside`, none twice, no other."""
    found: dict[bytes, memoryview] = {}
    for kind, inside in _boxes(piece):
        _require(kind not in found and (kind in needed or kind in beside))
        _require(_is_as_long_as_it_says(kind, inside))
        found[kind] = inside
    _require(all(kind in found for kind in needed))
    return found


def _timeless(box: memoryview) -> int:
    """Where a header goes on after its two dates, which have to be empty; 8 or 4 bytes each."""
    wide = 8 if _number(box, 0, 1) == 1 else 4
    _require(not any(box[4:4 + 2 * wide]))
    return 4 + 2 * wide


def _lasts(movie: memoryview) -> float:
    at = _timeless(movie)
    scale = _number(movie, at)
    _require(scale > 0)
    return _number(movie, at + 4, 8 if _number(movie, 0, 1) == 1 else 4) / scale


def _upright(track: memoryview) -> tuple[int, int]:
    """The size the film is seen at."""
    _timeless(track)
    width, height = _number(track, len(track) - 8) >> 16, _number(track, len(track) - 4) >> 16
    _require(width > 0 and height > 0)
    turned = _number(track, len(track) - 44) == 0  # Its first number is a cosine.
    return (height, width) if turned else (width, height)


def _units(setup: memoryview, at: int, many: int, allowed: frozenset[int], *, hevc: bool) -> int:
    """Where `many` units of a setup end, each of which has to be an allowed one."""
    for _ in range(many):
        size = _number(setup, at, 2)
        _require(size > 0 and _unit(setup, at + 2, hevc=hevc) in allowed)
        at += 2 + size
    return at


def _unit(piece: memoryview, at: int, *, hevc: bool) -> int:
    first = _number(piece, at, 1)
    return first >> 1 & 63 if hevc else first & 31


def _avc(setup: memoryview) -> tuple[str, int]:
    """What the setup of H.264 calls itself, and how many bytes tell a unit's length."""
    at = _units(setup, 6, _number(setup, 5, 1) & 31, frozenset({7}), hevc=False)
    at = _units(setup, at + 1, _number(setup, at, 1), frozenset({8}), hevc=False)
    # The high profiles say their depth in four more bytes, the last of which counts more units.
    _require(at == len(setup) or (at + 4 == len(setup) and _number(setup, at + 3, 1) == 0))
    return f"avc1.{bytes(setup[1:4]).hex().upper()}", (_number(setup, 4, 1) & 3) + 1


def _hevc(setup: memoryview) -> tuple[str, int]:
    """The same for HEVC."""
    at = 23
    for _ in range(_number(setup, 22, 1)):
        kind = _number(setup, at, 1) & 63
        at = _units(setup, at + 3, _number(setup, at + 1, 2), frozenset({kind} & {32, 33, 34}),
                    hevc=True)
    _require(at == len(setup))
    profile, fits = _number(setup, 1, 1), _number(setup, 2)
    parts = [("", "A", "B", "C")[profile >> 6] + str(profile & 31),
             f"{int(f'{fits:032b}'[::-1], 2):X}",
             f"{'H' if profile >> 5 & 1 else 'L'}{_number(setup, 12, 1)}",
             *(f"{byte:X}" for byte in bytes(setup[6:12]).rstrip(b'\0'))]
    return ".".join(["hvc1", *parts]), (_number(setup, 21, 1) & 3) + 1


def _entry(described: memoryview) -> tuple[bytes, memoryview]:
    """The one kind of sample a track has."""
    _require(_number(described, 0, 8) == 1)
    entries = list(_boxes(described[8:]))
    _require(len(entries) == 1)
    return entries[0]


def _picture(described: memoryview) -> tuple[str, bytes, int]:
    """What a picture track is encoded with, its kind and how many bytes tell a unit's length."""
    kind, entry = _entry(described)
    _require(kind in _PICTURE_UNITS)
    # Room for a maker's mark, and for the name of what encoded it.
    _require(not any(entry[8:24]) and not any(entry[42:74]))
    setup = b"avcC" if kind == b"avc1" else b"hvcC"
    inside = _only(entry[78:], setup, beside=_LOOKS)
    # Colours by number; the other form is a whole profile, with its maker and date.
    _require(b"colr" not in inside or inside[b"colr"][:4] == b"nclx")
    codec, wide = (_avc if kind == b"avc1" else _hevc)(inside[setup])
    return codec, kind, wide


def _descriptor(piece: memoryview, tag: int) -> tuple[memoryview, int]:
    """What follows the head of the descriptor `piece` begins with, and how much of it is its."""
    _require(_number(piece, 0, 1) == tag)
    at, size = 1, 0
    for _ in range(4):
        byte = _number(piece, at, 1)
        at, size = at + 1, size << 7 | byte & 127
        if byte < 128:
            break
    _require(at + size <= len(piece))
    return piece[at:], size


def _sound(described: memoryview) -> tuple[str, int]:
    """What a sound track is encoded with, and how large a sample of it can be."""
    kind, entry = _entry(described)
    _require(kind == b"mp4a" and not any(entry[8:16]))  # Its older form, and no maker's mark.
    told = _only(entry[28:], b"esds", beside=frozenset({b"btrt"}))[b"esds"]
    stream, _ = _descriptor(told[4:], 3)
    encoded, _ = _descriptor(stream[3:], 4)
    _require(_number(stream, 2, 1) == 0 and _number(encoded, 0, 1) == _AAC)
    setup, size = _descriptor(encoded[13:], 5)
    _require(size <= _MOST_SOUND_SETUP and setup[size:] == _SOUND_ENDS)
    bits, left = int.from_bytes(setup[:size], "big"), 8 * size

    def _next(many: int) -> int:
        nonlocal left
        left -= many
        _require(left >= 0)
        return bits >> left & (1 << many) - 1

    how = _next(5)
    if how == 31:
        how = 32 + _next(6)
    if _next(4) == 15:  # A rate of its own.
        _next(24)
    channels = _CHANNELS.get(_next(4), 0)
    _require(channels > 0)
    return f"mp4a.40.{how}", _MOST_SOUND * channels


def _sizes(table: dict[bytes, memoryview]) -> list[int]:
    """The size of each sample; a film whose samples are all of one size says it once."""
    sizes = table[b"stsz"]
    each, many = _number(sizes, 4), _number(sizes, 8)
    _require(many <= _MOST_UNITS and len(sizes) == 12 + (0 if each else 4 * many))
    if each:
        return [each] * many
    return [_number(sizes, 12 + 4 * n) for n in range(many)]


def _starts(table: dict[bytes, memoryview], sizes: list[int]) -> Iterator[int]:
    """Where in the file each sample begins."""
    wide = 8 if b"co64" in table else 4
    chunks, runs = table[b"co64" if wide == 8 else b"stco"], table[b"stsc"]
    many, last = _number(chunks, 4), _number(runs, 4)
    at_sample = 0
    for run in range(last):
        first, held = _number(runs, 8 + 12 * run), _number(runs, 12 + 12 * run)
        until = _number(runs, 20 + 12 * run) if run + 1 < last else many + 1
        for chunk in range(first, until):
            at = _number(chunks, 8 + wide * (chunk - 1), wide)
            for _ in range(held):
                _require(at_sample < len(sizes))
                yield at
                at += sizes[at_sample]
                at_sample += 1
    _require(at_sample == len(sizes))


def _pictures_only(
    film: memoryview, table: dict[bytes, memoryview], sizes: list[int], kind: bytes, wide: int,
) -> None:
    """Every unit is a picture or its setup, and a player can begin where the film says so."""
    allowed, hevc, begins = _PICTURE_UNITS[kind], kind == b"hvc1", None
    if b"stss" in table:
        said = table[b"stss"]
        begins = {_number(said, 8 + 4 * n) for n in range(_number(said, 4))}
    left = _MOST_UNITS
    samples = zip(_starts(table, sizes), sizes, strict=True)
    for number, (start, size) in enumerate(samples, start=1):
        at, end, units = start, start + size, set()
        while at < end:
            length = _number(film, at, wide)
            units.add(_unit(film, at + wide, hevc=hevc))
            left -= 1
            _require(length > 0 and left >= 0)
            at += wide + length
        _require(at == end and units <= allowed)
        _require(hevc or _BEGINS in units or (begins is not None and number not in begins))


def streamed_and_cut(data: bytes) -> bool:
    """Whether a film written in pieces, as for streaming, says where to begin or to stop. The tool
    passes over that there, unlike in a whole one, and what was cut away would play. Raises
    `UncleanError` for a broken one."""
    if b"moof" not in data:
        return False
    parts = list(_boxes(memoryview(data)))
    if all(kind != b"moof" for kind, _ in parts):  # Only its pictures hold those letters.
        return False
    tracks = [track for kind, movie in parts if kind == b"moov"
              for name, track in _boxes(movie) if name == b"trak"]
    for edits in (inside for track in tracks for name, inside in _boxes(track) if name == b"edts"):
        for name, rows in _boxes(edits):
            _require(name == b"elst" and _is_as_long_as_it_says(name, rows))
            wide = 8 if _number(rows, 0, 1) else 4
            for at in range(8, len(rows), 2 * wide + 4):
                begins = _number(rows, at + wide, wide)
                waits = begins == (1 << 8 * wide) - 1  # Nothing is shown for a while.
                if not waits and (begins or _number(rows, at, wide)):
                    return True
    return False


def read_back(data: bytes) -> FilmFacts:
    """What a film is that holds one picture track, at most one of sound, and nothing else that
    anybody wrote. Raises `UncleanError` for every other."""
    film = memoryview(data)
    parts = [(kind, inside) for kind, inside in _boxes(film) if kind != b"free" or len(inside)]
    # Its index comes first, so that it plays before all of it is there.
    _require([kind for kind, _ in parts] == [b"ftyp", b"moov", b"mdat"])
    (_, brands), (_, movie), (_, media) = parts
    _require(all(bytes(brands[at:at + 4]) in _BRANDS for at in (0, *range(8, len(brands), 4))))
    tracks = [inside for kind, inside in _boxes(movie) if kind == b"trak"]
    about = [(kind, inside) for kind, inside in _boxes(movie) if kind != b"trak"]
    _require(sorted(kind for kind, _ in about) in ([b"mvhd"], [b"mvhd", b"udta"]))
    facts, codecs, held = dict(about), {}, 0
    _require(facts.get(b"udta", _NO_NOTES) == _NO_NOTES)
    _require(_is_as_long_as_it_says(b"mvhd", facts[b"mvhd"]))
    size = (0, 0)
    for track in tracks:
        track_boxes = _only(track, b"tkhd", b"mdia", beside=frozenset({b"edts"}))
        if b"edts" in track_boxes:
            _only(track_boxes[b"edts"], b"elst")
        inside = _only(track_boxes[b"mdia"], b"mdhd", b"hdlr", b"minf")
        _timeless(inside[b"mdhd"])
        _require(_number(inside[b"mdhd"], len(inside[b"mdhd"]) - 4, 2) == _NO_LANGUAGE)
        what = _HANDLERS.get(bytes(inside[b"hdlr"]))
        _require(what is not None and what not in codecs)
        about_media = _only(inside[b"minf"], b"vmhd" if what == "video" else b"smhd", b"dinf",
                            b"stbl")
        _require(_only(about_media[b"dinf"], b"dref")[b"dref"] == _IN_THIS_FILE)
        table = _only(about_media[b"stbl"], b"stsd", b"stts", b"stsc", b"stsz", beside=_TABLES)
        _require((b"stco" in table) != (b"co64" in table))
        sizes = _sizes(table)
        _require(b"sdtp" not in table or len(table[b"sdtp"]) == 4 + len(sizes))
        held += sum(sizes)
        if what == "video":
            codecs[what], kind, wide = _picture(table[b"stsd"])
            _pictures_only(film, table, sizes, kind, wide)
            size = _upright(track_boxes[b"tkhd"])
        else:
            _timeless(track_boxes[b"tkhd"])
            codecs[what], most = _sound(table[b"stsd"])
            _require(all(size <= most for size in sizes))  # Else it is no sound.
    # And no byte between or behind the samples.
    _require("video" in codecs and held == len(media))
    return FilmFacts(*size, _lasts(facts[b"mvhd"]), ",".join(
        codecs[what] for what in ("video", "sound") if what in codecs))
