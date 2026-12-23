"""Read the operator's authored skills: names and when-to-load lines for every prompt, bodies on
demand. Operator skills may add procedure but never relax doctrine. Untrusted messages cannot
introduce sources. Strict checks reject malformed files; the live catalogue and the portal skip
them with a warning, so one bad file cannot sink a turn or the endpoint."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from nora.domain.learned_skills import NAME_MAX as _MAX_NAME
from nora.domain.learned_skills import NAME_RE as NAME_RE
from nora.domain.learned_skills import TOOL_RE as _TOOL_RE

log = logging.getLogger("nora.skills")

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.DOTALL)
_REQUIRED = ("name", "description")

# Refuse authority and change-policy metadata because doctrine and Dreamer never read skill files
# and the portal is read-only. Accepting these fields would imply unenforced authority.
_FORBIDDEN_AUTHORITY_KEYS = ("authority_above", "authority_below", "change_policy")


class SkillError(Exception):
    """A skill problem that stops the process (strict) or skips the file (lenient)."""


@dataclass(frozen=True)
class Skill:
    name: str
    description: str          # the when-to-load line — the only body text in the prompt
    instructions: str         # the markdown body — reaches the model only on activation
    path: Path
    sha256: str
    metadata: dict[str, Any]
    #: The tools its procedure requires, from the `tools` frontmatter key; empty means none.
    #: A mention of what to use instead is not a requirement.
    tools: tuple[str, ...] = ()
    #: What people read of it, from the `for_people` key: its `title`, and `when` it is used in one
    #: plain sentence. Never shown to the model; empty when the file has none.
    for_people: Mapping[str, str] = field(default_factory=dict)


def parse_skill(path: Path) -> Skill:
    """Parse one SKILL.md into a `Skill`. Frontmatter needs `name` + `description`."""
    text = Path(path).read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(text)
    if not match:
        raise SkillError(f"{path.name}: missing YAML frontmatter")
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise SkillError(f"{path.name}: unparseable frontmatter: {exc}") from exc
    if not isinstance(meta, dict):
        raise SkillError(f"{path.name}: frontmatter must be a mapping")
    missing = [k for k in _REQUIRED if not str(meta.get(k, "")).strip()]
    if missing:
        keys = ", ".join(repr(k) for k in missing)
        raise SkillError(f"{path.name}: missing or empty required key(s): {keys}")
    carried = [k for k in _FORBIDDEN_AUTHORITY_KEYS if k in meta]
    if carried:
        keys = ", ".join(repr(k) for k in carried)
        raise SkillError(
            f"{path.name}: carries authority key(s) {keys} — a skill is not "
            "in the doctrine authority graph and nothing here reads them; "
            "remove from front matter (issue #187 finding 3)"
        )
    name = str(meta.pop("name")).strip()
    if len(name) > _MAX_NAME or not NAME_RE.match(name):
        raise SkillError(
            f"{path.name}: name {name!r} must be 1-{_MAX_NAME} lowercase "
            "alphanumeric characters or hyphens, not starting or ending with one"
        )
    description = str(meta.pop("description")).strip()
    tools = _declared_tools(path, meta.pop("tools", None))
    for_people = _words_for_people(path, meta.pop("for_people", None))
    body = match.group(2).strip("\n")
    if not body.strip():
        raise SkillError(f"{path.name}: a skill with no instructions bundles nothing")
    return Skill(
        name=name,
        description=description,
        instructions=body,
        path=Path(path),
        sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        metadata=dict(meta),
        tools=tools,
        for_people=for_people,
    )


def _words_for_people(path: Path, raw: object) -> dict[str, str]:
    """The `for_people` key: a `title` and a `when`, both or neither."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or set(raw) != {"title", "when"} or not all(
        isinstance(words, str) and words.strip() for words in raw.values()
    ):
        raise SkillError(f"{path.name}: 'for_people' must hold a title and a when")
    return {key: words.strip() for key, words in raw.items()}


