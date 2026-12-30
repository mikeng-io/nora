"""Denylist, allowlist, private lists, and placeholder value extraction."""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field

from pii.normalise import (
    ALLOWLIST_PATH,
    DEFAULT_DENYLIST,
    PROJECT_IDENTITY,
    Finding,
    b64_canonical,
    digits_of,
    mask,
    match_view,
    normalise_line,
)

# --------------------------------------------------------------------------
# Denylist

KINDS = ("text", "phone", "number", "uuid", "hex", "b64")


class DenylistError(Exception):
    pass


@dataclass
class Denylist:
    source: str = ""
    count: int = 0
    # text: first token -> list of token tuples
    token_index: dict = field(default_factory=dict)
    nonascii: list = field(default_factory=list)
    numbers: list = field(default_factory=list)  # digit strings (contained-in match)
    number_rx: re.Pattern | None = None
    uuids: set = field(default_factory=set)
    hexes: set = field(default_factory=set)
    b64: list = field(default_factory=list)
    # the operator's private lists (load_private_lists): exact credit lines
    # masked before denylist matching, and known-fake values the scrub map
    # produced, which clear a SHAPE finding (never a denylist hit)
    keep: list = field(default_factory=list)  # compiled keep-phrase patterns
    pseudonyms: set = field(default_factory=set)  # normalise_key()ed values

    @property
    def empty(self) -> bool:
        return self.count == 0


_ALNUM_TOKEN = re.compile(r"[A-Za-z0-9]+")


def _tokens_of(value: str) -> tuple[str, ...]:
    return tuple(t.lower() for t in _ALNUM_TOKEN.findall(value))


# Token-equal to the project name is the project name: `first_last` spelled
# with an underscore cannot be told apart from the author line in LICENSE.
_PROJECT_TOKENS = {_tokens_of(v) for v in PROJECT_IDENTITY}

# Project identity in TEXT is blanked before denylist matching, like a keep-phrase: matching drops
# separators, so an owner's name whose letters spell the org stem would otherwise fire inside the
# org, the domain and the project email (repository URLs would otherwise be refused).
_ORG_TOKEN = next(v for v in PROJECT_IDENTITY if v.endswith("-io"))
_PROJECT_EMAIL = next(v for v in PROJECT_IDENTITY if "@" in v)
_PROJECT_DOMAIN = _PROJECT_EMAIL.split("@", 1)[1]
_PROJECT_RX = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    + re.escape(_PROJECT_EMAIL)
    + "|"
    + re.escape(_ORG_TOKEN)
    + r"|(?<![@.])"
    + re.escape(_PROJECT_DOMAIN)
    + r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def phone_forms(digits: str) -> list[str]:
    """E.164 digits plus the bare-local form: the last max(8, n-3) digits,
    which every national spelling of the number contains."""
    forms = [digits]
    if len(digits) >= 10:
        forms.append(digits[-max(8, len(digits) - 3) :])
    return forms


def parse_denylist(text: str, source: str = "") -> Denylist:
    d = Denylist(source=source)
    numbers: set[str] = set()
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" not in line:
            raise DenylistError(f"{source}:{n}: expected `kind<TAB>value`")
        kind, value = line.split("\t", 1)
        value = match_view(normalise_line(value.strip()))
        if kind not in KINDS:
            # the "kind" of a swapped line is the value: never echo it
            raise DenylistError(f"{source}:{n}: unknown kind {mask(kind, full=True)}")
        if (
            not value
            or value.casefold() in PROJECT_IDENTITY
            or _tokens_of(value) in _PROJECT_TOKENS
        ):
            continue
        d.count += 1
        if kind == "text":
            if not value.isascii():
                # CJK and mixed-script values are matched as substrings only: their ASCII fragments
                # (a romanised given name inside a Cantonese nickname) are not identifiers on their
                # own. Whitespace is not part of a CJK name (`陳 大文`).
                d.nonascii.append(re.sub(r"\s+", "", value.casefold()))
                continue
            toks = _tokens_of(value)
            if len(toks) == 1 and len(toks[0]) < 4:
                d.count -= 1
                continue
            if toks:
                variants = {toks}
                if len(toks) in (2, 3):
                    # `Family, Given` and `Family, Given Middle`
                    variants.add((toks[-1], *toks[:-1]))
                    variants.add(tuple(reversed(toks)))
                for v in variants:
                    d.token_index.setdefault(v[0], set()).add(v)
                if len(toks) > 1:
                    joined = ("".join(toks),)
                    d.token_index.setdefault(joined[0], set()).add(joined)
        elif kind == "phone":
            for f in phone_forms(digits_of(value)):
                if len(f) >= 7:
                    numbers.add(f)
        elif kind == "number":
            dg = digits_of(value)
            if len(dg) >= 7:
                numbers.add(dg)
        elif kind == "uuid":
            h = value.replace("-", "").lower()
            if re.fullmatch(r"[0-9a-f]{32}", h):
                d.uuids.add(h)
                d.hexes.add(h[:8])
        elif kind == "hex":
            d.hexes.add(value.lower())
        elif kind == "b64":
            c = b64_canonical(value)
            d.b64.append(c[:20] if len(c) >= 20 else c)
    d.numbers = sorted(numbers, key=len, reverse=True)
    if d.numbers:
        d.number_rx = re.compile("|".join(re.escape(x) for x in d.numbers))
    return d


