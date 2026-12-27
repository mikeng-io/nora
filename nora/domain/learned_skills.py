"""The learned half of a pass's skill catalogue: the port its source answers through.

A learned skill is a row of one unit, scoped by the deeds it came from. The catalogue asks the
source once per pass for the skills a room may see and again, by exact name, when one is loaded,
so a skill retired or moved out of scope mid-pass does not load. A source that cannot answer
raises; the catalogue reads that as unavailable, never as "this unit has none".
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from nora.domain.lineage import LiveRoom

#: One name rule for authored and learned skills: lowercase words and single hyphens, which
#: excludes paths, URLs and inline sources.
NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
NAME_MAX = 64
#: A declared tool name has the registry's charset; the reader checks it is registered.
TOOL_RE = re.compile(r"^[a-z0-9_]{1,64}$")


def valid_name(name: object) -> bool:
    return isinstance(name, str) and len(name) <= NAME_MAX and bool(NAME_RE.match(name))


@dataclass(frozen=True)
class SkillScope:
    """The pass a catalogue serves: its unit, the room it runs in, and who is there if known."""

    unit: str
    platform: str
    conversation_id: str
    live: LiveRoom | None = None


@dataclass(frozen=True)
class LearnedSkill:
    name: str
    #: The when-to-load line, the only part every prompt carries.
    description: str
    #: The markdown body, sent only when the skill is loaded.
    instructions: str
    #: The tools it requires; a pass not offered all of them does not list it.
    tools: tuple[str, ...] = ()
    #: The handle a decision names to rest on it, set when the body is loaded in a pass.
    ref: str | None = None


class LearnedSkillSource(Protocol):
    async def available(self, scope: SkillScope, *, limit: int) -> Sequence[LearnedSkill]:
        """The unit's live learned skills this room may see, at most `limit`."""
        ...

    async def load(self, scope: SkillScope, name: str) -> LearnedSkill | None:
        """The named skill if it is still live and in scope, else None."""
        ...


class NullLearnedSkills:
    """No learned skills: the source until the graph holds them."""

    async def available(self, scope: SkillScope, *, limit: int) -> Sequence[LearnedSkill]:
        return ()

    async def load(self, scope: SkillScope, name: str) -> LearnedSkill | None:
        return None
