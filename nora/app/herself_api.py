"""Route declarations for `system` `tools` and `skills`: what Nora can do and has learned to do, for
everyone signed in (docs/design/agent/skills.md «What people read of her»).

The public door holds nothing of a running Nora, so what is on is read from the settings and files
both processes have, and never from a key: a listed tool may still lack its own."""

from __future__ import annotations

import asyncio
import logging
import unicodedata
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nora.agent.catalog.entries import CORE_TOOL_NAMES, NATIVE_TOOLS
from nora.agent.catalog.groups import (
    CARD_TOOLS,
    COMPUTER_TOOLS,
    DOCUMENT_TOOLS,
    SUBAGENT_TOOLS,
    VIDEO_TOOLS,
)
from nora.agent.catalog.model import NativeTool, ToolGroup
from nora.agent.egress import LeakGuard
from nora.agent.surface import MUSIC_TOOLS
from nora.app.composition_skills import known_tools, skill_dirs
from nora.doctrine.loader import AUDIENCES, Doctrine, render_section
from nora.domain.api import (
    PEOPLE_AND_MCP,
    ByCaller,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.prompt import undash
from nora.domain.values import now_utc
from nora.skills.loader import Skill, SkillStore
from nora.web.v1 import CollectionRoute, open_to_mcp

if TYPE_CHECKING:
    from nora.config import Config
    from nora.doctrine.loader import DoctrineStore
    from nora.memory import ShownSkill

log = logging.getLogger("nora.app.herself_api")

_TOOLS, _SKILLS = "system.tools", "system.skills"
_INSTALLATION = Scope(kind=ScopeKind.INSTALLATION)
_SELF = Scope(kind=ScopeKind.SELF)

#: No setting switches this one, only its key, and a credential's presence is told to nobody.
ONLY_A_KEY = frozenset({"gif_search"})
_SCOPED_COMPUTER = frozenset({"computer_capture", "computer_cancel"})

#: What `[section] enabled` turns on. A tool in no row here is on in every installation.
_SWITCHES: tuple[tuple[frozenset[str], Callable[[Config], bool]], ...] = (
    (DOCUMENT_TOOLS, lambda c: c.documents.enabled),
    (CARD_TOOLS, lambda c: c.cards.enabled),
    (COMPUTER_TOOLS, lambda c: c.computer.enabled),
    (_SCOPED_COMPUTER, lambda c: c.computer.scoped.enabled),
    (frozenset({"web_browse"}),
     lambda c: c.computer.scoped.enabled and c.computer.browse.enabled),
    (SUBAGENT_TOOLS, lambda c: c.subagent.enabled),
    (VIDEO_TOOLS, lambda c: c.video_gen.enabled),
    (frozenset({"image_create"}), lambda c: c.image_gen.enabled),
    (frozenset({"media_fetch", "media_search"}), lambda c: c.media.enabled),
    (frozenset({"recognition_cancel"}), lambda c: c.media.recognition.enabled),
    (frozenset({"web_search", "web_fetch"}), lambda c: c.search.enabled),
    (frozenset({"file_fetch"}), lambda c: c.external_files.enabled),
    (frozenset({"route_search"}), lambda c: c.route.enabled),
    (frozenset({"place_read"}), lambda c: c.route.enabled or c.presence.enabled),
    (frozenset({"location_read", "location_query", "routine_read", "place_list"}),
     lambda c: c.presence.enabled),
    (frozenset({"activity_read", "activity_query"}),
     lambda c: c.online.enabled or c.platforms.discord.enabled),
    # Nora offers `social_read` everywhere, but with social reading off it finds nothing.
    (frozenset({"social_fetch", "social_search", "social_read"}),
     lambda c: c.social.enabled or c.social.instagram.enabled),
    (frozenset({"social_engage"}), lambda c: _acts_socially(c) and c.social.actions.tier1_enabled),
    (frozenset({"social_relation"}),
     lambda c: _acts_socially(c) and c.social.actions.tier2_enabled),
    (MUSIC_TOOLS, lambda c: c.api.public.enabled or (
        c.music.enabled and c.platforms.discord.enabled)),
)


def _acts_socially(cfg: Config) -> bool:
    actions = cfg.social.actions
    return actions.enabled and "instagram" in actions.enabled_networks


def tools_switched_on(cfg: Config) -> dict[str, NativeTool]:
    """Each tool the settings switch on, core's and each enabled plugin's, by name. A plugin that
    is not enabled contributes none."""
    off = ONLY_A_KEY.union(*(names for names, on in _SWITCHES if not on(cfg)))
    tools = {name: NATIVE_TOOLS[name] for name in CORE_TOOL_NAMES - off}
    for active in cfg.active_plugins:
        tools.update(active.plugin.tools)
    return dict(sorted(tools.items()))


#: One member's learned skills in one unit, as the memory area lets them be seen.
LearnedShown = Callable[[str, str], Awaitable[Read[Page["ShownSkill"]]]]


#: The words as they may be told: None for none, and for any the doctrine check refuses.
Screen = Callable[[str], str | None]


def _folded(text: str) -> str:
    """One form for the doctrine and the words told: no case, no styled letters, no em dash."""
    return undash(unicodedata.normalize("NFKD", text)).casefold()


def doctrine_screen(doctrines: tuple[Doctrine, ...], canary: str) -> Screen:
    """Refuse words that hold 40 characters or more of any audience's doctrine as they stand there,
    whatever their case, or the canary. A shorter run or a paraphrase passes."""
    sections = {section.name: section for doctrine in doctrines for section in doctrine.sections}
    text = _folded("\n".join(render_section(
        kind=s.kind, name=s.name, description=s.description, body=s.body,
    ) for s in sections.values()))
    guard = LeakGuard(Doctrine((), text, text, "", "", 0), _folded(canary))
    return lambda words: words if words and guard.check(_folded(words)) is None else None


@dataclass(frozen=True)
class Told:
    """The fixed words, screened against one state of the doctrine, and the screen itself."""

    doctrine: tuple[str, ...]
    screen: Screen
    tools: tuple[SystemTool, ...]
    authored: tuple[SystemSkill, ...]


@dataclass
class Herself:
    """What this installation switched on and wrote, and the reads and guards it is told under."""

    tools: Mapping[str, NativeTool]
    authored: tuple[Skill, ...]
    doctrine: DoctrineStore
    canary: str
    #: Whether a unit's learned skills are listed at all (`[skills] learned_per_unit`).
    learns: bool
    _told: Told | None = field(default=None, init=False, repr=False)
    _telling: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)

    @classmethod
    def from_config(cls, cfg: Config, doctrine: DoctrineStore) -> Herself:
        """Read once for the process; a malformed skill file is skipped, as her catalogue does."""
        store = SkillStore(skill_dirs(cfg), strict=False, known_tools=known_tools(cfg))
        return cls(tools=tools_switched_on(cfg), authored=store.available(), doctrine=doctrine,
                   canary=cfg.doctrine.canary, learns=cfg.skills.learned_per_unit > 0)

    def can_use(self, skill: Skill | ShownSkill) -> bool:
        """Whether every tool the skill needs is on; she is not offered it otherwise."""
        return set(skill.tools) <= self.tools.keys()

    def wrote(self, name: str) -> bool:
        """Whether an authored skill holds this name, which a learned one then cannot."""
        return any(skill.name == name for skill in self.authored)

    async def told(self) -> Told:
        """What is told of her, screened once for each state of the doctrine and off the event
        loop: comparing with the whole of it takes longer than a request may hold the others."""
        doctrines = tuple(self.doctrine.get(applies_to=audience) for audience in AUDIENCES)
        state = tuple(doctrine.sha256 for doctrine in doctrines)
        async with self._telling:
            if self._told is None or self._told.doctrine != state:
                self._told = await asyncio.to_thread(self._tell, doctrines, state)
            return self._told

    def _tell(self, doctrines: tuple[Doctrine, ...], state: tuple[str, ...]) -> Told:
        screen = doctrine_screen(doctrines, self.canary)
        tools = tuple(
            SystemTool(id=name, group=words.group, description=screen(words.does),
                       title=screen(words.title) or _spoken(name))
            for name, tool in self.tools.items() if (words := tool.for_people) is not None)
        authored = tuple(
            SystemSkill(id=skill.name, kind="authored", title=title,
                        when=screen(skill.for_people.get("when", "")),
                        unit=None, learned_at=None, rests_on=None, state=None)
            for skill in self.authored if self.can_use(skill)
            and (title := screen(skill.for_people.get("title") or _spoken(skill.name))))
        return Told(state, screen, tools, authored)

    def learned(
        self, skills: tuple[ShownSkill, ...], unit: str, screen: Screen,
    ) -> tuple[SystemSkill, ...]:
        """The learned skills as they may be told, by id. One whose title, its id in words, may
        not be told is left out whole."""
        return tuple(
            SystemSkill(id=skill.name, kind="learned", title=title, when=screen(skill.when),
                        unit=unit, learned_at=skill.learned_at, rests_on=skill.rests_on,
                        state=skill.state)
            for skill in sorted(skills, key=lambda skill: skill.name)
            if self.learns and self.can_use(skill) and not self.wrote(skill.name)
            and (title := screen(_spoken(skill.name))))


