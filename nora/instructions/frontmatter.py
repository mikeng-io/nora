"""Keep instruction Markdown reads here so the boundary has one shared parser. Callers own
corpus-specific validation and supply their exception class so startup and lenient scans retain
the original traceback and message order."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

# Byte-identical to `nora.skills.loader`'s, on purpose: one regex, one meaning.
_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.DOTALL)

# The doctrine's charset, and the default here. A name is used as a dict key, a
# log field and (on the doctrine path) an XML attribute value, so it is kept to
# something that needs no escaping anywhere.
NAME_RE = re.compile(r"^[a-z0-9-]{1,64}$")


class InstructionError(Exception):
    """A malformed instruction document. Always names the file in its message."""


@dataclass(frozen=True)
class ParsedDocument:
    """Preserve unknown metadata for caller validation. Only the body is hashed here. Callers
    rendering frontmatter must hash their own output so attribute edits change the digest."""

    name: str
    body: str
    sha256: str
    meta: dict[str, Any]
    path: Path


def parse_document(
    path: Path,
    *,
    required: Sequence[str],
    error: type[Exception] = InstructionError,
    name_re: re.Pattern[str] = NAME_RE,
) -> ParsedDocument:
    """Split and hash a Markdown body. Report malformed metadata with the filename first using the
    caller's error type. Unreadable instructions cannot be treated as absent."""
    text = Path(path).read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(text)
    if not match:
        raise error(f"{path.name}: missing YAML frontmatter")
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise error(f"{path.name}: unparseable frontmatter: {exc}") from exc
    if not isinstance(meta, dict):
        raise error(f"{path.name}: frontmatter must be a mapping")
    # Require name first even if omitted by the caller so missing names yield ordered filename-first
    # diagnostics instead of KeyError.
    required_keys = ("name", *(key for key in required if key != "name"))
    missing = [key for key in required_keys if key not in meta]
    if missing:
        keys = ", ".join(repr(k) for k in missing)
        raise error(f"{path.name}: missing required frontmatter key(s): {keys}")
    name = str(meta.pop("name"))
    if not name_re.match(name):
        raise error(f"{path.name}: name {name!r} must match {name_re.pattern}")
    body = match.group(2)
    return ParsedDocument(
        name=name,
        body=body,
        sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        meta=dict(meta),
        path=Path(path),
    )


def texts_under(directory: Path, glob: str) -> tuple[tuple[str, str], ...]:
    """Return raw files in relative path order for revision recording through the same reader."""
    return tuple(sorted(
        (str(path.relative_to(directory)), path.read_text(encoding="utf-8"))
        for path in directory.glob(glob)
    ))
