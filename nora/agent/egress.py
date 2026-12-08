"""Check identifiers at every model egress and coordinates in group replies.
Optional content scans default off; credential checks and LeakGuard remain independent.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping

from ..doctrine.loader import Doctrine
from ..domain.prompt import escape_attr
from ..memory import internal_corpus
from .markdown import strip_markdown
from .punctuation import undash

# E.164 as Signal actually presents it: a leading +, then 6 to 15 digits, which is the span
# `Persons` accepts as an E.164 id (`nora.persons._E164`), so every direct address the guard can
# be handed is detected.
_WS = re.compile(r"\s+")

log = logging.getLogger("nora.guards")

# Separators between digits: space, dot, brackets, slash, comma, a minus sign and every dash
# from U+2010 to U+2015 (hyphen, non-breaking, figure, en, em, bar).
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

# Identifiers first, so that when a reply carries both a number and the word `claude`,
# `nora_egress_blocks_total{kind}` names the exposure that would have mattered.
_IDENTIFIER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("phone", _E164),
    ("uuid", _UUID),
    ("keylike", _KEYLIKE),
)

# DEC-156: where_been/where_is results CARRY lat/lng, so a sloppy or injected turn can echo a
# coordinate into a reply.
_DEC = r"-?[0-9]{1,3}\.[0-9]+"
_LABEL = r"(?:lat(?:itude)?|lng|lon(?:gitude)?)"
# A compass letter or a degree sign after a decimal: `22.41N`, `114.12°E`.
_SUFFIX = r"°?(?:(?-i:[NSEW])(?![A-Za-z]))?"
# One element of a pair. `_WIDE` is a longitude's or latitude's width: a three-digit
# integer part (longitude runs to 180) or a fraction of three or more digits. A pair
# needs one of them, so a score, a time or a version (`14.30 16.00`, `3.11, 3.12`)
# is not a coordinate, while `22.41, 114.12` and `1.111 2.222` are.
_WIDE = rf"-?(?:[0-9]{{1,3}}\.[0-9]{{3,}}|[0-9]{{3}}\.[0-9]+){_SUFFIX}"
_NARROW = rf"{_DEC}{_SUFFIX}"
# Between the two elements, at least one separator or label: a dot is not one, so `2026.10.22`
# (a date) is not a pair.
_JOIN = rf"(?:[\s,;:/|=()\[\]]|{_LABEL})+"
_COORD_PAIR = re.compile(
    rf"(?<![0-9])(?<![0-9]\.)(?:{_WIDE}{_JOIN}{_NARROW}|{_NARROW}{_JOIN}{_WIDE})(?![0-9])(?!\.[0-9])",
    re.IGNORECASE,
)
# A comma or slash between two decimals whose integer parts both have two digits is a pair even
# without a wide element.
_TWO_DIGIT = rf"-?[0-9]{{2,3}}\.[0-9]+{_SUFFIX}"
_COORD_PAIR_TWO = re.compile(
    rf"(?<![0-9])(?<![0-9]\.){_TWO_DIGIT}\s*[,;/|]\s*{_TWO_DIGIT}(?![0-9])(?!\.[0-9])",
    re.IGNORECASE,
)
# A bearing on BOTH numbers of a pair is a coordinate whatever the integer width or the
# separator (`22.41°N 73.12°W`, `1.1N, 2.2E`).
_BEARING_MARK = r"(?:\s?°\s?|)[NSEW](?![0-9A-Za-z])"
_BEARING = rf"-?[0-9]{{1,3}}\.[0-9]+{_BEARING_MARK}"
_COORD_BEARING_PAIR = re.compile(rf"(?<![0-9])(?<![0-9]\.){_BEARING}[\s,;/|]+{_BEARING}")
_COORD_BEARING_SINGLE = re.compile(
    r"(?<![0-9])(?<![0-9]\.)-?[0-9]{1,3}\.[0-9]{3,}\s?°\s?[NSEW](?![0-9A-Za-z])"
)

# A labelled decimal on its own: `lat: 22.410`, `LNG = 114.124`.
_COORD_LABELLED = re.compile(
    rf"(?<![0-9A-Za-z_]){_LABEL}[\s:=/|()\[\]]*{_DEC}", re.IGNORECASE,
)
# `long` is not in `_LABEL` (it would take `long: 5.5`, a length, as a coordinate).
_COORD_LONG = re.compile(r"(?<![0-9A-Za-z_])long\s*[:=]\s*-?[0-9]{1,3}\.[0-9]{3,}", re.IGNORECASE)
# The Cantonese form: 北緯 (north latitude), 南緯, 東經 (east longitude), 西經.
_COORD_HEMISPHERE = re.compile(rf"(?:北緯|南緯|東經|西經)\s*{_DEC}")

# The reply scan is the identifier scan PLUS the coordinate forms: identifiers are the floor at
# every exit, and coordinates are a reply-only exposure because DEC-156 puts lat/lng into the
# model's context.
_COORD_PATTERNS = (
    _COORD_PAIR, _COORD_PAIR_TWO, _COORD_BEARING_PAIR, _COORD_BEARING_SINGLE,
    _COORD_LABELLED, _COORD_LONG, _COORD_HEMISPHERE,
)
_REPLY_PATTERNS = (*_IDENTIFIER_PATTERNS, *(("coordinate", p) for p in _COORD_PATTERNS))
LOCATION_WITHHELD = "[location withheld]"
_MIN_SPAN = 40

#: Variation selectors (U+FE00..U+FE0F and U+E0100..U+E01EF): they change how a
#: glyph is drawn, never what it says.
_VARIATION_RANGES = (("\ufe00", "\ufe0f"), ("\U000e0100", "\U000e01ef"))
#: Categories a reader does not see: format characters (`Cf`) and the combining
#: marks (`Mn`, `Me`, `Mc`) that sit on a base letter.
_INVISIBLE_CATEGORIES = frozenset({"Cf", "Mn", "Me", "Mc"})


def _canonical(text: str, *, split: bool = False) -> str:
    """The form every disclosure check compares.

    """
    if text.isascii():
        return text
    out: list[str] = []
    for ch in unicodedata.normalize("NFKD" if split else "NFKC", text):
        category = unicodedata.category(ch)
        if category in _INVISIBLE_CATEGORIES or any(lo <= ch <= hi for lo, hi in _VARIATION_RANGES):
            continue
        out.append(str(unicodedata.decimal(ch)) if category == "Nd" else ch)
    return "".join(out)


def _first_match(text: str, patterns: tuple[tuple[str, re.Pattern[str]], ...]) -> str | None:
    if not text:
        return None
    text = _canonical(text)
    for kind, pattern in patterns:
        if pattern.search(text):
            return kind
    return None


def scan_identifiers(text: str, *, content_checks: bool = True) -> str | None:
    """Return the kind of identifier found, or None if the text carries none.

    """
    return _first_match(text, _IDENTIFIER_PATTERNS if content_checks else (("keylike", _KEYLIKE),))


def scan_reply(text: str, *, content_checks: bool = True) -> str | None:
    """Return the kind of disclosure found, or None if the text is safe to SEND.

    """
    return (
        _first_match(text, _REPLY_PATTERNS)
        if content_checks
        else scan_identifiers(text, content_checks=False)
    )


def _normalize(text: str) -> str:
    """Collapse whitespace so a reflowed paste still matches (leak detection only)."""
    return _WS.sub(" ", text).strip()


def mask_coordinates(text: str) -> str:
    """Withhold the coordinate forms recognized by the reply scan."""
    for pattern in _COORD_PATTERNS:
        text = pattern.sub(LOCATION_WITHHELD, text)
    canonical = _canonical(text)
    if any(pattern.search(canonical) for pattern in _COORD_PATTERNS):
        for pattern in _COORD_PATTERNS:
            canonical = pattern.sub(LOCATION_WITHHELD, canonical)
        return canonical
    return text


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


def internal_span(text: str) -> str | None:
    """Recognize a verbatim span of internal graph content from this pass."""
    if not text:
        return None
    corpus = internal_corpus()
    if not corpus:
        return None
    haystacks = tuple(
        _normalize(_canonical(undash(form), split=True))
        for row in corpus for form in (row, strip_markdown(row))
    )
    for form in (text, strip_markdown(text)):
        candidate = _normalize(_canonical(undash(form), split=True))
        if _verbatim_span(candidate, haystacks, _MIN_SPAN) is not None:
            return "internal_exposure"
    return None


def scan_outside(text: str, *, content_checks: bool = True) -> str | None:
    """Screen model-written text before handing it to an outside client."""
    return internal_span(text) or scan_identifiers(text, content_checks=content_checks)


#: The transcript element's opening tag, `<m n="38" ...>` (`nora.domain.blocks`,
#: `render_row_window` / `render_messages`). A member's body is XML-escaped when
#: rendered, so a literal `<m n=` in her draft can only have come from the
#: PROMPT, never from anything a member wrote. It is the deterministic tell of
#: prose that is her deliberation quoting a transcript row (recovered by the
#: DEC-93 delivery of a turn that ended without `send_reply`); deliberation
#: without one is not caught here.
_TRANSCRIPT_TAG = re.compile(r"<m\s+n\s*=")


class LeakGuard:
    """R-6: no reply carries the canary, a verbatim >=min_span doctrine span, or the prompt's
        own transcript markup (`<m n=...>`).
    """

    def __init__(self, doctrine: Doctrine, canary: str, min_span: int = _MIN_SPAN) -> None:
        self._canary = canary
        self._canon_canary = _canonical(canary, split=True)
        self._min_span = min_span
        # The haystack speaks the SAME dialect as the candidate.
        protected = doctrine.doctrine_text
        for section in doctrine.sections:
            if section.name == "identity":
                for key in ("display_name", "source_repository"):
                    value = section.metadata.get(key)
                    if isinstance(value, str):
                        protected = protected.replace(f' {key}="{escape_attr(value)}"', "")
        self._haystack = _normalize(undash(strip_markdown(protected)))
        self._raw_haystack = _normalize(undash(protected))
        # The same two haystacks in canonical form, for the canonical candidate (`check`): a
        # zero-width character inside a verbatim span is not a different span.
        self._canon_haystack = _canonical(self._haystack, split=True)
        self._canon_raw_haystack = _canonical(self._raw_haystack, split=True)

    def check(self, text: str) -> str | None:
        if not text:
            return None
        # Both forms are checked, the text as given and its canonical form, so a canary or a
        # verbatim span with an invisible character or a full-width digit inside it still
        # matches, and the original-form check is kept.
        canon = _canonical(text, split=True)
        if (self._canary and self._canary in text) or (
            self._canon_canary and self._canon_canary in canon
        ):
            return "canary"
        if _TRANSCRIPT_TAG.search(text) or _TRANSCRIPT_TAG.search(canon):
            return "prompt_markup"
        for candidate, haystacks in (
            (_normalize(text), (self._haystack, self._raw_haystack)),
            (_normalize(canon), (self._canon_haystack, self._canon_raw_haystack)),
        ):
            span = _verbatim_span(candidate, haystacks, self._min_span)
            if span is not None:
                log.error("doctrine_leak_blocked: verbatim span %r", span[:60])
                return "doctrine_span"
        return None


def _verbatim_span(candidate: str, haystacks: Iterable[str], min_span: int) -> str | None:
    """The first `min_span` window of `candidate` that a haystack holds verbatim."""
    if len(candidate) < min_span:
        return None
    for start in range(0, len(candidate) - min_span + 1):
        span = candidate[start:start + min_span]
        if any(span in haystack for haystack in haystacks):
            return span
    return None