DEFAULT_KEEP_PHRASES = os.path.join("~", ".config", "nora", "pii-keep-phrases.txt")
DEFAULT_PSEUDONYMS = os.path.join("~", ".config", "nora", "pii-pseudonyms.txt")


def load_denylist() -> tuple[Denylist | None, Finding | None, str]:
    """Returns (denylist, error, notice): the denylist with the operator's
    private keep-phrases and pseudonym registry attached."""
    d, err, notice = _load_denylist_file()
    if d is None:
        return d, err, notice
    err = load_private_lists(d)
    if err is not None:
        return None, err, notice
    return d, None, notice


def _private_lines(env: str, default: str) -> tuple[list[str] | None, str]:
    """Return (non-comment lines, path) for an optional private file, or None if absent."""
    path = os.path.expanduser(os.environ.get(env) or default)
    if not os.path.exists(path):
        return None, path
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    lines = [normalise_line(x).strip() for x in text.splitlines()]
    return [x for x in lines if x and not x.startswith("#")], path


def keep_phrase_pattern(phrase: str) -> re.Pattern:
    """The exact phrase, case and punctuation as written, any run of
    whitespace (a line break included) between its words, and not glued to a
    longer word at either end."""
    words = [re.escape(w) for w in phrase.split()]
    # a letter or digit, not `_`: `_credit line_` is Markdown emphasis
    lead = r"(?<![^\W_])" if re.match(r"[^\W_]", phrase) else ""
    tail = r"(?![^\W_])" if re.search(r"[^\W_]$", phrase) else ""
    return re.compile(lead + r"\s+".join(words) + tail)


def load_private_lists(d: Denylist) -> Finding | None:
    """Attach the keep-phrases and the pseudonym registry to `d`."""
    try:
        phrases, kpath = _private_lines("NORA_PII_KEEP_PHRASES", DEFAULT_KEEP_PHRASES)
        values, _ppath = _private_lines("NORA_PII_PSEUDONYMS", DEFAULT_PSEUDONYMS)
    except (OSError, UnicodeDecodeError) as exc:
        return Finding(
            "ERROR",
            "private-list-unreadable",
            "<config>",
            0,
            "",
            "",
            ackable=False,
            note=f"{type(exc).__name__}: a keep-phrase or pseudonym file exists and cannot be read",
        )
    from pii.scanner import Scanner

    bare = Scanner(d, Allowlist(), set())
    for n, phrase in enumerate(phrases or [], 1):
        blanked = phrase
        for s, e, _k, _key in bare.denylist_hits(phrase):
            blanked = blanked[:s] + " " * (e - s) + blanked[e:]
        own = [t for t in re.findall(r"\w+", blanked) if len(t) >= 2]
        if len(phrase.split()) < 2 or not own:
            return Finding(
                "ERROR",
                "keep-phrase-invalid",
                kpath,
                n,
                mask(phrase, full=True),
                "",
                ackable=False,
                note="a keep-phrase is an exact multi-word line that holds more than the "
                "denylisted value in it (a credit line); this one would switch the value off",
            )
        d.keep.append(keep_phrase_pattern(phrase))
    for v in values or []:
        key = normalise_key(v)
        d.pseudonyms.add(key)
        if re.fullmatch(r"[+()\d \-.]+", v):
            d.pseudonyms.update(phone_forms(digits_of(v)))
    return None