@open_to_mcp("id", "title", "group", "description")
class SystemTool(BaseModel):
    """One tool that is switched on. Never its instruction, its settings or its limits."""

    id: str = Field(description="Such as `web_search`: what the list orders by.")
    title: str = Field(description="What people call it, in a few plain English words.")
    group: ToolGroup = Field(description="What it is about; `other` for what fits no group.")
    description: str | None = Field(
        description="What it does, in one plain English sentence. Null when it may not be told.")


@open_to_mcp(
    "id", "title", "kind", "when", "unit", "learned_at", "rests_on", "state")
class SystemSkill(BaseModel):
    """One skill she can use: one written for her, or one she learned in a unit."""

    id: str = Field(description="Such as `rain-report`; unique in the answer.")
    title: str = Field(description=(
        "What people call it: for an authored skill a few plain English words, for a learned one "
        "its id with its hyphens as spaces."))
    kind: Literal["authored", "learned"]
    when: str | None = Field(description=(
        "When it is used: one plain English sentence, or for a learned skill Nora's own words, in "
        "the language she wrote them in. Null when there is none to show."))
    unit: str | None = Field(
        description="The unit she learned it in, the only one she uses it in. Null for an "
        "authored one.")
    learned_at: datetime | None = Field(
        description="When she wrote a learned skill as it now reads. Null for an authored one.")
    rests_on: int | None = Field(description=(
        "How many times she did it and corrections she was given that a learned skill rests on. "
        "Null for an authored one."))
    state: Literal["new", "holding", "weakened"] | None = Field(description=(
        "How a learned skill has done since, counted only from what this person may see: `new` "
        "until it was put to use, `weakened` when it failed more often than it worked. Null for "
        "an authored one."))


