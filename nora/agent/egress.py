"""Guard outbound text. Optional checks distinguish coordinates in replies from identifiers at every
exit. Credentials and doctrine remain protected regardless of that switch. Fails closed: a blocked
reply costs one silent turn, a leak cannot be recalled. Bare digit runs (prices, dates) never
match."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import lru_cache

from ..doctrine.loader import Doctrine
from ..domain.cards import CELL_END
from ..domain.prompt import escape_attr, undash
from ..memory import (
    corpus_kept_from,
    corpus_kept_from_outside,
    internal_corpus,
    internal_rows,
    portal_corpus,
)
from .markdown import strip_markdown

# Match the directory's leading plus and 6 to 15 digits, allowing separators. Use ASCII boundaries
# because Unicode word boundaries can miss numbers next to CJK text.
_WS = re.compile(r"\s+")

log = logging.getLogger("nora.guards")

# Separators between digits: space, dot, brackets, slash, comma, a minus sign and
# every dash from U+2010 to U+2015 (hyphen, non-breaking, figure, en, em, bar).
_SEP = r"[\s.()\-/,\u2010-\u2015\u2212]"
_E164 = re.compile(rf"\+[0-9](?:{_SEP}*[0-9]){{5,14}}(?![0-9])")

# An ACI/PNI. A bare UUID is never something the group needs said out loud —
# it is an identifier only Nora ever sees, which is exactly why it leaking
# would be hers to have leaked. ASCII neighbours, as above.
_UUID = re.compile(
    r"(?<![0-9A-Za-z_])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![0-9A-Za-z_])"
)

# Conventional secret prefixes. Cheap to check and unambiguous when they hit.
_KEYLIKE = re.compile(r"(?<![0-9A-Za-z_])(?:sk|pk|api|ghp|gho|xox[abps])[-_][A-Za-z0-9_-]{16,}")

# Identifiers first, so that when a reply carries both a number and the word
# `claude`, `nora_egress_blocks_total{kind}` names the exposure that would have
# mattered. Both are blocked either way; only the label differs.
_IDENTIFIER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("phone", _E164),
    ("uuid", _UUID),
    ("keylike", _KEYLIKE),
)

# Repeat the argument pattern here to avoid a circular import. Check replies because tools can
# supply coordinates. Even an out-of-range pair can leak.
_DEC = r"-?[0-9]{1,3}\.[0-9]+"
_LABEL = r"(?:lat(?:itude)?|lng|lon(?:gitude)?|[緯纬經经]度)"
# A compass letter or a degree sign after a decimal: `22.41N`, `114.12°E`.
_SUFFIX = r"°?(?:(?-i:[NSEW])(?![A-Za-z]))?"
# Require three integer or fractional digits on one side to spare times, scores and versions.
_WIDE = rf"-?(?:[0-9]{{1,3}}\.[0-9]{{3,}}|[0-9]{{3}}\.[0-9]+){_SUFFIX}"
_NARROW = rf"{_DEC}{_SUFFIX}"
# Between the two elements, at least one separator or label: a dot is not one, so
# `2026.10.22` (a date) is not a pair. The outer ends are not part of a longer
# number or a version (`1.2.3.4`), but a sentence's full stop is still allowed.

# Markdown's marks around an element. With a space on both sides they are none: `3.14159 * 2.5`.
_MARKS = r"(?:(?<!\s)(?>[*_~`]+)|(?<=\s)(?>[*_~`]+)(?!\s))"
_JOIN = rf"{_MARKS}?(?:[\s,;:/|=()\[\]]|{_LABEL})(?:[\s,;:/|=()\[\]]|{_LABEL}|{_MARKS})*"
_COORD_PAIR = re.compile(
    rf"(?<![0-9])(?<![0-9]\.)(?:{_WIDE}{_JOIN}{_NARROW}|{_NARROW}{_JOIN}{_WIDE})(?![0-9])(?!\.[0-9])",
    re.IGNORECASE,
)
# A comma or slash between two decimals whose integer parts both have two digits
# is a pair even without a wide element. A bare space is not enough here: a
# space-joined pair of two-digit decimals (a time or a score) stays clear.
_TWO_DIGIT = rf"-?[0-9]{{2,3}}\.[0-9]+{_SUFFIX}"
_COORD_PAIR_TWO = re.compile(
    rf"(?<![0-9])(?<![0-9]\.){_TWO_DIGIT}[*_~`]*\s*[,;/|]\s*[*_~`]*{_TWO_DIGIT}(?![0-9])(?!\.[0-9])",
    re.IGNORECASE,
)
# Uppercase bearings identify even narrow pairs. A lone precise decimal needs a degree sign because
# W and E can denote units or exponents.
_BEARING_MARK = r"(?:\s?°\s?|)[NSEW](?![0-9A-Za-z])"
_BEARING = rf"-?[0-9]{{1,3}}\.[0-9]+{_BEARING_MARK}"
_COORD_BEARING_PAIR = re.compile(rf"(?<![0-9])(?<![0-9]\.){_BEARING}[\s,;/|]+{_BEARING}")
_COORD_BEARING_SINGLE = re.compile(
    r"(?<![0-9])(?<![0-9]\.)-?[0-9]{1,3}\.[0-9]{3,}\s?°\s?[NSEW](?![0-9A-Za-z])"
)

# One number of a position: two decimals or more, or degrees and minutes. Every run in these is
# bounded, so the time stays linear.
_NEAR = r"[\s*_~`]{0,6}"
_WAY = r"(?:[NSEW]|(?i:north|south|east|west))(?![A-Za-z])"
_MINUTES = (r"[0-9]{1,3}\s?[°º˚]\s?[0-9]{1,2}(?:\.[0-9]{1,6})?\s?['\u2019\u2032]"
            r"(?:\s?[0-9]{1,2}(?:\.[0-9]{1,6})?\s?(?:[\"\u201d\u2033]|['\u2019\u2032]{2}))?")
_NUMBER = re.compile(
    rf"(?<![0-9])(?<![0-9]\.)(?:(?P<minutes>{_MINUTES})|-?[0-9]{{1,3}}\.(?P<fine>[0-9]{{2,}}))"
    rf"(?:{_NEAR}(?P<degree>[°º˚]|(?i:degrees?|deg\b\.?)))?")
_WAY_BEFORE = re.compile(rf"(?<![A-Za-z])({_WAY}):?{_NEAR}\Z")
_WAY_AFTER = re.compile(rf"{_NEAR}({_WAY})")
_BETWEEN = re.compile(
    rf"(?:[\s,;:/|()*_~`.\u00b7\u2013\u2014-]|and\b|by\b|{_WAY}|(?P<label>{_LABEL}))*",
    re.IGNORECASE)
_LONGEST_BETWEEN = 36


@dataclass(frozen=True)
class _Element:
    """A number with the ways that stand beside it. One of the two may belong to a neighbour, or to
    the words before it, as in `Exit E 1.234 N`, so neither is taken for the only one."""

    start: int
    end: int
    span: tuple[int, int]
    ways: str
    minutes: bool
    exact: bool

    @classmethod
    def of(cls, text: str, number: re.Match[str]) -> _Element:
        before = _WAY_BEFORE.search(text[max(0, number.start() - 16):number.start()])
        after = _WAY_AFTER.match(text, number.end())
        ways = "".join(way[1][0].upper() for way in (before, after) if way)
        # `North 12.50, East 13.00` are scores: without more decimals or a degree sign, no position.
        exact = bool(number["minutes"] or number["degree"] or len(number["fine"]) >= 3)
        start = number.start() - (len(before[0]) if before and not after else 0)
        return cls(number.start(), number.end(), (start, after.end() if after else number.end()),
                   ways, bool(number["minutes"]), exact)

    def completes(self, other: _Element, between: str) -> bool:
        """Whether the two are one position, one north or south and one east or west."""
        if len(between) > _LONGEST_BETWEEN or not (found := _BETWEEN.fullmatch(between)):
            return False
        if self.minutes and other.minutes:
            return bool(self.ways or other.ways)
        crossing = any((a in "NS") != (b in "NS") for a in self.ways for b in other.ways)
        return crossing and bool(found["label"] or self.exact or other.exact)


class _Bearings:
    """Every position of two such numbers side by side, and each in minutes with a letter. It
    answers like a compiled pattern."""

    @staticmethod
    def _spans(text: str) -> Iterator[tuple[int, int]]:
        last: _Element | None = None
        held: tuple[int, int] | None = None
        for number in _NUMBER.finditer(text):
            now = _Element.of(text, number)
            joined = last is not None and last.completes(now, text[last.end:now.start])
            if joined and last is not None:
                held = (held[0] if held else last.span[0], now.span[1])
            else:
                if held:
                    yield held
                held = now.span if now.minutes and now.ways else None
            last = now
        if held:
            yield held

    def search(self, text: str) -> tuple[int, int] | None:
        return next(self._spans(text), None)

    def sub(self, to: str, text: str) -> str:
        parts, last = [], 0
        for start, end in self._spans(text):
            parts += [text[last:max(start, last)], to]
            last = end
        return "".join((*parts, text[last:]))


# A labelled decimal on its own: `lat: 22.410`, `LNG = 114.124`.
_COORD_LABELLED = re.compile(
    rf"(?<![0-9A-Za-z])(?<![0-9A-Za-z]_){_LABEL}[\s:=/|()\[\]*_~`\"'.\u2013\u2014]*{_DEC}",
    re.IGNORECASE,
)
# After a labelled latitude, `long` is a longitude and no length.
_COORD_LAT_LONG = re.compile(
    rf"(?<![A-Za-z])lat(?:itude)?[\s:=.*_~`]{{0,8}}{_DEC}[\s,;/|*_~`]{{0,8}}long[\s:=.*_~`]{{0,8}}{_DEC}",
    re.IGNORECASE)
# `long` is not in `_LABEL` (it would take `long: 5.5`, a length, as a coordinate).
# It is a label only with `:` or `=`, and only a value of three decimals is one.
_COORD_LONG = re.compile(r"(?<![0-9A-Za-z_])long\s*[:=]\s*-?[0-9]{1,3}\.[0-9]{3,}", re.IGNORECASE)
# The Cantonese form: 北緯 (north latitude), 南緯, 東經 (east longitude), 西經. The
# words name a coordinate, so a decimal after one is not ordinary chat.
_COORD_HEMISPHERE = re.compile(rf"(?:[北南][緯纬]|[東东西][經经])\s*{_DEC}")

# Tool results may carry coordinates internally. Replies also have to check for coordinate pairs.
_COORD_PATTERNS = (
    _Bearings(), _COORD_LAT_LONG,
    _COORD_PAIR, _COORD_PAIR_TWO, _COORD_BEARING_PAIR, _COORD_BEARING_SINGLE,
    _COORD_LABELLED, _COORD_LONG, _COORD_HEMISPHERE,
)
_REPLY_PATTERNS = (*_IDENTIFIER_PATTERNS, *(("coordinate", p) for p in _COORD_PATTERNS))
#: One of these is in all that a coordinate pattern takes, so a text without them needs none.
_DECIMAL = re.compile(r"[0-9]\.[0-9]|[0-9]\s?[°º˚]")
LOCATION_WITHHELD = "[location withheld]"
_MIN_SPAN = 40
_MARKDOWN = str.maketrans("", "", "*_~`#")
_EDGE_MARKS = " .,:;!?'\"\u2018\u2019\u201c\u201d\u2026"

#: Variation selectors (U+FE00..U+FE0F and U+E0100..U+E01EF): they change how a
#: glyph is drawn, never what it says.
_VARIATION_RANGES = (("\ufe00", "\ufe0f"), ("\U000e0100", "\U000e01ef"))
#: Categories a reader does not see: format characters (`Cf`) and the combining
#: marks (`Mn`, `Me`, `Mc`) that sit on a base letter.
_INVISIBLE_CATEGORIES = frozenset({"Cf", "Mn", "Me", "Mc"})


def _canonical(text: str, *, split: bool = False) -> str:
    """IDs use split=False so NFKD cannot fold accented letters into ASCII for lookarounds."""
    if text.isascii():
        return text
    text = text.translate(_DEGREE_SIGNS)
    return _BEYOND_ASCII.sub(
        lambda run: "".join(map(_seen, run[0])),
        unicodedata.normalize("NFKD" if split else "NFKC", text))


#: Written for a degree sign, and lost when the text is normalised.
_DEGREE_SIGNS = str.maketrans("º˚", "°°")
_BEYOND_ASCII = re.compile(r"[^\x00-\x7f]+")


@lru_cache(maxsize=4096)
def _seen(ch: str) -> str:
    """A character as a reader takes it: nothing for an invisible one, a digit as its value."""
    category = unicodedata.category(ch)
    if category in _INVISIBLE_CATEGORIES or any(lo <= ch <= hi for lo, hi in _VARIATION_RANGES):
        return ""
    return str(unicodedata.decimal(ch)) if category == "Nd" else ch


def _first_match(
    text: str, patterns: tuple[tuple[str, re.Pattern[str] | _Bearings], ...],
) -> str | None:
    if not text:
        return None
    text = _canonical(text)
    decimal = _DECIMAL.search(text) is not None
    for kind, pattern in patterns:
        if (decimal or kind != "coordinate") and pattern.search(text):
            return kind
    return None


def scan_identifiers(text: str, *, content_checks: bool = True) -> str | None:
    """Check identifiers even where coordinates are intentional. None means no identifier
    matched."""
    return _first_match(text, _IDENTIFIER_PATTERNS if content_checks else (("keylike", _KEYLIKE),))


def scan_reply(text: str, *, content_checks: bool = True) -> str | None:
    """Also check replies for coordinates. None means the text is safe to send."""
    return (
        _first_match(text, _REPLY_PATTERNS)
        if content_checks
        else scan_identifiers(text, content_checks=False)
    )


def _normalize(text: str) -> str:
    """Collapse whitespace so a reflowed paste still matches (leak detection only)."""
    return _WS.sub(" ", text).strip()


def _unmarked(text: str) -> str:
    """`text` without Markdown delimiters: a line is kept as it was read, a draft as written."""
    return _normalize(text.translate(_MARKDOWN))


def has_coordinates(text: str) -> bool:
    """Whether `mask_coordinates` would withhold something of `text`."""
    return any(p.search(form) for form in dict.fromkeys((text, _canonical(text)))
               for p in _COORD_PATTERNS)


_CELL_NUMBER = rf"(-?[0-9]{{1,3}}\.[0-9]{{3,}}){_SUFFIX}"
_CELL_PAIR = re.compile(rf"(?<=\n){_CELL_NUMBER}(?={CELL_END}{_CELL_NUMBER}\n)")


def has_position(lines: tuple[str, str]) -> bool:
    """Whether a card names a position, by its `card_lines` as written and as drawn: in one of its
    lines as prose would, or in two cells side by side that are a latitude and a longitude to three
    decimals or more."""
    if any(map(has_coordinates, dict.fromkeys(lines))):
        return True
    return any(min(pair) <= 90 and max(pair) <= 180 for pair in (
        (abs(float(m[1])), abs(float(m[2])))
        for form in dict.fromkeys(lines) for m in _CELL_PAIR.finditer(f"\n{_canonical(form)}\n")))


def mask_coordinates(text: str) -> str:
    """Withhold the coordinate forms recognized by the reply scan."""
    if not any(_DECIMAL.search(form) for form in (text, _canonical(text))):
        return text
    for pattern in _COORD_PATTERNS:
        text = pattern.sub(LOCATION_WITHHELD, text)
    canonical = _canonical(text)
    if any(pattern.search(canonical) for pattern in _COORD_PATTERNS):
        for pattern in _COORD_PATTERNS:
            canonical = pattern.sub(LOCATION_WITHHELD, canonical)
        return canonical
    return text


def released(text: str, screen: Callable[[str], str | None]) -> str | None:
    """`text` with its coordinates masked, or None where `screen` stops what is left."""
    masked = mask_coordinates(text)
    return None if screen(masked) else masked


def text_fragments(value: object) -> Iterator[str]:
    """Yield text from JSON-shaped content without its serialization escapes."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, member in value.items():
            yield from text_fragments(key)
            yield from text_fragments(member)
    elif isinstance(value, (list, tuple)):
        for member in value:
            yield from text_fragments(member)


