"""Configuration, finding dataclass, text normalisation, and decode layers."""

from __future__ import annotations

import base64
import hashlib
import html
import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from urllib.parse import unquote_plus

_SCRIPTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

PASS, FAIL, ERROR = 0, 1, 2

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
ALLOWLIST_PATH = ".githooks/pii-allowlist.txt"
PLACEHOLDER_SOURCE = "identity.example.toml"
DEFAULT_DENYLIST = os.path.join("~", ".config", "nora", "pii-denylist.txt")


class ConfigError(Exception):
    pass


def _env_int(name: str, default: int) -> int:
    """A positive integer from the environment. A malformed value is a"""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    if not re.fullmatch(r"[0-9]+", raw) or int(raw) <= 0:
        raise ConfigError(f"{name}={raw!r} is not a positive integer")
    return int(raw)


MAX_BYTES = 8 * 1024 * 1024  # replaced by configure() from NORA_PII_MAX_BYTES
PUSH_MAX = 1000  # replaced by configure() from NORA_PII_PUSH_MAX
DECODE_MAX = 32 * 1024 * 1024  # replaced by configure() from NORA_PII_DECODE_MAX
DECODE_PUSH_MAX = 256 * 1024 * 1024  # replaced by configure()


def configure() -> None:
    global MAX_BYTES, PUSH_MAX, DECODE_MAX, DECODE_PUSH_MAX
    MAX_BYTES = _env_int("NORA_PII_MAX_BYTES", 8 * 1024 * 1024)
    PUSH_MAX = _env_int("NORA_PII_PUSH_MAX", 1000)
    DECODE_MAX = _env_int("NORA_PII_DECODE_MAX", 32 * 1024 * 1024)
    DECODE_PUSH_MAX = _env_int("NORA_PII_DECODE_PUSH_MAX", 256 * 1024 * 1024)


# Project identity stays; application identity goes (scrub/README.md). These are the project's
# PUBLIC tokens: the GitHub org and the domain.
PROJECT_IDENTITY = frozenset(
    {"mikeng-io", "mikeng-io".removesuffix("-io"), "mikeng.io", "iam@mikeng.io"}
)
PROJECT_EMAIL_DOMAINS = frozenset({"mikeng.io"})

ACK_TRAILER = "PII-Ack"


# --------------------------------------------------------------------------
# Findings


