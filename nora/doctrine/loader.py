"""Keep doctrine file access here. Skill-compatible frontmatter permits promotion without rewriting.
Handwritten situation claims go stale, so gate authored sections by kind and expose that
authority outside their prose. Require boundary, policy and consistent authority metadata for
maintainers without spending prompt tokens on them."""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ..domain.prompt import escape_attr
from ..instructions.frontmatter import parse_document
from ..instructions.reload import DirectoryWatcher, Loaded
from ..obs.metrics import Metrics

log = logging.getLogger("nora.doctrine")

RELOAD_FAILURES_COUNTER = "nora_doctrine_reload_failures_total"

_REQUIRED = (
    "name", "description", "order", "applies_to", "version",
    "kind", "authority_above", "authority_below", "not_here", "change_policy",
)

# Situation must be derived. Tools come from schemas and instruments carry authored measurement
# instructions.
AUTHORED_KINDS = ("constraint", "identity", "conduct", "instrument")
DERIVED_KINDS = ("situation",)
KINDS = (*AUTHORED_KINDS, *DERIVED_KINDS)

# Register each new audience here. A typo silently excludes rules on live reload. Public turns see
# only core and public files. Speech formatting sees no personal doctrine.
AUDIENCES = (
    "tag", "heartbeat", "proactive",
    "dreamer", "reaction", "summons", "comment", "speech_format",
)

# The authority order ends at tool output. Fileless sinks need no reciprocal declaration and cannot
# participate in cycles.
AUTHORITY_TERMINALS = ("situation", "message-content", "tool-output")

# Public words follow the language of the post or comment, so omit the configured group default.
_LANGUAGE_FOLLOWS_THE_TEXT = frozenset({"summons", "comment"})

# Who may edit a file without asking. `voice.md` is the operator's — her
# register, her teasing rules, her language policy — and this field is
# its protection.
CHANGE_POLICIES = ("operator-only", "agent-may-edit")

# Bare snake_case catches catalogues without maintaining a tool list. Backticks distinguish ordinary
# words such as skills when registry names are available.
_SNAKE_CASE_RE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")

# Only uppercase RFC keywords assert force. Match longer negations first. Permission contradicts no
# kind, and natural imperatives need no keyword.
_RFC2119_ABSOLUTE = ("MUST NOT", "MUST", "SHALL NOT", "SHALL", "REQUIRED")
_RFC2119_ADVISORY = ("SHOULD NOT", "SHOULD", "RECOMMENDED")
_RFC2119_RE = re.compile(r"\b(" + "|".join((*_RFC2119_ABSOLUTE, *_RFC2119_ADVISORY)) + r")\b")
# What each AUTHORED kind may not contain (derived kinds have no authored file):
# a constraint that only SHOULD holds is not a MUST; a conduct habit written as
# an absolute MUST is over-stated; identity/voice describe and carry neither.
_FORBIDDEN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "constraint": _RFC2119_ADVISORY,
    "conduct": _RFC2119_ABSOLUTE,
    "identity": (*_RFC2119_ABSOLUTE, *_RFC2119_ADVISORY),
}


class DoctrineError(Exception):
    """A doctrine problem that must stop the process (strict) or skip a file (lenient)."""


@dataclass(frozen=True)
class DoctrineSection:
    """Hash the rendered section including its description so silent edits require a version bump.
    This repository check cannot prevent live edits. Runtime consumers hash the whole assembly."""

    name: str
    description: str
    order: int
    applies_to: tuple[str, ...]
    version: int
    kind: str
    authority_above: tuple[str, ...]
    authority_below: tuple[str, ...]
    not_here: str
    change_policy: str
    body: str
    path: Path
    sha256: str
    metadata: dict[str, Any] = field(default_factory=dict)


