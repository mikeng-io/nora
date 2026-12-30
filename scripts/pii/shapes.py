"""Placeholder shapes, regex detectors, coordinate tables, media GPS, and binary expansion."""

from __future__ import annotations

import bz2
import hashlib
import io
import lzma
import re
import time
import zipfile
import zlib
from dataclasses import dataclass

from pii import normalise as _normalise
from pii.normalise import (
    PROJECT_EMAIL_DOMAINS,
    _decode,
    digits_of,
)

# --------------------------------------------------------------------------
# Placeholder shapes


def placeholder_digits(d: str) -> bool:
    if len(set(d)) <= 2:
        return True
    if re.search(r"(\d)\1{4,}", d):
        return True
    if any(s in d for s in ("1234567", "2345678", "3456789", "9876543", "0123456")):
        return True
    return "55501" in d  # NANP fiction range 555-01xx


_KNOWN_PUBLIC_UUIDS = {
    # uuid.NAMESPACE_DNS/URL/OID/X500 (RFC 4122 appendix C)
    f"6ba7b81{i}9dad11d180b400c04fd430c8"
    for i in range(5)
}


def placeholder_hex(h: str) -> bool:
    h = h.lower()
    if h in _KNOWN_PUBLIC_UUIDS:
        return True
    if re.search(r"([0-9a-f])\1{4,}", h) or h.count("0") >= 12:
        return True
    return any(s in h for s in ("12345678", "abcdef", "deadbeef", "cafebabe", "feedface"))


_JID_DOMAINS_SET = frozenset({"s.whatsapp.net", "c.us", "g.us", "lid"})
_PLACEHOLDER_DOMAINS = ("example.com", "example.org", "example.net", "users.noreply.github.com")
_PLACEHOLDER_TLDS = (".example", ".test", ".invalid", ".localhost", ".local", ".internal")
_ROLE_LOCALS = frozenset(
    {
        "noreply",
        "no-reply",
        "donotreply",
        "support",
        "sales",
        "info",
        "admin",
        "hello",
        "contact",
        "security",
        "privacy",
        "abuse",
        "postmaster",
        "team",
        "help",
        "billing",
        "press",
        "notifications",
        "git",
        "root",
        "webmaster",
        "hostmaster",
        "user",
        "test",
        "you",
        "me",
        "someone",
        "name",
        "first.last",
        "jane.doe",
        "john.doe",
    }
)


def placeholder_email(addr: str) -> bool:
    local, _, domain = addr.lower().rpartition("@")
    if not re.search(r"[a-z0-9]", local) or domain in _JID_DOMAINS_SET:
        return True  # `...@g.us` is prose; a JID is the jid rule's
    if domain in PROJECT_EMAIL_DOMAINS or domain in _PLACEHOLDER_DOMAINS:
        return True
    if domain.endswith(_PLACEHOLDER_TLDS) or domain.startswith("example."):
        return True
    return local in _ROLE_LOCALS


# --------------------------------------------------------------------------
# Shape detectors


_PHONE_WORDS = re.compile(
    r"(?i)phone|\btel\b|mobile|\bcell|whatsapp|signal|\bsms\b|msisdn|e164|\bcontact|\bjid\b|"
    r"\breach\b|\bcall\b|\bring\b|\bdial\b|\btext (?:me|her|him|them)\b|\bnumber\b|"
    r"電話|手機|手机|號碼|号码|打俾|搵"
)
_PLACE_WORDS = re.compile(
    r"(?i)(?<![a-z])(?:home|work(?:place)?|office|residence|lives?|flat|apartment|dorm|school)(?![a-z])|"
    r"住|屋企|公司|返工|學校|学校"
)
_GEO_WORDS = re.compile(
    r"(?i)\blat(?:itude)?(?:_?e[67])?\b|\blng|\blon(?:g|gitude)?\b|\bcoord|\bgeo|\bgps\b|"
    r"microdeg|\bwgs84\b"
)