@dataclass
class Finding:
    status: str  # FAIL | ERROR
    rule: str
    path: str
    line: int
    masked: str
    fid: str
    ackable: bool = True
    note: str = ""
    key: str = ""  # normalised value; never printed
    text: str = ""  # the full line; never printed, only hashed
    state: str = ""  # "", ACKED, CLEARED

    def render(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        tag = self.state or self.status
        extra = f"  ({self.note})" if self.note else ""
        ack = f"  id={self.fid}" if self.ackable else "  (not acknowledgeable)"
        return f"  {tag:<7} {self.rule:<18} {where}  {self.masked}{extra}{ack}"


def finding_id(path: str, line_text: str, *parts: str) -> str:
    """Stable id of ONE finding: path and line, plus the rule and the matched
    value's normalised key, so an acknowledgement covers that finding and not
    its neighbour on the same line."""
    body = "\0".join([path, line_text.rstrip(), *parts])
    return hashlib.sha256(body.encode("utf-8", "surrogateescape")).hexdigest()[:12]


def mask(value: str, *, full: bool = False) -> str:
    n = len(value)
    if full or n <= 5:
        return f"<{n} chars>"
    return f"{value[:2]}…{value[-1]} ({n} chars)"


# --------------------------------------------------------------------------
# Normalisation

# Characters that draw nothing: every format (Cf) character -- zero-width spaces and joiners, bidi
# marks, embeddings and isolates, word joiner and the invisible operators, soft hyphen, Mongolian
# vowel separator, BOM, the Arabic letter mark, the tag block -- plus the combining grapheme
_INVISIBLE = re.compile(
    "[\u00ad\u034f\u0600-\u0605\u061c\u06dd\u070f\u0890\u0891\u08e2\u115f\u1160"
    "\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164"
    "\ufe00-\ufe0f\ufeff\uffa0\ufff9-\ufffb\U000110bd\U000110cd\U00013430-\U0001343f"
    "\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)


def normalise_line(line: str) -> str:
    """NFKC folds full-width digits and letters; invisible characters are
    dropped so one cannot be slipped inside a name or a number. Applied per
    line, so the line count (and every reported line number) is unchanged."""
    return _INVISIBLE.sub("", unicodedata.normalize("NFKC", line))


def normalise_text(text: str) -> str:
    return "\n".join(normalise_line(x) for x in text.split("\n"))


def _match_fold_table() -> dict[int, str]:
    """One character to one character, so offsets survive: every dash-like"""
    t: dict[int, str] = {}
    for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d\u2043":
        t[ord(c)] = "-"
    for cp in (0x00A0, 0x1680, *range(0x2000, 0x200B), 0x202F, 0x205F, 0x3000):
        t[cp] = " "
    for cp in [*range(0x00, 0x09), 0x0B, 0x0C, 0x0D, *range(0x0E, 0x20), 0x7F]:
        t[cp] = " "
    # Cyrillic and Greek letters drawn like Latin ones: (look-alike, Latin) pairs
    confusable = (
        "\u0430a\u0435e\u043eo\u0440p\u0441c\u0443y\u0445x\u0456i"
        "\u0458j\u0455s\u0501d\u051bq\u051dw\u04bbh\u04cfl\u0451e"
        "\u0410A\u0412B\u0415E\u041aK\u041cM\u041dH\u041eO\u0420P"
        "\u0421C\u0422T\u0425X\u0406I\u0408J\u0405S\u0423Y\u0391A"
        "\u0392B\u0395E\u0396Z\u0397H\u0399I\u039aK\u039cM\u039dN"
        "\u039fO\u03a1P\u03a4T\u03a5Y\u03a7X\u03bfo\u03b9i\u03bak"
        "\u03bdv\u03c1p\u03c5u\u03c4t\u03b1a"
    )
    for k, v in zip(confusable[::2], confusable[1::2], strict=True):
        t[ord(k)] = v
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from pii_cjk_fold import FOLD

    t.update(FOLD)
    return t


_MATCH_FOLD: dict[int, str] | None = None


def match_view(text: str) -> str:
    global _MATCH_FOLD
    if _MATCH_FOLD is None:
        _MATCH_FOLD = _match_fold_table()
    return text.translate(_MATCH_FOLD)


def _json_unescape(s: str) -> str:
    """JSON / JavaScript `\\uXXXX` and Python's `\\xNN` and `\\UXXXXXXXX`."""
    out = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)
    out = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), out)
    out = re.sub(
        r"\\U([0-9a-fA-F]{8})",
        lambda m: chr(int(m.group(1), 16)) if int(m.group(1), 16) < 0x110000 else m.group(),
        out,
    )
    try:
        return out.encode("utf-16", "surrogatepass").decode("utf-16")
    except UnicodeError:
        return out


_B64_TOKEN = re.compile(r"[A-Za-z0-9+/_-]{16,}={0,2}")
_HEX_TOKEN = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}){6,}(?![0-9A-Fa-f])")
_SPELLED_AT = re.compile(r"(?i)\s*[\[(]?\s*\bat\b\s*[\])]?\s*")
_SPELLED_DOT = re.compile(r"(?i)\s*[\[(]?\s*\bdot\b\s*[\])]?\s*")
# bounds: decoding is for hiding places, not bulk data
LAYER_SEGMENTS = 64  # encoded segments tried per line
LAYER_BYTES = 256 * 1024  # decoded characters kept per line


def _readable(txt: str) -> bool:
    return bool(txt) and sum(ch.isprintable() or ch in "\t\n\r" for ch in txt) >= 0.9 * len(txt)


def _decode_work(meter, chars: int) -> None:
    if meter is not None:
        meter.add(chars)