def parse_section(path: Path) -> DoctrineSection:
    """Apply doctrine-specific gates after shared parsing and hash the served section including its
    description. Raise DoctrineError so lenient scans and startup handle failures consistently."""
    doc = parse_document(path, required=_REQUIRED, error=DoctrineError)
    meta = doc.meta
    applies = meta.pop("applies_to")
    if isinstance(applies, str):
        applies = [applies]
    kind = str(meta.pop("kind"))
    if kind not in KINDS:
        raise DoctrineError(
            f"{path.name}: kind {kind!r} is not one of {', '.join(KINDS)}"
        )
    change_policy = str(meta.pop("change_policy"))
    if change_policy not in CHANGE_POLICIES:
        raise DoctrineError(
            f"{path.name}: change_policy {change_policy!r} is not one of "
            f"{', '.join(CHANGE_POLICIES)}"
        )
    not_here = str(meta.pop("not_here")).strip()
    if not not_here:
        raise DoctrineError(
            f"{path.name}: not_here is empty — say what this file must NOT contain "
            "and where that lives instead"
        )
    description = str(meta.pop("description"))
    for key in ("display_name", "source_repository"):
        if key in meta and (
            not isinstance(meta[key], str) or not meta[key].strip()
            or any(ord(c) < 32 for c in meta[key])
        ):
            raise DoctrineError(f"{path.name}: {key} must be nonempty single-line text")
    return DoctrineSection(
        name=doc.name,
        description=description,
        order=int(meta.pop("order")),
        applies_to=_audiences(path, applies),
        version=int(meta.pop("version")),
        kind=kind,
        authority_above=_name_list(path, "authority_above", meta.pop("authority_above")),
        authority_below=_name_list(path, "authority_below", meta.pop("authority_below")),
        not_here=not_here,
        change_policy=change_policy,
        body=doc.body,
        path=doc.path,
        # NOT `doc.sha256` — that is the body alone. See `DoctrineSection` and
        # `render_section`: the digest names what is SERVED, description included.
        sha256=hashlib.sha256(
            render_section(
                kind=kind, name=doc.name, description=description, body=doc.body,
                display_name=meta.get("display_name", ""),
                source_repository=meta.get("source_repository", ""),
            ).encode("utf-8")
        ).hexdigest(),
        metadata=dict(meta),
    )


def _audiences(path: Path, applies: Any) -> tuple[str, ...]:
    """Reject unknown audiences before membership filtering silently excludes a rule."""
    names = tuple(str(a) for a in applies)
    if not names:
        raise DoctrineError(f"{path.name}: applies_to is empty")
    unknown = [n for n in names if n not in AUDIENCES and n != "always"]
    if unknown:
        raise DoctrineError(
            f"{path.name}: applies_to names {unknown!r}, which no turn asks "
            f"for — known audiences are {sorted((*AUDIENCES, 'always'))}. A "
            f"name nothing reads removes this file from every prompt silently."
        )
    return names


def _name_list(path: Path, key: str, value: Any) -> tuple[str, ...]:
    """Allow empty authority lists to express a boundary such as no higher section."""
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise DoctrineError(f"{path.name}: {key} must be a list of names")
    return tuple(str(v) for v in value)


@dataclass(frozen=True)
class Doctrine:
    """A filtered, ordered assembly of doctrine sections for one `applies_to` audience,
    per spec A.4.
    """

    sections: tuple[DoctrineSection, ...]
    text: str                      # doctrine block + runtime_context — goes to system_prompt=
    doctrine_text: str              # doctrine block only — hashed, and what LeakGuard matches
    sha256: str                    # over doctrine_text
    runtime_context: str
    loaded_at: float

    def versions(self) -> dict[str, int]:
        return {s.name: s.version for s in self.sections}


def _open_tag(*, kind: str, name: str, description: str) -> str:
    """Use gated kind for external authority. Omit catalogues and costly version tags."""
    return (
        f'<section kind="{escape_attr(kind)}" name="{escape_attr(name)}"'
        f' description="{escape_attr(description)}">'
    )


def identity_name(directory: Path) -> str:
    """The restart-bound public name, authored with the identity it labels."""
    try:
        section = parse_section(directory / "core" / "identity.md")
    except OSError as exc:
        raise DoctrineError(f"identity.md: cannot read public identity: {exc}") from exc
    value = section.metadata.get("display_name")
    if not isinstance(value, str) or not value.strip():
        raise DoctrineError("identity.md: display_name is required")
    return value


def render_section(*, kind: str, name: str, description: str, body: str,
                   display_name: str = "", source_repository: str = "") -> str:
    """Share rendered bytes between assembly and hashing so every served attribute is pinned."""
    opening = _open_tag(kind=kind, name=name, description=description)
    for key, value in (("display_name", display_name), ("source_repository", source_repository)):
        if value:
            opening = opening[:-1] + f' {key}="{escape_attr(value)}">'
    return "\n".join((
        opening,
        body.strip("\n"),
        "</section>",
    ))