# (rule, regex, group) in priority order: an earlier rule's span suppresses a
# later rule's overlapping span, so a JID is not also a phone and a snowflake.
_SHAPES: list[tuple[str, re.Pattern, int]] = [
    ("whatsapp-jid", re.compile(r"(?<![\w.])(\d{6,20})@(?:s\.whatsapp\.net|c\.us|g\.us|lid)\b"), 0),
    (
        "email",
        re.compile(
            r"(?<![\w.+%-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])"
        ),
        0,
    ),
    (
        "uuid",
        re.compile(
            r"(?<![0-9A-Za-z])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![0-9A-Za-z])"
        ),
        0,
    ),
    # `h1:` is a Go module checksum, not a group
    (
        "signal-group",
        re.compile(r"(?<![A-Za-z0-9+/_-])(?<!h1:)[A-Za-z0-9+/]{43}=(?![A-Za-z0-9+/=])"),
        0,
    ),
    ("tailscale", re.compile(r"(?i)(?<![\w.-])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.ts\.net\b"), 0),
    (
        "tailscale-ip",
        re.compile(r"(?<![\d.])100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}(?![\d.])"),
        0,
    ),
    ("phone", re.compile(r"(?<![\w+])\+\(?\d(?:[ \-.()]{0,2}\d){6,14}(?!\d)"), 0),
    (
        "phone",
        re.compile(
            r"(?<![\w.+\-/:])\(?\d{2,4}\)?[ \-.]\d{3,4}[ \-.]\d{3,4}(?![\w\-/:]|\.\d|[ \-.]\d)"
        ),
        0,
    ),
    ("phone", re.compile(r"(?<![\w.+\-/:])\d{4}[ \-]\d{4}(?![\w\-/:]|\.\d|[ \-]\d)"), 0),
    # links and URIs that carry a number: wa.me/<E.164 digits>, tel:, sms:
    (
        "phone",
        re.compile(
            r"(?i)(?:wa\.me/|api\.whatsapp\.com/send\?phone=|\btel:|\bsms:)\+?\d{7,15}(?!\d)"
        ),
        0,
    ),
    # E.164 written without its `+` in prose, for the numbering plans whose
    # mobile ranges make an 11-13 digit run unmistakable (HK, Macau, SG, TW,
    # mainland CN); other countries need the `+` or a phone word
    (
        "phone",
        re.compile(
            r"(?<![\w.+])(?:85[23][5679]\d{7}|65[89]\d{7}|8869\d{8}|861[3-9]\d{9})(?![\w.])"
        ),
        0,
    ),
    ("snowflake", re.compile(r"(?<![\w.])\d{17,20}(?![\w.])"), 0),
]
EMAIL_RX = _SHAPES[1][1]
_PHONE_BARE = re.compile(r"(?<![\w.+])\d(?:[ \-.]?\d){7,14}(?![\w.])")
# A dashless RFC 4122 UUID (version nibble 1-8, variant 8-b) on a line that
# calls it an id; a bare 32-hex run is usually an MD5.
_UUID_NODASH = re.compile(
    r"(?<![0-9A-Za-z])[0-9a-fA-F]{12}[1-8][0-9a-fA-F]{3}[89abAB][0-9a-fA-F]{15}(?![0-9A-Za-z])"
)
_ID_WORDS = re.compile(
    r"(?i)(?<![a-z])(?:u?u?id|guid|user|member|account|device|install)s?(?![a-z])"
)
_SIGNAL_URLSAFE = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9_-]{43}(?![A-Za-z0-9+/_=-])")


_DATEISH = re.compile(
    r"\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[-./]\d{1,2}[-./]\d{2,4}|\d{1,3}(?:\.\d{1,3}){3}"
)
_JID_DOMAINS = ("s.whatsapp.net", "c.us", "g.us", "lid")