def _b64_texts(s: str, meter=None) -> list[str]:
    """Readable text inside base64 / base64url segments (a JWT's payload,"""
    _decode_work(meter, len(s))
    out, tried = [], 0
    for m in _B64_TOKEN.finditer(s):
        _decode_work(meter, len(m.group()))
        for seg in m.group().split("."):
            seg = seg.rstrip("=")
            if len(seg) < 12:
                continue
            tried += 1
            if tried > LAYER_SEGMENTS:
                return out
            raw = seg[: LAYER_BYTES * 4 // 3].replace("-", "+").replace("_", "/")
            raw = raw[: len(raw) - len(raw) % 4] if len(raw) % 4 == 1 else raw
            _decode_work(meter, len(raw))
            try:
                txt = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                continue
            if _readable(txt):
                out.append(txt)
    return out


def _hex_texts(s: str, meter=None) -> list[str]:
    _decode_work(meter, len(s))
    out = []
    for i, m in enumerate(_HEX_TOKEN.finditer(s)):
        if i >= LAYER_SEGMENTS:
            break
        _decode_work(meter, len(m.group()[: LAYER_BYTES * 2]))
        try:
            txt = bytes.fromhex(m.group()[: LAYER_BYTES * 2]).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if _readable(txt) and re.search(r"[A-Za-z]{3}|[^\x00-\x7f]", txt):
            out.append(txt)
    return out


def _strip_marks(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))


def _unquote_plus(cur: str, meter=None) -> str:
    _decode_work(meter, len(cur))
    if not cur.isascii():
        return unquote_plus(cur, errors="replace")
    data = cur.replace("+", " ").encode("ascii")
    parts = data.split(b"%")
    decoded = bytearray(parts[0])
    for part in parts[1:]:
        _decode_work(meter, len(part))
        valid = len(part) >= 2 and all(chr(ch) in "0123456789abcdefABCDEF" for ch in part[:2])
        decoded.extend(bytes.fromhex(part[:2].decode("ascii")) + part[2:] if valid else b"%" + part)
    return bytes(decoded).decode("utf-8", errors="replace")


def decoded_layers(line: str, depth: int = 2, meter=None) -> list[str]:
    """Every spelling of `line` an encoding would hide: JSON unicode escapes, URL percent-encoding,
    HTML entities (with or without the `;`), base64/base64url and hex segments, combining accents,
    and an address spelled out (`name at host dot tld`)."""
    seen = {line}
    layers: list[str] = []
    todo = [line]
    budget = LAYER_BYTES
    for _ in range(depth):
        nxt = []
        for cur in todo:
            cands = []
            if "\\u" in cur or "\\x" in cur or "\\U" in cur:
                _decode_work(meter, len(cur))
                cands.append(_json_unescape(cur))
            if "%" in cur:
                cands.append(_unquote_plus(cur, meter))
            if "&" in cur:
                _decode_work(meter, len(cur))
                cands.append(html.unescape(cur))
            if not cur.isascii():
                _decode_work(meter, len(cur))
                cands.append(_strip_marks(cur))
            if re.search(r"(?i)\bat\b", cur) and re.search(r"(?i)\bdot\b", cur):
                _decode_work(meter, len(cur))
                cands.append(_SPELLED_DOT.sub(".", _SPELLED_AT.sub("@", cur)))
            cands += _b64_texts(cur, meter)
            cands += _hex_texts(cur, meter)
            for c in cands:
                c = normalise_line(c.replace("\n", " "))[:budget]
                if c in seen:
                    continue
                seen.add(c)
                budget -= len(c)
                layers.append(c)
                nxt.append(c)
                if budget <= 0:
                    return layers
        todo = nxt
        if not todo:
            break
    return layers


def digits_of(s: str) -> str:
    return re.sub(r"\D", "", s)


def b64_canonical(s: str) -> str:
    """Standard and URL-safe base64 (and the percent-encoded forms of both)
    collapse to one spelling: url-safe alphabet, no padding."""
    s = s.replace("%2B", "+").replace("%2b", "+").replace("%2F", "/").replace("%2f", "/")
    s = s.replace("%3D", "=").replace("%3d", "=")
    return s.replace("+", "-").replace("/", "_").rstrip("=")


def _decode(data: bytes) -> tuple[str | None, str]:
    """Return `(text, why_not)`; UTF-16 and undecodable bytes are reasons, not skips."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return None, "utf16"
    head = data[:8192]
    if head and head.count(b"\x00") * 4 >= len(head):
        return None, "utf16" if re.search(rb"(?:[\x20-\x7e]\x00){4}", head) else "undecodable"
    if b"\x00" in head:
        return None, "undecodable"
    try:
        return data.decode("utf-8"), ""
    except UnicodeDecodeError:
        return None, "undecodable"