def _assemble(sections: tuple[DoctrineSection, ...]) -> str:
    parts = ["<nora_doctrine>"]
    for s in sections:
        parts.append(render_section(
            kind=s.kind, name=s.name, description=s.description, body=s.body,
            display_name=s.metadata.get("display_name", ""),
            source_repository=s.metadata.get("source_repository", ""),
        ))
    parts.append("</nora_doctrine>")
    return "\n".join(parts)


def check_kind_boundaries(
    section: DoctrineSection, tool_names: Iterable[str] = ()
) -> None:
    """Reject tool catalogues in authored identity and conduct. Constraints can name prompt blocks
    such as group_transcript, which also look like tools."""
    if section.kind not in ("identity", "conduct"):
        return
    found = _SNAKE_CASE_RE.search(section.body)
    if found:
        raise DoctrineError(
            f"{section.path.name}: a {section.kind} file may not name a tool "
            f"({found.group(0)!r}). Tools are described by their schemas; "
            "what belongs here is who she is and how she behaves."
        )
    for tool in tool_names:
        if f"`{tool}`" in section.body:
            raise DoctrineError(
                f"{section.path.name}: a {section.kind} file may not name a tool "
                f"(`{tool}`). Tools are described by their schemas; what "
                "belongs here is who she is and how she behaves."
            )


def check_normative_register(section: DoctrineSection) -> None:
    """Reject conflicting uppercase keywords only. Constraints require absolute force, conduct is
    advisory, and descriptive identity and voice imply neither."""
    forbidden = _FORBIDDEN_KEYWORDS.get(section.kind)
    if not forbidden:
        return
    for match in _RFC2119_RE.finditer(section.body):
        if match.group(1) in forbidden:
            raise DoctrineError(
                f"{section.path.name}: a {section.kind} file may not use the "
                f"RFC 2119 keyword {match.group(1)!r}. A constraint is a MUST, a "
                "conduct line is a SHOULD, and identity/voice describe and use "
                "neither — the keyword contradicts the file's kind."
            )


def _first_authority_cycle(outranks: dict[str, tuple[str, ...]]) -> tuple[str, ...] | None:
    """Return the path closed by a back edge so the offending precedence is easy to locate."""
    on_path: list[str] = []
    state: dict[str, str] = {}

    def walk(name: str) -> tuple[str, ...] | None:
        state[name] = "open"
        on_path.append(name)
        for below in outranks.get(name, ()):
            if state.get(below) == "open":
                return (*on_path[on_path.index(below):], below)
            if below not in state:
                found = walk(below)
                if found is not None:
                    return found
        on_path.pop()
        state[name] = "done"
        return None

    for name in outranks:
        if name not in state:
            found = walk(name)
            if found is not None:
                return found
    return None


def check_authority_graph(sections: Sequence[DoctrineSection]) -> None:
    """Check reciprocal declarations and reject cycles, since symmetric edges alone can describe
    impossible precedence. Tiers are ordered but peers such as identity and voice stay unranked.
    This checks declarations only."""
    by_name = {s.name: s for s in sections}
    known = set(by_name) | set(AUTHORITY_TERMINALS)
    for s in sections:
        for key, names in (("authority_above", s.authority_above),
                           ("authority_below", s.authority_below)):
            for other in names:
                if other == s.name:
                    raise DoctrineError(
                        f"{s.path.name}: {key} names its own section {other!r}"
                    )
                if other not in known:
                    raise DoctrineError(
                        f"{s.path.name}: {key} names {other!r}, which is neither a "
                        f"doctrine section nor one of {', '.join(AUTHORITY_TERMINALS)}"
                    )
        for other in s.authority_below:
            peer = by_name.get(other)
            if peer is not None and s.name not in peer.authority_above:
                raise DoctrineError(
                    f"{s.path.name}: says {other!r} is below it, but {peer.path.name} "
                    f"does not list {s.name!r} in authority_above"
                )
        for other in s.authority_above:
            peer = by_name.get(other)
            if peer is not None and s.name not in peer.authority_below:
                raise DoctrineError(
                    f"{s.path.name}: says {other!r} is above it, but {peer.path.name} "
                    f"does not list {s.name!r} in authority_below"
                )
    # Either declaration can close a cycle even before symmetry holds. Fileless terminals are sinks
    # and require no reciprocal declaration.
    outranks: dict[str, tuple[str, ...]] = {}
    for s in sections:
        below = {n for n in s.authority_below if n in by_name}
        below |= {other.name for other in sections if s.name in other.authority_above}
        outranks[s.name] = tuple(sorted(below))
    cycle = _first_authority_cycle(outranks)
    if cycle is not None:
        raise DoctrineError(
            f"{by_name[cycle[0]].path.name}: the authority declaration is cyclic "
            f"({' > '.join(cycle)}). A section cannot outrank something that "
            "outranks it — the order this declares cannot be satisfied, so one of "
            "those edges is written the wrong way round."
        )