@open_to_mcp("unit")
class SkillsQuery(BaseModel):
    """`unit` adds what she learned there; without it only the authored skills are listed."""

    model_config = ConfigDict(extra="forbid")

    unit: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("unit")
    @classmethod
    def _trimmed(cls, value: str | None) -> str | None:
        if value is not None and (value != value.strip() or "\x00" in value):
            raise ValueError("unit must be a trimmed non-blank identifier")
        return value


def _spoken(name: str) -> str:
    """A name as words, where nobody wrote a title: `rain-report` is «Rain report»."""
    return name.replace("-", " ").replace("_", " ").capitalize()


def _unavailable(source: str, observed_at: datetime, exc: Exception) -> Read[Any]:
    log.error("%s unavailable: %s", source, type(exc).__name__)  # the text may quote a row
    return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                source=source, scope=_INSTALLATION, failed_sources=(source,), complete=False)


def system_tools_route(
    *, herself: Herself, clock: Callable[[], datetime] = now_utc,
) -> CollectionRoute[SystemTool]:
    """Declare `system` `tools`: the same answer for everyone signed in."""

    async def _list(_request: ReadRequest) -> Read[Page[SystemTool]]:
        observed_at = clock()
        try:
            items = (await herself.told()).tools
        except Exception as exc:  # noqa: BLE001 — unscreened words are never sent
            return _unavailable(_TOOLS, observed_at, exc)
        return Read(outcome=ReadOutcome.OK, payload=Page(items=items, order="id"),
                    observed_at=observed_at, source=_TOOLS, scope=_INSTALLATION)

    return CollectionRoute(
        contract=ContractName.SYSTEM, collection="tools", stable_name="tools",
        summary="List the tools this installation has switched on.",
        item_type=SystemTool, callers=PEOPLE_AND_MCP, list_handler=_list,
        description="Every tool this installation's settings switch on, whole and in one page. "
        "Whether a tool has the key it needs is never said, so a listed one may still not work "
        "here. `social_read` is listed only where social reading is on, since elsewhere there is "
        "nothing for it to read. Not listed: her own plumbing, `gif_search`, which has no setting, "
        "and the tools of an outside tool server.",
    )