def _shape_placeholder(rule: str, value: str, ctx_line: str) -> bool:
    if rule in ("phone", "snowflake"):
        d = digits_of(value)
        if rule == "phone":
            halves = re.split(r"[ \-]", value)
            if len(halves) == 2 and all(re.fullmatch(r"(19|20)\d\d", h) for h in halves):
                return True  # a year range, not a number
            if len(halves) == 2 and all(re.fullmatch(r"([01]\d|2[0-4])[0-5]\d", h) for h in halves):
                return True  # a time range (0900-1800), not a number
        return placeholder_digits(d)
    if rule == "whatsapp-jid":
        return placeholder_digits(digits_of(value.split("@")[0]))
    if rule == "email":
        return placeholder_email(value)
    if rule == "uuid":
        return placeholder_hex(value.replace("-", ""))
    if rule == "signal-group":
        body = value.rstrip("=")
        return bool(re.search(r"(.)\1{4,}", body)) or not (
            re.search(r"[A-Z]", body) and re.search(r"[a-z]", body) and re.search(r"\d", body)
        )
    if rule == "tailscale":
        v = value.lower()
        return any(w in v for w in ("example", "your-tailnet", "tailnet-name", "<", "xxxx"))
    if rule == "tailscale-ip":
        return value in ("100.100.100.100", "100.64.0.0", "100.64.0.1")
    return False


# --------------------------------------------------------------------------
# Coordinates (fields, not literals; rows x clusters)

# Not after `.` (the tail of a version), not after `d:` (the seconds of a
# clock time), not before `.d` (the head of a version or an IPv4 address).
_NUM_TOKEN = re.compile(r"(?<![\w.])(?<!\d:)([-+]?)(\d+)(?:\.(\d+))?(?!\w|\.\d)")
_DMS = re.compile(
    r"(\d{1,3})\s*°\s*(\d{1,2})\s*['′]\s*(\d{1,2}(?:\.\d+)?)\s*(?:[\"″]|'')?\s*([NSEW])"  # noqa: RUF001 - the prime marks ARE the DMS syntax
)
_ISO6709 = re.compile(r"(?<![\w.])([+-]\d{2}(?:\.\d{3,})?)([+-]\d{3}(?:\.\d{3,})?)")
_PLUS = re.compile(r"(?<![\w+])([23456789CFGHJMPQRVWX]{8})\+([23456789CFGHJMPQRVWX]{2,3})(?![\w])")
_OLC_ALPHA = "23456789CFGHJMPQRVWX"

CELL_DEG = 0.002  # ~220 m: one dwell place
MAX_CLUSTER_ROWS = 2  # three fixes in one place is a residence
# dwell rows x dwell places: home x2 + work x2 = 8 fails;
# one place x2 = 2 passes
MAX_SCORE = 7
MAX_DECIMALS = 10  # a written-out coordinate; 15+ digits is float arithmetic (a metric series)


def _plus_decode(code: str) -> tuple[float, float]:
    lat, lng, res = -90.0, -180.0, 20.0
    for i in range(0, 8, 2):
        lat += _OLC_ALPHA.index(code[i]) * res
        lng += _OLC_ALPHA.index(code[i + 1]) * res
        res /= 20
    return lat + res * 10, lng + res * 10


def _line_candidates(line: str, geo: bool, micro_csv: bool = False) -> list[tuple[int, str, float]]:
    """Extract number-like fields on one line that could represent a coordinate."""
    out: list[tuple[int, str, float]] = []
    toks = list(_NUM_TOKEN.finditer(line))
    min_frac = 2 if geo else 3  # 3 decimals is ~110 m: still a building
    skip = set()
    for i, m in enumerate(toks):
        if i in skip:
            continue
        sign = -1.0 if m.group(1) == "-" else 1.0
        ip, frac = m.group(2), m.group(3)
        if frac is not None:
            if len(ip) <= 3 and min_frac <= len(frac) <= MAX_DECIMALS:
                out.append((m.start(), "dec", sign * float(f"{ip}.{frac}")))
            continue
        # split integer / fraction columns, or a comma decimal
        if len(ip) <= 3 and i + 1 < len(toks):
            nxt = toks[i + 1]
            gap = line[m.end() : nxt.start()]
            if (
                nxt.group(3) is None
                and nxt.group(1) == ""
                and 4 <= len(nxt.group(2)) <= 7
                and re.fullmatch(r" ?[,;\t|] ?", gap)
            ):
                out.append((m.start(), "split", sign * float(f"{ip}.{nxt.group(2)}")))
                skip.add(i + 1)
                continue
        if (1 if micro_csv else 7) <= len(ip) <= 10:
            v = int(ip)
            # A scaled integer is a coordinate only in a file that says it holds coordinates:
            # otherwise every id, size and epoch second pairs with its neighbour. A quoted integer
            # is an id, and YYYYMMDD is a date.
            if (
                not geo
                or line[m.start() - 1 : m.start()] in ('"', "'")
                or re.fullmatch(r"(19|20)\d\d(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])", ip)
            ):
                continue
            out.append((m.start(), "e6", sign * v / 1e6))
            out.append((m.start(), "e7", sign * v / 1e7))
    return out


