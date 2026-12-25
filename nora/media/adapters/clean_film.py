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


def _only(
    piece: memoryview, *needed: bytes, beside: frozenset[bytes] = frozenset(),
) -> dict[bytes, memoryview]:
    """The boxes of `piece`: each of `needed`, perhaps some of `beside`, none twice, no other."""
    found: dict[bytes, memoryview] = {}
    for kind, inside in _boxes(piece):
        _require(kind not in found and (kind in needed or kind in beside))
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


def _sound(described: memoryview) -> str:
    kind, entry = _entry(described)
    _require(kind == b"mp4a" and not any(entry[8:16]))  # Its older form, and no maker's mark.
    told = _only(entry[28:], b"esds", beside=frozenset({b"btrt"}))[b"esds"]
    stream, _ = _descriptor(told[4:], 3)
    encoded, _ = _descriptor(stream[3:], 4)
    _require(_number(stream, 2, 1) == 0 and _number(encoded, 0, 1) == _AAC)
    setup, size = _descriptor(encoded[13:], 5)
    _require(size <= _MOST_SOUND_SETUP and setup[size:] == _SOUND_ENDS)
    how = _number(setup, 0, 1) >> 3
    return f"mp4a.40.{how if how != 31 else 32 + (_number(setup, 0, 2) >> 5 & 63)}"


def _sizes(table: dict[bytes, memoryview]) -> list[int]:
    """The size of each sample."""
    sizes = table[b"stsz"]
    each, many = _number(sizes, 4), _number(sizes, 8)
    _require(each == 0 and many <= _MOST_UNITS and len(sizes) == 12 + 4 * many)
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
        held += sum(sizes)
        if what == "video":
            codecs[what], kind, wide = _picture(table[b"stsd"])
            _pictures_only(film, table, sizes, kind, wide)
            size = _upright(track_boxes[b"tkhd"])
        else:
            _timeless(track_boxes[b"tkhd"])
            codecs[what] = _sound(table[b"stsd"])
    # And no byte between or behind the samples.
    _require("video" in codecs and held == len(media))
    return FilmFacts(*size, _lasts(facts[b"mvhd"]), ",".join(
        codecs[what] for what in ("video", "sound") if what in codecs))