# Keep classification outside Markdown so prompts and digests stay unchanged. Read it for law_rules
# only. A lagging table must never block live doctrine reloads.
CLASSIFICATION_FILE = "classification.yaml"
BUCKETS = ("law", "practice", "character", "seed")
LAW = "law"
# Preserve the authored seed of name, maker and form. It grounds grown character but is neither
# replaceable character nor law.
SEED = "seed"

# Audiences with no unit behind them: the `self` block (Character) and Lessons are
# per unit, so neither reaches these, and what the doctrine says there about
# character or practice stays as an authored minimum.
_NO_UNIT_AUDIENCES = frozenset({"summons", "comment"})

_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$")


@dataclass(frozen=True)
class Rule:
    """One classified stretch of doctrine text: a whole section, or one part of it."""

    file: str                  # path under the doctrine folder, posix: `rooms/conduct.md`
    section: str               # the heading's text
    bucket: str                # one of BUCKETS
    text: str                  # exactly the doctrine text, a substring of the file
    line: int                  # 1-based line in `file` where `text` starts
    reason: str
    # cuttable text (not law, not seed) in a file that also reaches a no-unit surface
    no_unit_surface: bool


def rule_digest(text: str) -> str:
    """Hash all text ignoring spacing so rewrapping passes but mid-rule edits cannot hide."""
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()[:12]


def _section_blocks(body: str) -> dict[str, str]:
    """Skip empty headings. Reject duplicates and unheaded rules that cannot be uniquely named."""
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    for raw in body.splitlines():
        match = _HEADING_RE.match(raw)
        if match:
            current = match.group(1)
            if current in blocks:
                raise DoctrineError(f"heading {current!r} appears twice in one file")
            blocks[current] = []
        elif current is not None:
            blocks[current].append(raw)
        elif raw.strip():
            raise DoctrineError("text before the first heading belongs to no section")
    return {h: t for h, lines in blocks.items() if (t := "\n".join(lines).strip())}