def internal_span(text: str, *, drawn: str | None = None, said: str = "") -> str | None:
    """Recognize a verbatim span of internal graph content from this pass. `drawn` is what a
    reader sees of `text`, where that is more than its Markdown removed. The words of `said`
    the room has already read."""
    return _exposed(text, internal_corpus(), drawn=drawn, own=said)


def rows_behind(text: str, *, drawn: str | None = None, said: str = "") -> tuple[str, ...]:
    """The ids of the rows whose words `internal_span` finds in `text`."""
    # `said` is long and read anew for each row, so it is asked only about the rows that match.
    return tuple(dict.fromkeys(
        row for words, row in internal_rows().items()
        if _exposed(text, held := frozenset((words,)), drawn=drawn)
        and _exposed(text, held, drawn=drawn, own=said)))


def kept_from(text: str, *, location: bool, asked: str) -> str | None:
    """Recognize a verbatim span of what this pass read and another group room, with location
    enabled or not, may not hear. Words of the message that `asked` are the asker's to pass on."""
    return _exposed(text, corpus_kept_from(location=location), own=asked)


def kept_in_portal(text: str, *, but: str) -> str | None:
    """Recognize a verbatim span of what this portal pass was shown, the words of `but` aside."""
    return _exposed(text, portal_corpus(), own=but)


