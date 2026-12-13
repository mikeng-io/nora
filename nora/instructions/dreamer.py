"""The Dreamer's instruction store: one objective per job, one hash each.

Each job's system prompt is its own objective, tagged and hashed over exactly
the text sent. Nora's doctrine gates do not run here; `kind` is descriptive.
"""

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

OBJECTIVE_KIND = "objective"
SKILL_KIND = "skill"
KINDS = (OBJECTIVE_KIND, SKILL_KIND)

CHANGE_POLICIES = ("operator-only", "agent-may-edit")

# Deliberately NOT the doctrine's `_REQUIRED`. `order` has no meaning where
# there is one doctrine and the objectives are selected by name rather than
# concatenated; `authority_above`/`authority_below` describe a precedence
# between doctrine sections that has no analogue here; and `not_here` is a
# boundary statement the doctrine's gates read. Requiring a field no gate reads
# and no assembly renders is how a frontmatter block turns into ceremony.
REQUIRED = ("name", "kind", "version", "applies_to", "description", "change_policy")

_OBJECTIVES_SUBDIR = "objectives"
# Their own directory: `nora/dreamer` is bind-mounted, so it can reach an
# older image that scans only `objectives/`. A new directory is one it never reads.
_SKILLS_SUBDIR = "skills"

# The tag the objective arrives in, so the model sees where the authored text
# ends and the XML-framed input begins.
OBJECTIVE_TAG = "dreamer_objective"


def render_part(*, tag: str, name: str, body: str) -> str:
    """Exactly the bytes of the assembled prompt: one function, so the text
    and its hash cannot differ. Only `name` is rendered, escaped; descriptions
    are repo metadata and an attribute never says what a part contains."""
    return "\n".join((
        f'<{tag} name="{escape_attr(name)}">',
        body.strip("\n"),
        f"</{tag}>",
    ))


@dataclass(frozen=True)
class InstructionSet:
    """One run's instruction: the text sent, its digest stamped on every row
    the run writes, and `{name: version}`. One object, so the text and the
    digest cannot disagree."""

    text: str
    sha256: str
    versions: dict[str, int]


@dataclass(frozen=True)
class DreamerSkill:
    """A skill the Cognition session injects after its instruction, per agenda
    tool surface (`SessionGuidance`).

    `instructions` is exactly the text injected (the body, its leading and
    trailing blank lines dropped) and `sha256` is over exactly that, so the
    value a session row records in `skill_versions` names what the model read;
    the skill's `name` is the key it is recorded under and the heading it is
    injected beneath, so the pair names the whole injected part. The file
    itself is one of the corpus's files, so each load of it is also kept,
    content-addressed, in `revision_blob` (`nora.app.revisions`)."""

    name: str
    instructions: str
    sha256: str
    version: int


@dataclass(frozen=True)
class _Corpus:
    objectives: dict[str, ParsedDocument]
    skills: dict[str, ParsedDocument]


class DreamerInstructions:
    """`nora/dreamer/`: `objectives/` (each job's whole prompt) and `skills/`
    (Cognition session guidance), hot-reloaded on mtime; strict mode raises on
    a malformed file, lenient skips it and its adaptor then fails loudly."""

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
        """The Dreamer's objective and skill files currently served and
        when they were loaded (`nora.app.revisions` records each load)."""
        return self._watcher.loaded()

    def for_objective(self, name: str) -> InstructionSet:
        """One objective, tagged (`render_part`), hashed and versioned.

        The tag matches the XML-framed INPUT that follows as the first user
        message (`<transcript>`, `<standing_prior>`, every `ContextBlock`).
        """
        corpus = self._current()
        cached = self._cache.get(name)
        if cached is not None:
            return cached
        objective = self._objective(corpus, name)
        # The text below IS the hashed string: assembling it one way and hashing
        # it another is how a digest stops naming what was sent.
        part = render_part(tag=OBJECTIVE_TAG, name=objective.name, body=objective.body)
        instructions = InstructionSet(
            text=part,
            sha256=instruction_sha256(part),
            versions={objective.name: _version(objective)},
        )
        self._cache[name] = instructions
        return instructions

    def objective_body(self, name: str) -> str:
        """One objective's body, exactly as it is on disk.

        The seam the two observers hold (their `_ObjectiveSource` duck-type): a
        SOURCE rather than a string, because the text hot-reloads and an
        observer must re-read it per tick rather than capture it at
        construction.
        """
        return self._objective(self._current(), name).body

    def _objective(self, corpus: _Corpus, name: str) -> ParsedDocument:
        """One objective by name, or a refusal that names the ones there."""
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
            objectives=objectives,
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
