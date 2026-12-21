"""Skill catalogue wiring: the authored skill directories and the learned-skill source."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.app.plugins import plugin_skill_dirs
from nora.domain.learned_skills import LearnedSkillSource, NullLearnedSkills
from nora.memory import SkillRules
from nora.skills.catalogue import SkillCatalogueSource
from nora.skills.loader import SkillStore, skill_variants_for


def skill_dirs(cfg: Any) -> list[Path]:
    """The authored skill directories, core's first, then each enabled plugin's."""
    core = cfg.doctrine.dir.parent / "skills"
    return [core, *plugin_skill_dirs(cfg, core)]


def known_tools(cfg: Any) -> frozenset[str]:
    """Core's tools and every enabled plugin's, whether or not the registry has joined them to
    the catalogue yet: a plugin's skill or a learned skill may name a plugin tool."""
    return frozenset(NATIVE_TOOLS) | {
        name for active in cfg.active_plugins for name in active.plugin.tools
    }


def skill_catalogue_source(
    cfg: Any, *, learned: LearnedSkillSource | None = None,
) -> SkillCatalogueSource:
    """Authored skills read once for the process. Lenient: a malformed file is skipped with a
    warning, as a turn must not fail over one; the shipped files are held strict by tests."""
    return SkillCatalogueSource(
        authored=SkillStore(
            skill_dirs(cfg), strict=False,
            variants=skill_variants_for(image_gen_provider=cfg.image_gen.provider),
            known_tools=known_tools(cfg),
        ),
        learned=learned if learned is not None else NullLearnedSkills(),
        learned_cap=cfg.skills.learned_per_unit,
    )


def learned_skill_rules(cfg: Any, skills: SkillCatalogueSource) -> Callable[[], SkillRules]:
    """What admission holds a learned skill to: registered tools, the authored names it may not
    shadow, and the same per-unit cap the catalogue lists."""
    tools = known_tools(cfg)

    def rules() -> SkillRules:
        return SkillRules(
            registered_tools=tools, authored_names=skills.authored_names(),
            min_deeds=cfg.skills.learned_min_deeds, cap=cfg.skills.learned_per_unit,
        )

    return rules