def _in_lat(v: float) -> bool:
    return -90.0 <= v <= 90.0


def _in_lng(v: float) -> bool:
    return -180.0 <= v <= 180.0


def _pair(cands: list, allow_subdegree: bool = False) -> tuple[list, list]:
    """Greedily pair (lat, lng) candidates on one line within the same encoding family."""
    points, used = [], set()
    for i, (_, fam, a) in enumerate(cands):
        if i in used:
            continue
        for j in range(i + 1, min(len(cands), i + 5)):
            if j in used or cands[j][1] != fam or cands[j][0] == cands[i][0]:
                continue
            b = cands[j][2]
            if not allow_subdegree and abs(a) < 1 and abs(b) < 1:
                continue
            if (_in_lat(a) and _in_lng(b)) or (_in_lng(a) and _in_lat(b)):
                lat, lng = (a, b) if _in_lat(a) and _in_lng(b) else (b, a)
                points.append((lat, lng))
                used.update({i, j})
                # the other scale of the same integer is not a second field
                used.update(k for k, c in enumerate(cands) if c[0] in (cands[i][0], cands[j][0]))
                break
    leftovers = [c for k, c in enumerate(cands) if k not in used]
    return points, leftovers


@dataclass
class CoordResult:
    points: list  # (line_no, lat, lng)
    rows: int = 0
    clusters: int = 0
    max_rows: int = 0
    dwell_rows: int = 0  # rows in a place visited at least twice
    dwell_clusters: int = 0
    labelled: int = 0  # points on or just under a line naming a person's place (home, work)

    @property
    def score(self) -> int:
        return self.dwell_rows * self.dwell_clusters

    @property
    def over(self) -> bool:
        return self.max_rows > MAX_CLUSTER_ROWS or self.score > MAX_SCORE or self.labelled > 0

    def digest(self) -> str:
        return coords_digest([(la, ln) for _, la, ln in self.points])


def coords_digest(points) -> str:
    body = "\n".join(sorted(f"{la:.5f},{ln:.5f}" for la, ln in points))
    return hashlib.sha256(body.encode()).hexdigest()[:16]