def system_skills_route(
    *, herself: Herself, learned: ByCaller[LearnedShown], clock: Callable[[], datetime] = now_utc,
) -> CollectionRoute[SystemSkill]:
    """Declare `system` `skills`: the authored ones, and with a unit those learned there that this
    caller may be told of. One that needs a tool that is off is not listed, and an authored one
    wins over a learned one of the same id."""

    async def _list(request: ReadRequest) -> Read[Page[SystemSkill]]:
        observed_at = clock()
        unit = request.params.unit if isinstance(request.params, SkillsQuery) else None
        try:
            told = await herself.told()
            if unit is None:
                return Read(outcome=ReadOutcome.OK, observed_at=observed_at, source=_SKILLS,
                            payload=Page(items=told.authored, order="kind,id"),
                            scope=_INSTALLATION)
            if request.caller.person_id is None:
                raise TypeError("learned skills are read by a person")
            found = await learned(request.caller)(request.caller.person_id, unit)
            if found.payload is None:
                return replace(found, payload=None)
            here = await asyncio.to_thread(
                herself.learned, tuple(found.payload.items), unit, told.screen)
        except Exception as exc:  # noqa: BLE001 — fail closed
            return _unavailable(_SKILLS, observed_at, exc)
        page = Page(items=(*told.authored, *here), order="kind,id",
                    complete=found.payload.complete)
        return Read(outcome=ReadOutcome.OK, payload=page, observed_at=observed_at,
                    source=_SKILLS, scope=_SELF)

    return CollectionRoute(
        contract=ContractName.SYSTEM, collection="skills", stable_name="skills",
        summary="List the skills written for Nora and those she learned in a unit.",
        item_type=SystemSkill, callers=PEOPLE_AND_MCP, list_handler=_list,
        query_type=SkillsQuery,
        description="The skills written for her, and with `unit` those she learned there and this "
        "person may see, whole and in one page. A unit that is not theirs is nothing found.",
    )


def herself_routes(
    herself: Herself, learned: ByCaller[LearnedShown],
) -> tuple[CollectionRoute[Any], ...]:
    """What the door serves of Nora herself, beside her health."""
    return (system_tools_route(herself=herself),
            system_skills_route(herself=herself, learned=learned))
