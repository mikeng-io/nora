"""The `skills` tool, built per pass from that pass's skill catalogue.

Nora's own replacement for the framework's directory skill loader: the same name and argument, but
it loads only from the catalogue the pass was given, authored and learned alike. The call and its
result (name, status, source) are recorded with the pass's other tool calls; nothing else stores
a load.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from nora.skills.catalogue import SkillCatalogue

from .ports import ToolSpec, adapt
from .shelf_hook import ShelfLoader

SKILLS_TOOL = "skills"


def build_skills_tool(catalogue: SkillCatalogue) -> Any:
    async def skills(skill_name: str) -> dict:
        """Load the full instructions of one skill in your available_skills list. Call this once,
        when a task takes several steps and matches a skill's when_to_load line. Your other
        instructions come first.

        Only a listed name loads. Returns status `ok` with the instructions and their source,
        `nothing_found` when the name is not listed here, or `unavailable` when the skill
        cannot be read now.

        Args:
            skill_name: The exact name of one skill in your available_skills list.
        """
        return await catalogue.load(skill_name)

    return adapt(ToolSpec(
        name=SKILLS_TOOL, description="", schema={}, call=skills,
        side_effect_state="none", idempotency="idempotent", retry="safe",
        output_contract="three_state",
    ))


def offered_tool_names(tools: Iterable[Any], hooks: Iterable[Any] = ()) -> frozenset[str]:
    """Every tool the pass can call: the ones it holds and the ones its shelf loads by name."""
    names = {name for t in tools if (name := getattr(t, "tool_name", ""))}
    for hook in hooks:
        if isinstance(hook, ShelfLoader):
            names |= hook.shelved_names()
    return frozenset(names)