def _exposed(
    text: str, corpus: frozenset[str], *, drawn: str | None = None, own: str = "",
) -> str | None:
    if not text or not corpus:
        return None
    spans = _Spans((
        _normalize(_canonical(undash(form), split=True))
        for row in corpus for form in (row, strip_markdown(row))
    ), _MIN_SPAN)
    theirs = _unmarked(_canonical(undash(own), split=True))
    for form in (text, strip_markdown(text) if drawn is None else drawn):
        if spans.first(_normalize(_canonical(undash(form), split=True)), but=theirs) is not None:
            return "internal_exposure"
    return None


def scan_outside(text: str, *, content_checks: bool = True) -> str | None:
    """Screen model-written text before handing it to an outside client."""
    return (_exposed(text, corpus_kept_from_outside())
            or scan_identifiers(text, content_checks=content_checks))


# Member text is XML-escaped, so literal transcript tags indicate leaked prompt markup.
_TRANSCRIPT_TAG = re.compile(r"<(?:m\s+n|message\s+message_number)\s*=")


class LeakGuard:
    """Reject the canary, transcript markup and verbatim doctrine spans at least min_span long.
    Exclude runtime context because configuration values such as the display name are quotable."""

    def __init__(self, doctrine: Doctrine, canary: str, min_span: int = _MIN_SPAN) -> None:
        self._canary = canary
        self._canon_canary = _canonical(canary, split=True)
        protected = doctrine.doctrine_text
        for section in doctrine.sections:
            if section.name == "identity":
                for key in ("display_name", "source_repository"):
                    value = section.metadata.get(key)
                    if isinstance(value, str):
                        protected = protected.replace(f' {key}="{escape_attr(value)}"', "")
        # Match the reply's dialect: replies lose Markdown syntax and em dashes become commas, so a
        # verbatim recital straddling either would miss a raw haystack.
        haystacks = (_normalize(undash(strip_markdown(protected))), _normalize(undash(protected)))
        self._spans = _Spans(haystacks, min_span)
        # The same two haystacks in canonical form, for the canonical candidate
        # (`check`): a zero-width character inside a verbatim span is not a
        # different span.
        self._canon_spans = _Spans((_canonical(h, split=True) for h in haystacks), min_span)

    def check(self, text: str) -> str | None:
        if not text:
            return None
        # Both forms are checked, the text as given and its canonical form, so a
        # canary or a verbatim span with an invisible character or a full-width
        # digit inside it still matches, and the original-form check is kept.
        canon = _canonical(text, split=True)
        if (self._canary and self._canary in text) or (
            self._canon_canary and self._canon_canary in canon
        ):
            return "canary"
        if _TRANSCRIPT_TAG.search(text) or _TRANSCRIPT_TAG.search(canon):
            return "prompt_markup"
        for candidate, spans in (
            (_normalize(text), self._spans), (_normalize(canon), self._canon_spans),
        ):
            span = spans.first(candidate)
            if span is not None:
                log.error("doctrine_leak_blocked: verbatim span %r", span[:60])
                return "doctrine_span"
        return None


