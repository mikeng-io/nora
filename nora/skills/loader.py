"""List names and activation hints each turn. Fetch bodies on demand. Operator skills may add
procedure but never relax doctrine. Untrusted messages cannot introduce sources. Strict checks
reject malformed files, the portal silently skips them, and the live agent uses its own Strands
loader so these checks cannot guard runtime, except that `skill_sources` composes a configured
provider variant here and passes sibling directories to Strands unchanged."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from nora.domain.blocks import ContextBlock, render_elements
from nora.domain.composed import compose_body

# Match the AgentSkills name rule for compatibility and to exclude paths, URLs and inline sources.
_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
_MAX_NAME = 64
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
    if len(name) > _MAX_NAME or not _NAME_RE.match(name):
        raise SkillError(
            f"{path.name}: name {name!r} must be 1-{_MAX_NAME} lowercase "
            "alphanumeric characters or hyphens, not starting or ending with one"
        )
    description = str(meta.pop("description")).strip()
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
    )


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
    """Load only from the operator's directory, with each SKILL.md under its matching name, plus
    an optional `<skill>/providers/<variant>.md` appendix selected by deployment config. Messages
    cannot select sources."""

    def __init__(
        self,
        dir: Path,
        *,
        strict: bool = True,
        variants: Mapping[str, str] | None = None,
    ) -> None:
        self._dir = Path(dir)
        self._strict = strict
        self._variants: dict[str, str] = dict(variants or {})
        self._applied_variants: set[str] = set()
        self._skills: dict[str, Skill] = {}
        self._scan()

    def _scan(self) -> None:
        skills: dict[str, Skill] = {}
        for child in sorted(p for p in self._dir.iterdir() if p.is_dir()):
            md = _skill_md(child)
            if md is None:
                continue
            try:
                skill = parse_skill(md)
            except SkillError:
                if self._strict:
                    raise
                continue
            if skill.name != child.name:
                msg = (f"{md}: skill name {skill.name!r} does not match its "
                       f"directory {child.name!r}")
                if self._strict:
                    raise SkillError(msg)
                continue
            if skill.name in skills:
                raise SkillError(f"duplicate skill name {skill.name!r}")
            variant = self._variants.get(skill.name, "")
            if variant and _NAME_RE.match(variant):
                guide_path = child / "providers" / f"{variant}.md"
                if guide_path.is_file():
                    guide = guide_path.read_text(encoding="utf-8").strip()
                    if guide:
                        body = (
                            f"{skill.instructions}\n\n"
                            f"## Writing for the model that draws it\n\n{guide}"
                        )
                        skill = Skill(
                            name=skill.name,
                            description=skill.description,
                            instructions=body,
                            path=skill.path,
                            sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
                            metadata=skill.metadata,
                        )
                        self._applied_variants.add(skill.name)
            skills[skill.name] = skill
        self._skills = skills

    def available(self) -> tuple[Skill, ...]:
        """Every loaded skill, name-ordered — the progressive-disclosure metadata."""
        return tuple(self._skills[name] for name in sorted(self._skills))

    def resolve(self, name: str) -> Skill | None:
        """Look up an installed name or return None. Reject path, URL and inline forms before lookup
        so a message cannot introduce a new source."""
        if not isinstance(name, str) or not _NAME_RE.match(name):
            return None
        return self._skills.get(name)

    def render_available(self) -> str:
        """The `<available_skills>` block for the system prompt (progressive
        disclosure) — the vended AgentSkills shape.
        Bodies are NOT included; only name and when-to-load.
        """
        # Mark the list as operator-authored. Identifying fields use attributes to avoid per-field
        # block descriptions.
        body = "No skills are currently available."
        if self._skills:
            body = render_elements(
                list(self.available()), tag="skill",
                attrs=lambda sk, _i: (
                    ("name", sk.name), ("when_to_load", sk.description),
                ),
                # The BODY is never included — that is progressive disclosure,
                # and it is why this block can list every skill cheaply.
                body=lambda _sk: "",
            )
        return ContextBlock(
            name="available_skills", body=compose_body(body),
        ).render()


def _compose_variant(child: Path, variant: str) -> Skill | None:
    if not variant or not _NAME_RE.match(variant):
        return None
    md = _skill_md(child)
    guide_path = child / "providers" / f"{variant}.md"
    if md is None or not guide_path.is_file():
        return None
    try:
        skill = parse_skill(md)
    except SkillError:
        return None
    if skill.name != child.name:
        return None
    guide = guide_path.read_text(encoding="utf-8").strip()
    if not guide:
        return None
    body = f"{skill.instructions}\n\n## Writing for the model that draws it\n\n{guide}"
    return Skill(
        name=skill.name,
        description=skill.description,
        instructions=body,
        path=skill.path,
        sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        metadata=skill.metadata,
    )


def skill_sources(
    skills_dir: str | Path,
    variants: Mapping[str, str] | None = None,
) -> list[tuple[Skill, Path] | Path]:
    """Resolve `skills_dir` to raw sibling paths plus `(Skill, dir)` for variant skills."""
    path = Path(skills_dir)
    if not variants or not path.is_dir():
        return [path]
    sources: list[tuple[Skill, Path] | Path] = []
    any_applied = False
    for child in sorted(p for p in path.iterdir() if p.is_dir()):
        if _skill_md(child) is None:
            continue
        composed = _compose_variant(child, variants.get(child.name, ""))
        if composed is not None:
            sources.append((composed, child))
            any_applied = True
        else:
            sources.append(child)
    return sources if any_applied else [path]


def _skill_md(skill_dir: Path) -> Path | None:
    for name in ("SKILL.md", "skill.md"):
        candidate = skill_dir / name
        if candidate.is_file():
            return candidate
    return None