def _load_table(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise DoctrineError(f"{path.name}: cannot read the classification: {exc}") from exc
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        raise DoctrineError(f"{path.name}: expected a top-level `files:` mapping")
    return files


def classify(
    doctrine_dir: Path, sections: Sequence[DoctrineSection]
) -> tuple[Rule, ...]:
    """Report all classification gaps together. Partial coverage would present an incomplete set as
    the whole law."""
    root = Path(doctrine_dir)
    table = _load_table(root / CLASSIFICATION_FILE)
    problems: list[str] = []
    rules: list[Rule] = []
    seen: set[str] = set()
    for section in sections:
        rel = section.path.relative_to(root).as_posix()
        seen.add(rel)
        entries = table.get(rel)
        if not isinstance(entries, dict):
            problems.append(f"{rel}: no entry in {CLASSIFICATION_FILE}")
            continue
        raw = section.path.read_text(encoding="utf-8")
        try:
            blocks = _section_blocks(section.body)
        except DoctrineError as exc:
            problems.append(f"{rel}: {exc}")
            continue
        no_unit = bool(_NO_UNIT_AUDIENCES & set(section.applies_to))
        for heading in blocks.keys() - entries.keys():
            problems.append(f"{rel} § {heading}: not classified")
        for heading in entries.keys() - blocks.keys():
            problems.append(f"{rel} § {heading}: classified, but no such section text")
        for heading, block in blocks.items():
            entry = entries.get(heading)
            if not isinstance(entry, dict):
                continue
            parts = entry.get("parts")
            if parts is None:
                parts = [{"starts": None, **entry}]
            elif "bucket" in entry or not isinstance(parts, list) or not parts:
                problems.append(f"{rel} § {heading}: use `bucket` or `parts`, not both or neither")
                continue
            cuts: list[tuple[int, dict[str, Any]]] = []
            last = -1
            for part in parts:
                starts = part.get("starts")
                if starts is None:
                    at = 0
                elif block.count(str(starts)) != 1:
                    problems.append(
                        f"{rel} § {heading}: anchor {str(starts)[:40]!r} occurs "
                        f"{block.count(str(starts))} times, not once"
                    )
                    break
                else:
                    at = block.index(str(starts))
                if not cuts and at != 0:
                    problems.append(
                        f"{rel} § {heading}: the first part must start at the section's start"
                    )
                    break
                if at <= last:
                    problems.append(f"{rel} § {heading}: part {str(starts)[:40]!r} is out of order")
                    break
                last = at
                cuts.append((at, part))
            else:
                heading_at = re.search(
                    rf"^#{{1,6}}\s+{re.escape(heading)}\s*$", raw, re.MULTILINE
                ).start()  # type: ignore[union-attr]
                for i, (at, part) in enumerate(cuts):
                    end = cuts[i + 1][0] if i + 1 < len(cuts) else len(block)
                    text = block[at:end].strip()
                    bucket = part.get("bucket")
                    reason = str(part.get("reason") or "").strip()
                    if bucket not in BUCKETS:
                        problems.append(
                            f"{rel} § {heading}: bucket {bucket!r} is not one of {BUCKETS}"
                        )
                        continue
                    if not reason:
                        problems.append(f"{rel} § {heading}: no reason given")
                        continue
                    if part.get("sha") != rule_digest(text):
                        problems.append(
                            f"{rel} § {heading}: the part starting {text[:40]!r} changed "
                            f"since it was classified (sha {part.get('sha')!r}, text now "
                            f"{rule_digest(text)!r}); re-sort it and update `sha`"
                        )
                        continue
                    start_at = raw.index(text, heading_at)
                    rules.append(Rule(
                        file=rel, section=heading, bucket=bucket, text=text,
                        line=raw.count("\n", 0, start_at) + 1, reason=reason,
                        no_unit_surface=no_unit and bucket not in (LAW, SEED),
                    ))
    for rel in table.keys() - seen:
        problems.append(f"{rel}: in {CLASSIFICATION_FILE}, but no such doctrine file")
    if problems:
        raise DoctrineError(
            "the doctrine is not fully classified:\n  " + "\n  ".join(sorted(problems))
        )
    return tuple(rules)


def law_text(rules: Iterable[Rule]) -> str:
    """The law subset as one string, each rule headed by where it lives.

    The header (`file:line § section`) is what a tension row quotes (55-self §4);
    the text under it is the doctrine's own words, unedited.
    """
    return "\n\n".join(
        f"[{r.file}:{r.line} § {r.section}]\n{r.text}" for r in rules if r.bucket == LAW
    )


class DoctrineStore:
    def __init__(self, dir: Path, *, strict: bool = True, reload: str = "mtime",
                 canary: str = "", display_name: str = "you", trigger: str = "",
                 language_hint: str = "", tool_names: Sequence[str] = (),
                 metrics: Metrics) -> None:
        # Without registry names only the structural snake_case check runs. Backticked ordinary
        # words require the catalogue.
        self._dir = Path(dir)
        self._strict = strict
        self._canary = canary
        self._display_name = display_name
        self._identity_name: str | None = None
        self._trigger = trigger
        self._language_hint = language_hint
        self._tool_names = tuple(tool_names)
        self._cache: dict[str, Doctrine] = {}
        self._generation = 0
        # Keep counter and log attribution separate from Dreamer failures in the shared watcher.
        self._watcher: DirectoryWatcher[tuple[DoctrineSection, ...]] = DirectoryWatcher(
            self._dir, scan=self._scan, metrics=metrics, subject="doctrine",
            failure_counter=RELOAD_FAILURES_COUNTER, error=DoctrineError,
            log=log, glob="**/*.md", reload=reload,
        )

    @property
    def reload_failures(self) -> int:
        """How many live edits have been refused since startup, each of which
        left the previous good doctrine in place. Read by `/health`."""
        return self._watcher.failures

    def loaded(self) -> Loaded:
        """The doctrine files currently served and when they were loaded
        (`nora.app.revisions` records each load)."""
        return self._watcher.loaded()

    def _scan(self) -> tuple[DoctrineSection, ...]:
        # Sort only for processing. Assembly uses order so moving a file between scopes cannot alter
        # the prompt.
        files = sorted(self._dir.glob("**/*.md"), key=lambda p: p.name)
        if not files:
            raise DoctrineError(f"no doctrine files (*.md) in {self._dir}")
        sections: list[DoctrineSection] = []
        for path in files:
            try:
                section = parse_section(path)
                if section.kind in DERIVED_KINDS:
                    raise DoctrineError(
                        f"{path.name}: kind {section.kind!r} is DERIVED and has "
                        "no file. Situation is derived from the running turn; "
                        "an authored copy of it is a cache with no invalidation."
                    )
                check_kind_boundaries(section, self._tool_names)
                check_normative_register(section)
                sections.append(section)
            except DoctrineError:
                if self._strict:
                    raise
                log.warning("skipping invalid doctrine file %s", path.name)
        by_name: dict[str, Path] = {}
        by_order: dict[int, Path] = {}
        for s in sections:
            if s.name in by_name:
                raise DoctrineError(
                    f"duplicate name {s.name!r}: {by_name[s.name].name}, {s.path.name}"
                )
            if s.order in by_order:
                raise DoctrineError(
                    f"duplicate order {s.order}: {by_order[s.order].name}, {s.path.name}"
                )
            by_name[s.name], by_order[s.order] = s.path, s.path
        check_authority_graph(sections)
        identity = next((s for s in sections if s.name == "identity"), None)
        name = identity.metadata.get("display_name") if identity is not None else None
        if self._identity_name is not None and name != self._identity_name:
            raise DoctrineError(
                "identity name changed; restart to change runtime labels together"
            )
        if name is not None:
            if not isinstance(name, str):
                raise DoctrineError("identity.md: display_name must be text")
            self._identity_name = self._display_name = name
        # `order` is authoritative; filenames break ties.
        return tuple(sorted(sections, key=lambda s: (s.order, s.path.name)))

    def _current_sections(self) -> tuple[DoctrineSection, ...]:
        """Invalidate only on success. Assemble misses from current last-good sections."""
        sections = self._watcher.current()
        # A separate fallback cache could restore an audience's assembly from several reloads ago.
        if self._watcher.generation != self._generation:
            self._generation = self._watcher.generation
            self._cache.clear()
        return sections

    def _runtime_context(self, applies_to: str) -> str:
        # The group default could override the public comment's language.
        language = (
            "" if applies_to in _LANGUAGE_FOLLOWS_THE_TEXT
            else f"language: {self._language_hint}\n"
        )
        return (
            "<runtime_context>\n"
            f"display_name: {self._display_name}\n"
            f"trigger: {self._trigger}\n"
            f"{language}"
            f"canary: {self._canary}\n"
            "</runtime_context>"
        )

    def rules(self) -> tuple[Rule, ...]:
        """Every doctrine rule with its bucket. Raises `DoctrineError` if any
        section is unclassified. Reads the side table on each call: nothing calls
        this on a hot path (ponytail: cache on the watcher generation if one does)."""
        return classify(self._dir, self._current_sections())

    def law_rules(self) -> tuple[Rule, ...]:
        """The law subset: what the doctrine check reads. Nothing in a
        turn calls this yet."""
        return tuple(r for r in self.rules() if r.bucket == LAW)

    def get(self, *, applies_to: str = "tag") -> Doctrine:
        sections = self._current_sections()
        cached = self._cache.get(applies_to)
        if cached is not None:
            return cached
        selected = tuple(
            s for s in sections
            if applies_to in s.applies_to or "always" in s.applies_to
        )
        doctrine_text = _assemble(selected)
        runtime = self._runtime_context(applies_to)
        doctrine = Doctrine(
            sections=selected,
            text=f"{doctrine_text}\n{runtime}",
            doctrine_text=doctrine_text,
            sha256=hashlib.sha256(doctrine_text.encode("utf-8")).hexdigest(),
            runtime_context=runtime,
            loaded_at=time.time(),
        )
        self._cache[applies_to] = doctrine
        return doctrine