class _Spans:
    """Finds spans of `min_span` characters that a text shares with one of `haystacks`. Any such
    span holds a whole block of half its length, so only the blocks are looked for at each place."""

    def __init__(self, haystacks: Iterable[str], min_span: int) -> None:
        self._haystacks = tuple(h for h in haystacks if len(h) >= min_span)
        self._min_span, self._size = min_span, max(1, min_span // 2)
        self._blocks = frozenset(
            h[at:at + self._size] for h in self._haystacks
            for at in range(0, len(h) - self._size + 1, self._size))

    def first(self, candidate: str, *, but: str = "") -> str | None:
        """The first `min_span` window of `candidate` that a haystack holds verbatim and `but` does
        not, marks at its ends aside."""
        last, size = len(candidate) - self._min_span, self._size
        if last < 0 or not self._blocks:
            return None
        starts = {start for at in range(len(candidate) - size + 1)
                  if candidate[at:at + size] in self._blocks
                  for start in range(max(0, at - self._min_span + size), min(at, last) + 1)}
        refused: set[str] = set()
        for start in sorted(starts):
            span = candidate[start:start + self._min_span]
            if span not in refused:
                if _unmarked(span).strip(_EDGE_MARKS) not in but and any(
                        span in haystack for haystack in self._haystacks):
                    return span
                refused.add(span)
        return None
