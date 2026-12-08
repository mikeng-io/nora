"""The Dreamer's instruction store: one doctrine, many objectives, one hash."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

from ..domain.prompt import escape_attr
from ..domain.provenance import instruction_sha256
from ..obs.metrics import Metrics
from .frontmatter import InstructionError, ParsedDocument, parse_document
from .reload import DirectoryWatcher, Loaded

log = logging.getLogger("nora.instructions.dreamer")

RELOAD_FAILURES_COUNTER = "nora_dreamer_instruction_reload_failures_total"

DOCTRINE_KIND = "dreamer-doctrine"
OBJECTIVE_KIND = "objective"
SKILL_KIND = "skill"
KINDS = (DOCTRINE_KIND, OBJECTIVE_KIND, SKILL_KIND)

CHANGE_POLICIES = ("operator-only", "agent-may-edit")

# Deliberately NOT the doctrine's `_REQUIRED`. `order` has no meaning where
# there is one doctrine and the objectives are selected by name rather than
# concatenated; `authority_above`/`authority_below` describe a precedence
# between doctrine sections that has no analogue here; and `not_here` is a
# boundary statement the doctrine's gates read. Requiring a field no gate reads
# and no assembly renders is how a frontmatter block turns into ceremony.
REQUIRED = ("name", "kind", "version", "applies_to", "description", "change_policy")

_DOCTRINE_SUBDIR = "doctrine"
_OBJECTIVES_SUBDIR = "objectives"
# Their own directories, not more files in `doctrine/`: a second file in
# `doctrine/` fails startup ("expected exactly one Dreamer doctrine file"), and
# `nora/dreamer` is bind-mounted, so it can reach an older image that scans
# only `doctrine/` and `objectives/`. A new directory is one it never reads.
_SKILLS_SUBDIR = "skills"

# The two tags the assembled system prompt is made of. They are DIFFERENT tags
# rather than one `<section kind="…">` — which is what `nora.doctrine.loader`
# renders — because that corpus is N sections of one document under one root and
# this one is exactly two documents with different authority and different
# lifetimes. A shared root element would say they are parts of one thing, which
# is the reading the seam exists to prevent.
DOCTRINE_TAG = "dreamer_doctrine"
OBJECTIVE_TAG = "dreamer_objective"


def render_part(*, tag: str, name: str, body: str) -> str:
    """Exactly the bytes one half of the assembled prompt contributes."""
    return "\n".join((
        f'<{tag} name="{escape_attr(name)}">',
        body.strip("\n"),
        f"</{tag}>",
    ))


@dataclass(frozen=True)
class InstructionSet:
    """What one adaptor's run is governed by: the assembled text and its identity."""

    text: str
    sha256: str
    versions: dict[str, int]


@dataclass(frozen=True)
class DreamerSkill:
    """A skill the Cognition session injects after its instruction, per agenda tool surface
    (`SessionGuidance`)."""

    name: str
    instructions: str
    sha256: str
    version: int


@dataclass(frozen=True)
class _Corpus:
    doctrine: ParsedDocument
    objectives: dict[str, ParsedDocument]
    skills: dict[str, ParsedDocument]