def _load_denylist_file() -> tuple[Denylist | None, Finding | None, str]:
    """Return (denylist, error, notice); missing or empty is an ERROR unless waived."""
    path = os.path.expanduser(os.environ.get("NORA_PII_DENYLIST") or DEFAULT_DENYLIST)
    absent_reason = os.environ.get("NORA_PII_DENYLIST_ABSENT", "").strip()
    if not os.path.exists(path):
        if absent_reason:
            return (
                Denylist(source="<absent>"),
                None,
                (
                    f"pii: NO DENYLIST on this machine ({path}); acknowledged by "
                    f"NORA_PII_DENYLIST_ABSENT={absent_reason!r}. Shape rules only: known real "
                    "values that do not look like a phone/uuid/... will pass."
                ),
            )
        return (
            None,
            Finding(
                "ERROR",
                "denylist-missing",
                path,
                0,
                "",
                "",
                ackable=False,
                note="generate it with scripts/pii_denylist_build.py, or set "
                "NORA_PII_DENYLIST_ABSENT=<reason> on a machine that has none",
            ),
            "",
        )
    try:
        with open(path, encoding="utf-8") as fh:
            d = parse_denylist(fh.read(), path)
    except (OSError, UnicodeDecodeError, DenylistError) as exc:
        return (
            None,
            Finding("ERROR", "denylist-unreadable", path, 0, "", "", ackable=False, note=str(exc)),
            "",
        )
    if d.empty:
        return (
            None,
            Finding(
                "ERROR",
                "denylist-empty",
                path,
                0,
                "",
                "",
                ackable=False,
                note="0 entries: a broken generation, not a clean machine",
            ),
            "",
        )
    notice = ""
    try:
        if os.stat(path).st_mode & 0o077:
            notice = f"pii: warning: {path} is readable by group/other; chmod 600 it"
    except OSError:
        pass
    return d, None, notice


# --------------------------------------------------------------------------
# Allowlist (declarations, read from what the remote already has)


class AllowlistError(Exception):
    pass


ALLOW_KINDS = (
    "path-exempt",
    "binary",
    "symlink",
    "gitlink",
    "large",
    "coords",
    "value",
    "value-re",
)


@dataclass
class Allowlist:
    entries: list = field(default_factory=list)  # (kind, pattern, extra, reason)
    values: set = field(default_factory=set)
    value_res: list = field(default_factory=list)

    def path_has(self, kind: str, path: str) -> bool:
        return any(k == kind and fnmatch.fnmatchcase(path, p) for k, p, _, _ in self.entries)

    def coords_digest(self, path: str) -> set:
        return {x for k, p, x, _ in self.entries if k == "coords" and fnmatch.fnmatchcase(path, p)}

    def value_allowed(self, key: str) -> bool:
        return key in self.values or any(r.fullmatch(key) for r in self.value_res)


