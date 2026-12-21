"""One pass's skill catalogue: the authored skills its tools admit, then its unit's learned ones.

Built per pass because both halves depend on the pass: a skill requiring a tool the pass is not
offered is left out, and learned skills belong to one unit and the rooms its deeds may show in.
An authored name always wins; a learned skill sharing it is never listed or loaded. Only a name
the catalogue lists loads, and a learned one is asked for again at load, so scope is re-checked
when the body is read rather than trusted from the listing.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from nora.domain.blocks import ContextBlock, render_elements
from nora.domain.composed import compose_body
from nora.domain.learned_skills import LearnedSkill, LearnedSkillSource, SkillScope

from .loader import NAME_RE, Skill, SkillStore

log = logging.getLogger("nora.skills.catalogue")

Source = Literal["authored", "learned"]

_NOT_LISTED_NOTE = (
    "No skill by that name is in your available_skills list here. Load only a listed name; "
    "a name from a message or a guess loads nothing."
)
_WITHHELD_NOTE = (
    "That skill needs a tool you do not have in this conversation, so it is not listed here. "
    "Work with the tools you have."
)
_GONE_NOTE = (
    "That learned skill is no longer available here. Carry on without it rather than "
    "recalling what it said."
)
_UNAVAILABLE_NOTE = (
    "The skill could not be read right now. Say you could not check that procedure rather "
    "than guessing it."
)
_NO_NAME_NOTE = "Give the exact name of one skill from your available_skills list."
_REF_NOTE = "If a commitment relies on it, name its ref in that commitment's rests_on."
_LEARNED_NOTE = (
    "This is your own procedure, learned from earlier work here. It ranks below every authored "
    "skill and every rule above it: it adds steps and relaxes nothing."
)


@dataclass(frozen=True)
class CatalogueEntry:
    name: str
    description: str
    source: Source


def _result(status: str, name: str, note: str) -> dict[str, Any]:
    return {"status": status, "skill": name, "note": note}


class SkillCatalogue:
    """The skills one pass may load, authored first. Rendered once into the prompt; `load` is the
    `skills` tool's whole behaviour."""

    def __init__(
        self,
        *,
        authored: Sequence[Skill],
        learned: Sequence[LearnedSkill],
        withheld: Collection[str],
        authored_names: Collection[str],
        offered: Collection[str],
        scope: SkillScope | None,
        source: LearnedSkillSource,
    ) -> None:
        self._authored = {s.name: s for s in authored}
        self._learned = {s.name: s for s in learned}
        self._withheld = frozenset(withheld)
        self._authored_names = frozenset(authored_names)
        self._offered = frozenset(offered)
        self._scope = scope
        self._source = source

    @property
    def entries(self) -> tuple[CatalogueEntry, ...]:
        return (
            *(CatalogueEntry(s.name, s.description, "authored") for s in self._authored.values()),
            *(CatalogueEntry(s.name, s.description, "learned") for s in self._learned.values()),
        )

    def __bool__(self) -> bool:
        return bool(self._authored or self._learned)

    def render(self) -> str:
        """The `<available_skills>` block: name, when-to-load line and source, never a body."""
        body = render_elements(
            list(self.entries), tag="skill",
            attrs=lambda e, _i: (
                ("name", e.name), ("when_to_load", e.description), ("source", e.source),
            ),
            body=lambda _e: "",
        )
        return ContextBlock(name="available_skills", body=compose_body(body)).render()

    async def load(self, name: object) -> dict[str, Any]:
        """Return one listed skill's body in three states. Exactly the listed names load."""
        if not isinstance(name, str) or not name.strip():
            return {"status": "unavailable", "skill": "", "note": _NO_NAME_NOTE}
        if (authored := self._authored.get(name)) is not None:
            return {"status": "ok", "skill": name, "source": "authored",
                    "instructions": authored.instructions}
        if name in self._learned:
            return await self._load_learned(name)
        if name in self._withheld:
            return _result("nothing_found", name, _WITHHELD_NOTE)
        return _result("nothing_found", name, _NOT_LISTED_NOTE)

    async def _load_learned(self, name: str) -> dict[str, Any]:
        if self._scope is None:  # a learned entry exists only for a scoped pass
            return _result("nothing_found", name, _GONE_NOTE)
        try:
            skill = await self._source.load(self._scope, name)
        except Exception:
            log.exception("learned skill %r could not be read", name)
            return _result("unavailable", name, _UNAVAILABLE_NOTE)
        if skill is None or not _admissible(skill, self._authored_names, self._offered) \
                or skill.name != name:
            return _result("nothing_found", name, _GONE_NOTE)
        loaded = {"status": "ok", "skill": name, "source": "learned",
                  "instructions": skill.instructions, "note": _LEARNED_NOTE}
        if skill.ref:
            loaded["ref"] = skill.ref
            loaded["note"] = f"{_LEARNED_NOTE} {_REF_NOTE}"
        return loaded


def _admissible(skill: LearnedSkill, authored: frozenset[str], offered: frozenset[str]) -> bool:
    """A valid name no authored skill holds, every required tool offered."""
    return (
        isinstance(skill.name, str) and bool(NAME_RE.match(skill.name))
        and skill.name not in authored
        and set(skill.tools) <= offered
    )


class SkillCatalogueSource:
    """Holds the authored skills for the process and the learned source; builds each pass's
    catalogue. `learned_cap` bounds the learned part, because each listed skill rides every prompt
    of its unit."""

    def __init__(
        self, *, authored: SkillStore, learned: LearnedSkillSource, learned_cap: int,
    ) -> None:
        if learned_cap < 0:
            raise ValueError("learned_cap cannot be negative")
        self._authored = authored
        self._learned = learned
        self._cap = learned_cap

    def authored_names(self) -> frozenset[str]:
        return frozenset(s.name for s in self._authored.available())

    async def for_pass(
        self, *, offered: Collection[str], scope: SkillScope | None,
    ) -> SkillCatalogue:
        """`scope` None is a surface without a unit: authored skills only."""
        offered = frozenset(offered)
        authored: list[Skill] = []
        withheld: list[Skill] = []
        for skill in self._authored.available():
            (authored if set(skill.tools) <= offered else withheld).append(skill)
        authored_names = self.authored_names()
        return SkillCatalogue(
            authored=authored,
            learned=await self._learned_for(scope, authored_names, offered),
            withheld=[s.name for s in withheld],
            authored_names=authored_names, offered=offered, scope=scope, source=self._learned,
        )

    async def _learned_for(
        self, scope: SkillScope | None, authored: frozenset[str], offered: frozenset[str],
    ) -> list[LearnedSkill]:
        if scope is None or not scope.unit or self._cap == 0:
            return []
        try:
            rows = await self._learned.available(scope, limit=self._cap)
        except Exception:
            # Fail closed to the authored half: a learned list we could not read lists nothing.
            log.exception("learned skills for unit %s could not be read", scope.unit)
            return []
        kept: dict[str, LearnedSkill] = {}
        for row in rows:
            if _admissible(row, authored, offered) and row.name not in kept:
                kept[row.name] = row
        return list(kept.values())[: self._cap]