class DreamerInstructions:
    """`nora/dreamer/` — `doctrine/` (exactly one file), `objectives/`, and `skills/`, which
    only the Cognition session reads."""

    def __init__(
        self, dir: Path, *, reload: str = "mtime", strict: bool = True,
        metrics: Metrics,
    ) -> None:
        self._dir = Path(dir)
        self._strict = strict
        self._cache: dict[str, InstructionSet] = {}
        self._generation = 0
        self._watcher: DirectoryWatcher[_Corpus] = DirectoryWatcher(
            self._dir, scan=self._scan, metrics=metrics, subject="dreamer_instructions",
            failure_counter=RELOAD_FAILURES_COUNTER, error=InstructionError,
            log=log, glob="*/*.md", reload=reload,
        )

    @property
    def reload_failures(self) -> int:
        return self._watcher.failures

    def loaded(self) -> Loaded:
        """The Dreamer's doctrine and objective files currently served and
        when they were loaded (`nora.app.revisions` records each load)."""
        return self._watcher.loaded()

    def for_objective(self, name: str) -> InstructionSet:
        """The doctrine plus one objective, assembled, hashed and versioned."""
        corpus = self._current()
        cached = self._cache.get(name)
        if cached is not None:
            return cached
        objective = self._objective(corpus, name)
        doctrine = corpus.doctrine
        # The joiner is `nora.domain.provenance.instruction_sha256`'s, which is
        # `nora.doctrine.loader._assemble`'s, which is "\n". Assembling the text
        # one way and hashing it another is how a digest stops naming what was
        # sent, so the text below IS the hashed string.
        parts = (
            render_part(tag=DOCTRINE_TAG, name=doctrine.name, body=doctrine.body),
            render_part(
                tag=OBJECTIVE_TAG, name=objective.name, body=objective.body,
            ),
        )
        instructions = InstructionSet(
            text="\n".join(parts),
            sha256=instruction_sha256(*parts),
            versions={
                doctrine.name: _version(doctrine),
                objective.name: _version(objective),
            },
        )
        self._cache[name] = instructions
        return instructions

    def objective_body(self, name: str) -> str:
        """One objective's body, exactly as it is on disk."""
        return self._objective(self._current(), name).body

    def _objective(self, corpus: _Corpus, name: str) -> ParsedDocument:
        """One objective by name, or a refusal that names what IS there."""
        objective = corpus.objectives.get(name)
        if objective is None:
            known = ", ".join(sorted(corpus.objectives)) or "(none)"
            raise InstructionError(
                f"unknown Dreamer objective {name!r} in {self._dir / _OBJECTIVES_SUBDIR} "
                f"— have: {known}"
            )
        return objective

    def objective_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._current().objectives))

    def skill(self, name: str) -> DreamerSkill | None:
        """One skill by name, as the corpus serves it now (hot-reloaded), or
        None when no skill of that name is loaded: `SessionGuidance` turns a None
        into the refusal that names it."""
        doc = self._current().skills.get(name)
        if doc is None:
            return None
        instructions = doc.body.strip("\n")
        return DreamerSkill(
            name=doc.name, instructions=instructions,
            sha256=hashlib.sha256(instructions.encode("utf-8")).hexdigest(),
            version=_version(doc),
        )

    def _current(self) -> _Corpus:
        corpus = self._watcher.current()
        if self._watcher.generation != self._generation:
            self._generation = self._watcher.generation
            self._cache.clear()
        return corpus

    def _scan(self) -> _Corpus:
        doctrine_files = sorted((self._dir / _DOCTRINE_SUBDIR).glob("*.md"))
        if not doctrine_files:
            raise InstructionError(
                f"no Dreamer doctrine file (*.md) in {self._dir / _DOCTRINE_SUBDIR}"
            )
        if len(doctrine_files) > 1:
            names = ", ".join(p.name for p in doctrine_files)
            # Not a merge, and not "first one wins". There is exactly one
            # Dreamer doctrine because the hash is over doctrine + objective and
            # a second file would make the assembly order — and therefore the
            # digest — depend on a filename nobody chose deliberately.
            raise InstructionError(
                f"{self._dir / _DOCTRINE_SUBDIR}: expected exactly one Dreamer "
                f"doctrine file, found {len(doctrine_files)} ({names})"
            )
        doctrine = self._parse(doctrine_files[0], expected_kind=DOCTRINE_KIND)
        if doctrine is None:                      # lenient mode, broken doctrine
            raise InstructionError(
                f"{doctrine_files[0].name}: the Dreamer doctrine did not parse, and "
                "there is no assembly without it"
            )
        objectives: dict[str, ParsedDocument] = {}
        for path in sorted((self._dir / _OBJECTIVES_SUBDIR).glob("*.md")):
            parsed = self._parse(path, expected_kind=OBJECTIVE_KIND)
            if parsed is None:
                continue
            if parsed.name in objectives:
                raise InstructionError(
                    f"duplicate objective name {parsed.name!r}: "
                    f"{objectives[parsed.name].path.name}, {path.name}"
                )
            objectives[parsed.name] = parsed
        return _Corpus(
            doctrine=doctrine, objectives=objectives,
            skills=self._named(_SKILLS_SUBDIR, SKILL_KIND),
        )

    def _named(self, subdir: str, kind: str) -> dict[str, ParsedDocument]:
        """Every file of one kind in its own directory, by name; an absent
        directory is none of them."""
        out: dict[str, ParsedDocument] = {}
        for path in sorted((self._dir / subdir).glob("*.md")):
            parsed = self._parse(path, expected_kind=kind)
            if parsed is None:
                continue
            if parsed.name in out:
                raise InstructionError(
                    f"duplicate {kind} name {parsed.name!r}: "
                    f"{out[parsed.name].path.name}, {path.name}"
                )
            out[parsed.name] = parsed
        return out

    def _parse(self, path: Path, *, expected_kind: str) -> ParsedDocument | None:
        try:
            parsed = parse_document(path, required=REQUIRED, error=InstructionError)
            kind = str(parsed.meta.get("kind"))
            if kind not in KINDS:
                raise InstructionError(
                    f"{path.name}: kind {kind!r} is not one of {', '.join(KINDS)}"
                )
            if kind != expected_kind:
                raise InstructionError(
                    f"{path.name}: kind {kind!r} does not belong in "
                    f"{path.parent.name}/ — that directory holds {expected_kind!r}"
                )
            change_policy = str(parsed.meta.get("change_policy"))
            if change_policy not in CHANGE_POLICIES:
                raise InstructionError(
                    f"{path.name}: change_policy {change_policy!r} is not one of "
                    f"{', '.join(CHANGE_POLICIES)}"
                )
            _version(parsed)                      # int(), or an InstructionError
        except InstructionError:
            if self._strict:
                raise
            log.warning("skipping invalid Dreamer instruction file %s", path.name)
            return None
        return parsed


def _version(doc: ParsedDocument) -> int:
    try:
        return int(doc.meta["version"])
    except (KeyError, TypeError, ValueError) as exc:
        raise InstructionError(
            f"{doc.path.name}: version must be an integer"
        ) from exc