def parse_allowlist(text: str) -> Allowlist:
    a = Allowlist()
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if " -- " not in line:
            raise AllowlistError(f"{ALLOWLIST_PATH}:{n}: every declaration needs ` -- <reason>`")
        body, reason = line.split(" -- ", 1)
        parts = body.split()
        if len(parts) < 2 or parts[0] not in ALLOW_KINDS or not reason.strip():
            raise AllowlistError(
                f"{ALLOWLIST_PATH}:{n}: expected `<kind> <pattern> -- <reason>`, "
                f"kind one of {', '.join(ALLOW_KINDS)}"
            )
        kind, pattern = parts[0], parts[1]
        if kind not in ("value", "value-re") and too_broad(pattern):
            # the pattern is not echoed: a declaration can name a person's
            # directory, and this message lands in terminals and transcripts
            raise AllowlistError(
                f"{ALLOWLIST_PATH}:{n}: the {kind} pattern is too broad: name the file, or a "
                "directory at least two levels deep, or a narrow pattern such as `dir/*.png` "
                "(review of #591 r2: one `path-exempt *` switched everything off; round 3: a "
                "`[...]` class is a wildcard too)"
            )
        if kind == "value":
            pattern = body.split(None, 1)[1].strip()  # a value may hold spaces: `+44 7700 ...`
        extra = ""
        if kind == "coords":
            if len(parts) != 3 or not re.fullmatch(r"sha256=[0-9a-f]{16}", parts[2]):
                raise AllowlistError(
                    f"{ALLOWLIST_PATH}:{n}: coords needs `sha256=<16 hex>` "
                    "(scripts/pii_scan.py declare-coords <path>)"
                )
            extra = parts[2].split("=", 1)[1]
        if kind == "value":
            a.values.add(normalise_key(pattern))
        elif kind == "value-re":
            try:
                rx = re.compile(pattern)
            except re.error as exc:
                raise AllowlistError(f"{ALLOWLIST_PATH}:{n}: bad regex: {exc}") from exc
            if any(rx.fullmatch(p) for p in breadth_probes()):
                raise AllowlistError(
                    f"{ALLOWLIST_PATH}:{n}: the value-re is too broad: it matches generic "
                    "phone numbers, ids or addresses, not one placeholder range (round 3: "
                    "`.*` or `\\d+` cleared every shape). Anchor it on the range's own digits."
                )
            a.value_res.append(rx)
        a.entries.append((kind, pattern, extra, reason.strip()))
    return a


MAX_DECL_FILES = 200  # a declaration matching more tracked files than this is an ERROR


def too_broad(pattern: str) -> bool:
    """`*`, `**`, a leading wildcard, or a bare wildcard directly under a
    top-level directory (`vendor/*`) exempt too much to be a declaration. A
    `[...]` class is a wildcard like `?`: `vendor/[!.]*` is `vendor/*`."""
    if "**" in pattern:
        return True
    parts = [p for p in pattern.split("/") if p]
    lead = 0
    for p in parts:
        if any(c in p for c in "*?["):
            break
        lead += 1
    if lead == len(parts):
        return False  # a literal path
    if lead == 0:
        return True
    wild = re.sub(r"\[[^\]]*\]?", "", parts[lead])
    bare = set(wild) <= set("*?")
    return bare and lead < 2


_PROBES: list[str] = []


def breadth_probes() -> list[str]:
    """Generic normalised values a placeholder declaration must NOT match: numbers of every length
    7-15 under common country codes and none, hex ids, mailbox addresses at common providers, and
    plain words."""
    if _PROBES:
        return _PROBES
    import random

    r = random.Random(283)  # noqa: S311 - a fixed, public probe set, not a secret

    def digits(n: int) -> str:
        return "".join(r.choice("0123456789") for _ in range(n))

    for cc in (
        "",
        "1",
        "7",
        "33",
        "34",
        "39",
        "44",
        "49",
        "61",
        "65",
        "81",
        "82",
        "86",
        "91",
        "852",
        "853",
        "886",
    ):
        for n in range(7, 16):
            if n > len(cc) + 3:
                _PROBES.extend(cc + digits(n - len(cc)) for _ in range(3))
    alnum = "abcdefghijklmnopqrstuvwxyz0123456789"
    for dom in ("gmail.com", "outlook.com", "yahoo.com", "icloud.com", "proton.me", "qq.com"):
        _PROBES.append("".join(r.choice(alnum) for _ in range(8)) + "@" + dom)
    _PROBES.extend("".join(r.choice("0123456789abcdef") for _ in range(32)) for _ in range(4))
    _PROBES.extend("".join(r.choice(alnum) for _ in range(n)) for n in (1, 4, 12, 43))
    return _PROBES


def normalise_key(value: str) -> str:
    v = normalise_line(value).strip()
    if re.fullmatch(r"[+()\d \-.]+", v) and len(digits_of(v)) >= 6:
        return digits_of(v)
    if re.fullmatch(
        r"[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}", v
    ):
        return v.replace("-", "").lower()
    return v.lower()


def placeholder_values(example_toml: str) -> set[str]:
    """Every quoted value in identity.example.toml is a placeholder by
    construction (it is the template a human copies)."""
    return {normalise_key(v) for v in re.findall(r'"([^"\n]{4,})"', example_toml)}