def scan_coords(lines: list[str], geo: bool | None = None) -> CoordResult:
    if geo is None:
        geo = any(_GEO_WORDS.search(x) for x in lines)
    # Only a bare CSV header declares integer units; a quoted header inside
    # source code must not turn its unrelated integers into coordinates.
    micro_header = any(
        re.fullmatch(
            r"\s*lat(?:itude)?_e[67]\s*,\s*(?:lng|lon(?:gitude)?)_e[67](?:\s*,[^\n]*)?\s*",
            line,
            re.I,
        )
        for line in lines
    )
    points: list[tuple[int, float, float]] = []
    pending: tuple[int, list] | None = None  # a lone field waiting for its partner on a later line
    for n, line in enumerate(lines, 1):
        for m in _ISO6709.finditer(line):
            points.append((n, float(m.group(1)), float(m.group(2))))
        dms = [
            (m.group(4), float(m.group(1)) + float(m.group(2)) / 60 + float(m.group(3)) / 3600)
            for m in _DMS.finditer(line)
        ]
        lat_dms = [(-v if h == "S" else v) for h, v in dms if h in "NS"]
        lng_dms = [(-v if h == "W" else v) for h, v in dms if h in "EW"]
        for la, ln in zip(lat_dms, lng_dms, strict=False):
            points.append((n, la, ln))
        for m in _PLUS.finditer(line):
            la, ln = _plus_decode(m.group(1))
            points.append((n, la, ln))
        micro_csv = bool(
            geo and micro_header and re.fullmatch(r"\s*[+-]?\d+(?:\s*,\s*[+-]?\d+)+\s*", line)
        )
        cands = _line_candidates(_ISO6709.sub(" ", line), geo, micro_csv=micro_csv)
        pts, left = _pair(cands, allow_subdegree=micro_csv)
        points.extend((n, la, ln) for la, ln in pts)
        if pending and left and n - pending[0] <= 2:
            pts2, _ = _pair(pending[1] + [(10**9 + c[0], c[1], c[2]) for c in left])
            if pts2:
                points.extend((n, la, ln) for la, ln in pts2)
                pending = None
                continue
        if left and not pts and len({c[0] for c in left}) == 1:
            pending = (n, left)
        elif pts or (pending and n - pending[0] > 2):
            pending = None
    res = CoordResult(points=points, rows=len(points))
    # One fix labelled `home` is a residence already (a two-line
    # `[home] lat = ... lng = ...` must not pass on count).
    for n in {n for n, _, _ in points}:
        if any(_PLACE_WORDS.search(lines[k]) for k in range(max(0, n - 3), n)):
            res.labelled += 1
    if not points:
        return res
    cells: dict[tuple[int, int], int] = {}
    for _, la, ln in points:
        key = (int(la // CELL_DEG), int(ln // CELL_DEG))
        cells[key] = cells.get(key, 0) + 1
    # connected components over the 8-neighbourhood, so a place straddling a
    # cell boundary is one cluster
    seen, sizes = set(), []
    for c in cells:
        if c in seen:
            continue
        stack, size = [c], 0
        seen.add(c)
        while stack:
            x, y = stack.pop()
            size += cells[(x, y)]
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    nb = (x + dx, y + dy)
                    if nb in cells and nb not in seen:
                        seen.add(nb)
                        stack.append(nb)
        sizes.append(size)
    res.clusters = len(sizes)
    res.max_rows = max(sizes)
    res.dwell_rows = sum(x for x in sizes if x >= 2)
    res.dwell_clusters = sum(1 for x in sizes if x >= 2)
    return res


# --------------------------------------------------------------------------
# Binary content


def extract_strings(data: bytes) -> str:
    ascii_runs = re.findall(rb"[\x20-\x7e\t]{6,}", data)
    utf16_runs = re.findall(rb"(?:[\x20-\x7e]\x00){6,}", data)
    parts = [r.decode("ascii") for r in ascii_runs]
    parts += [r.decode("utf-16-le", "replace") for r in utf16_runs]
    return "\n".join(parts)


# Printable runs of valid UTF-8, multi-byte sequences included: a CJK name
# inside a binary, or in a text file with one bad byte, is text the
# denylist can read (`extract_strings` is ASCII-only).
_UTF8_RUN = re.compile(
    rb"(?:[\x20-\x7e\t]|[\xc2-\xdf][\x80-\xbf]|[\xe0-\xef][\x80-\xbf]{2}"
    rb"|[\xf0-\xf4][\x80-\xbf]{3}){4,}"
)


def _utf16_text(data: bytes) -> str:
    """Decode a UTF-16 blob using its BOM or inferred NUL-byte cadence."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    head = data[:8192]
    le = head[1::2].count(0) >= head[0::2].count(0)
    return data.decode("utf-16-le" if le else "utf-16-be", "replace")


def readable_spellings(data: bytes, why: str, inner: list[str]) -> str:
    """Readable spellings in an undecodable blob for the denylist alone: ASCII/UTF-16 strings,
    UTF-8 runs, full UTF-16 text, and container contents (`inner`, empty if unopened)."""
    parts = [extract_strings(data)]
    parts += [r.decode("utf-8", "replace") for r in _UTF8_RUN.findall(data) if len(r) >= 6]
    if why == "utf16":
        parts.append(_utf16_text(data))
    return "\n".join(parts + list(inner))


def spellings_of(blob: bytes | None) -> str:
    """readable_spellings for an old version (a parent's copy)."""
    if blob is None:
        return ""
    text, why = _decode(blob)
    if text is not None:
        return text
    try:
        inner = expand_binary(blob)[0]
    except DecodeError:
        inner = []
    return readable_spellings(blob, why, inner)


def _tiff_has_gps(buf: bytes, base: int) -> bool:
    try:
        endian = buf[base : base + 2]
        if endian not in (b"II", b"MM"):
            return False
        bo = "little" if endian == b"II" else "big"
        off = int.from_bytes(buf[base + 4 : base + 8], bo)
        count = int.from_bytes(buf[base + off : base + off + 2], bo)
        for i in range(min(count, 512)):
            e = base + off + 2 + i * 12
            if int.from_bytes(buf[e : e + 2], bo) == 0x8825:
                gps_off = int.from_bytes(buf[e + 8 : e + 12], bo)
                gcount = int.from_bytes(buf[base + gps_off : base + gps_off + 2], bo)
                for j in range(min(gcount, 64)):
                    g = base + gps_off + 2 + j * 12
                    if int.from_bytes(buf[g : g + 2], bo) in (2, 4):  # GPSLatitude / GPSLongitude
                        return True
    except (IndexError, ValueError):
        return False
    return False


# An ISO 6709 point as QuickTime writes it, in `©xyz` or in the
# `com.apple.quicktime.location.ISO6709` metadata key: `+22.2831+114.1588/`.
_ISO6709_BYTES = re.compile(rb"[+-]\d{2}\.\d{2,}[+-]\d{3}\.\d{2,}(?:[+-]\d+(?:\.\d+)?)?/")


def _png_chunks(data: bytes):
    pos = 8
    while pos + 8 <= len(data):
        n = int.from_bytes(data[pos : pos + 4], "big")
        typ = data[pos + 4 : pos + 8]
        yield typ, data[pos + 8 : pos + 8 + n]
        pos += 12 + n
        if typ == b"IEND":
            return


def media_has_gps(data: bytes) -> bool:
    """EXIF GPS in a JPEG/TIFF or a PNG `eXIf` chunk, or an ISO 6709 point
    anywhere in the file (QuickTime `©xyz` or `mdta` location keys). A single
    photo taken at home is a residence."""
    for m in re.finditer(rb"Exif\x00\x00", data[: 1 << 20]):
        if _tiff_has_gps(data, m.end()):
            return True
    if data[:4] in (b"II*\x00", b"MM\x00*") and _tiff_has_gps(data, 0):
        return True
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        for typ, body in _png_chunks(data):
            if typ == b"eXIf" and (_tiff_has_gps(body, 0) or _tiff_has_gps(body, 6)):
                return True
    return bool(_ISO6709_BYTES.search(data))


class DecodeError(Exception):
    pass


# One blob's whole expansion shares one budget -- decompressed bytes across every member and every
# level, members opened, wall time -- and a push shares another, so many small members cannot each
# stay under a per-member cap and still cost minutes. Past any of them it is an ERROR.
MAX_MEMBERS = 2000
DECODE_SECONDS = 10.0
_BUDGET: dict = {}
_PUSH_DECODED = [0]


def _spend(nbytes: int) -> None:
    b = _BUDGET
    b["bytes"] -= nbytes
    _PUSH_DECODED[0] += nbytes
    if b["bytes"] < 0:
        raise DecodeError(
            f"expands past NORA_PII_DECODE_MAX={_normalise.DECODE_MAX} bytes in total"
        )
    if _PUSH_DECODED[0] > _normalise.DECODE_PUSH_MAX:
        raise DecodeError(
            f"this run expanded past NORA_PII_DECODE_PUSH_MAX={_normalise.DECODE_PUSH_MAX} bytes"
        )
    if time.monotonic() > b["deadline"]:
        raise DecodeError(f"expansion took longer than {DECODE_SECONDS:.0f} s")


def _bounded(dec, data: bytes) -> bytes:
    """Decompress within what is left of the blob's budget."""
    left = max(0, _BUDGET["bytes"])
    out = dec.decompress(data, left + 1)
    if len(out) > left:
        raise DecodeError(
            f"expands past NORA_PII_DECODE_MAX={_normalise.DECODE_MAX} bytes in total"
        )
    _spend(len(out))
    return out


def expand_binary(data: bytes, depth: int = 0) -> tuple[list[str], bool]:
    if depth == 0:
        _BUDGET.update(
            bytes=_normalise.DECODE_MAX,
            members=MAX_MEMBERS,
            deadline=time.monotonic() + DECODE_SECONDS,
        )
    return _expand(data, depth)


def _expand(data: bytes, depth: int) -> tuple[list[str], bool]:
    """Extract (texts, gps) from a binary blob via printable strings and archive chunks."""
    texts = [extract_strings(data)]
    gps = media_has_gps(data)
    inner: list[bytes] = []
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            for typ, body in _png_chunks(data):
                if typ == b"tEXt":
                    texts.append(body.replace(b"\x00", b" ").decode("latin-1"))
                elif typ == b"zTXt":
                    k, _, rest = body.partition(b"\x00")
                    z = _bounded(zlib.decompressobj(), rest[1:])
                    texts.append(k.decode("latin-1") + " " + z.decode("latin-1"))
                elif typ == b"iTXt":
                    k, _, rest = body.partition(b"\x00")
                    comp, rest = rest[0], rest[2:]
                    _lang, _, rest = rest.partition(b"\x00")
                    _tk, _, txt = rest.partition(b"\x00")
                    if comp:
                        txt = _bounded(zlib.decompressobj(), txt)
                    texts.append(k.decode("latin-1") + " " + txt.decode("utf-8", "replace"))
        elif data[:2] == b"\x1f\x8b":
            inner.append(_bounded(zlib.decompressobj(16 + zlib.MAX_WBITS), data))
        elif data[:3] == b"BZh":
            inner.append(_bounded(bz2.BZ2Decompressor(), data))
        elif data[:6] == b"\xfd7zXZ\x00":
            inner.append(_bounded(lzma.LZMADecompressor(), data))
        elif data[:4] == b"PK\x03\x04":
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                infos = zf.infolist()
                _BUDGET["members"] -= len(infos)
                if _BUDGET["members"] < 0:
                    raise DecodeError(f"more than {MAX_MEMBERS} archive members")
                if sum(i.file_size for i in infos) > _BUDGET["bytes"]:
                    raise DecodeError(
                        f"expands past NORA_PII_DECODE_MAX={_normalise.DECODE_MAX} bytes in total"
                    )
                for i in infos:
                    if not i.is_dir():
                        texts.append(i.filename)
                        with zf.open(i) as fh:
                            member = fh.read(max(0, _BUDGET["bytes"]) + 1)
                        _spend(len(member))
                        inner.append(member)
    except (
        OSError,
        EOFError,
        ValueError,
        zlib.error,
        lzma.LZMAError,
        zipfile.BadZipFile,
        IndexError,
        RuntimeError,
        NotImplementedError,
    ) as exc:
        raise DecodeError(f"container could not be opened: {type(exc).__name__}") from exc
    for blob in inner:
        t, _ = _decode(blob)
        if t is not None:
            texts.append(t)
            gps = gps or bool(_ISO6709_BYTES.search(blob))
        elif depth < 2:
            sub, sub_gps = _expand(blob, depth + 1)
            texts += sub
            gps = gps or sub_gps
        else:
            raise DecodeError("containers nested more than two deep")
    return texts, gps