def _declared_tools(path: Path, raw: object) -> tuple[str, ...]:
    """The `tools` key: a list of tool names, absent or empty meaning none."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(
        isinstance(t, str) and _TOOL_RE.match(t) for t in raw
    ):
        raise SkillError(f"{path.name}: 'tools' must be a list of tool names, got {raw!r}")
    return tuple(dict.fromkeys(raw))


_IMAGE_GEN_PROVIDER_VARIANTS: dict[str, str] = {
    "vertex": "vertex",
    "openai": "openai",
    "openai_codex": "openai",
    "xai": "xai",
}


def image_gen_skill_variant(provider: str) -> str:
    """Map an `[image_gen].provider` config value to its provider guide name, or `""`."""
    return _IMAGE_GEN_PROVIDER_VARIANTS.get(provider.strip().lower(), "")


def skill_variants_for(*, image_gen_provider: str = "") -> dict[str, str]:
    """Build the operator skill-variant map from deployment provider choices."""
    variants: dict[str, str] = {}
    img_variant = image_gen_skill_variant(image_gen_provider)
    if img_variant:
        variants["image-generation"] = img_variant
    return variants


class SkillStore:
    """Operator directories only: one holding a SKILL.md is a skill, any other a parent of skills.
    `<skill>/providers/<variant>.md` is appended by config. A name two directories share stops the
    process, so nothing is shadowed by load order. A tool outside `known_tools` is malformed."""

    def __init__(
        self,
        dirs: Path | Sequence[Path],
        *,
        strict: bool = True,
        variants: Mapping[str, str] | None = None,
        known_tools: Collection[str] | None = None,
    ) -> None:
        self._dirs = [Path(dirs)] if isinstance(dirs, (str, Path)) else [Path(d) for d in dirs]
        self._strict = strict
        self._variants: dict[str, str] = dict(variants or {})
        self._known_tools = None if known_tools is None else frozenset(known_tools)
        self._skills: dict[str, Skill] = {}
        self._scan()

    def _scan(self) -> None:
        skills: dict[str, Skill] = {}
        for child in self._skill_dirs():
            skill = self._read(child)
            if skill is None:
                continue
            if skill.name in skills:
                raise SkillError(f"duplicate skill name {skill.name!r}")
            skills[skill.name] = skill
        self._skills = skills

    def _skill_dirs(self) -> list[Path]:
        found: list[Path] = []
        for root in self._dirs:
            if _skill_md(root) is not None:
                found.append(root)
            elif root.is_dir():
                found.extend(sorted(p for p in root.iterdir() if p.is_dir()))
        return found

    def _read(self, child: Path) -> Skill | None:
        md = _skill_md(child)
        if md is None:
            return None
        try:
            skill = parse_skill(md)
            if skill.name != child.name:
                raise SkillError(
                    f"{md}: skill name {skill.name!r} does not match its directory {child.name!r}"
                )
            unknown = sorted(set(skill.tools) - self._known_tools) if self._known_tools else []
            if unknown:
                raise SkillError(f"{md}: declares tool(s) {unknown} that are not registered")
        except SkillError as exc:
            if self._strict:
                raise
            log.warning("skipping a malformed skill: %s", exc)
            return None
        return _with_variant(skill, child, self._variants.get(skill.name, ""))

    def available(self) -> tuple[Skill, ...]:
        """Every loaded skill, name-ordered — the progressive-disclosure metadata."""
        return tuple(self._skills[name] for name in sorted(self._skills))

    def resolve(self, name: str) -> Skill | None:
        """Look up an installed name or return None. Reject path, URL and inline forms before lookup
        so a message cannot introduce a new source."""
        if not isinstance(name, str) or not NAME_RE.match(name):
            return None
        return self._skills.get(name)


def _with_variant(skill: Skill, child: Path, variant: str) -> Skill:
    """Append the deployment's provider guide when one is configured and present."""
    if not variant or not NAME_RE.match(variant):
        return skill
    guide_path = child / "providers" / f"{variant}.md"
    if not guide_path.is_file():
        return skill
    guide = guide_path.read_text(encoding="utf-8").strip()
    if not guide:
        return skill
    body = f"{skill.instructions}\n\n## Writing for the model that draws it\n\n{guide}"
    return replace(
        skill, instructions=body, sha256=hashlib.sha256(body.encode("utf-8")).hexdigest())


def _skill_md(skill_dir: Path) -> Path | None:
    for name in ("SKILL.md", "skill.md"):
        candidate = skill_dir / name
        if candidate.is_file():
            return candidate
    return None
