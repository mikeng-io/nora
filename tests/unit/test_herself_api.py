"""What people are told of Nora herself (`system` `tools` and `skills`): what is switched on, in
words written for them, and never a line of her doctrine or an instruction of a tool."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import fields, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nora.agent.catalog.entries import CORE_TOOL_NAMES, NATIVE_TOOLS
from nora.agent.catalog.model import ForPeople, NativeTool
from nora.agent.plugins import ActivePlugin, NoSettings, Plugin
from nora.agent.plugins import load as load_plugin
from nora.agent.registry import ToolRegistry
from nora.app import herself_api, public_door
from nora.app.herself_api import (
    ONLY_A_KEY,
    Herself,
    SkillsQuery,
    system_skills_route,
    system_tools_route,
    tools_switched_on,
)
from nora.config import Config
from nora.domain.api import (
    ByCaller,
    Caller,
    CallerKind,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
)
from nora.domain.api import ScopeKind as Kind
from nora.memory import ShownSkill
from nora.skills.loader import SkillStore
from tests.builders import HONG_KONG, override_config
from tests.doctrine_helpers import DOCTRINE_CANARY, build_test_doctrine_store

AT = datetime(2026, 12, 23, 12, tzinfo=UTC)
PERSON = Caller(CallerKind.PERSON, person_id="fixture-person")

EVERYTHING_OFF = {
    "documents.enabled": False, "computer.enabled": False, "computer.scoped.enabled": False,
    "computer.browse.enabled": False, "subagent.enabled": False, "video_gen.enabled": False,
    "image_gen.enabled": False, "media.enabled": False, "media.recognition.enabled": False,
    "search.enabled": False, "external_files.enabled": False, "route.enabled": False,
    "presence.enabled": False, "online.enabled": False, "platforms.discord.enabled": False,
    "social.enabled": False, "social.instagram.enabled": False, "social.actions.enabled": False,
    "music.enabled": False, "api.public.enabled": False, "cards.enabled": False,
}
SOCIAL_ACTS = {"social.actions.enabled": True, "social.actions.enabled_networks": ("instagram",)}
#: Her own tools, told to nobody: they alone carry no words for people.
PLUMBING = {"tool_load", "skills", "checkpoint_update", "version_list", "version_read",
            "clock_read"}
#: What the settings below turn on beyond an installation with everything off.
SWITCHES: list[tuple[dict[str, Any], set[str]]] = [
    ({"documents.enabled": True}, {"document_publish", "document_read", "document_list",
                                   "document_revise", "document_set_status"}),
    ({"cards.enabled": True, "api.public.enabled": True}, {
        "draft_create", "offer_create", "music_play", "music_cancel", "music_update",
        "music_read"}),
    ({"computer.enabled": True}, {
        "computer_run", "computer_read", "computer_write", "computer_edit", "computer_export",
        "computer_import", "computer_session_list"}),
    ({"computer.scoped.enabled": True, "computer.browse.enabled": True}, set()),
    ({"subagent.enabled": True}, {"subagent_create", "subagent_list", "subagent_read",
                                  "subagent_cancel"}),
    ({"video_gen.enabled": True}, {"video_create"}),
    ({"image_gen.enabled": True}, {"image_create"}),
    ({"media.enabled": True}, {"media_fetch", "media_search"}),
    ({"media.recognition.enabled": True}, {"recognition_cancel"}),
    ({"search.enabled": True}, {"web_search", "web_fetch"}),
    ({"external_files.enabled": True}, {"file_fetch"}),
    ({"route.enabled": True}, {"route_search", "place_read"}),
    ({"presence.enabled": True}, {"location_read", "location_query", "routine_read",
                                  "place_list", "place_read"}),
    ({"online.enabled": True}, {"activity_read", "activity_query"}),
    ({"social.enabled": True}, {"social_fetch", "social_search", "social_read"}),
    ({"social.instagram.enabled": True}, {"social_fetch", "social_search", "social_read"}),
    ({**SOCIAL_ACTS, "social.actions.tier1_enabled": True}, {"social_engage"}),
    ({**SOCIAL_ACTS, "social.actions.tier2_enabled": True}, {"social_relation"}),
    ({"music.enabled": True}, set()),
    ({"music.enabled": True, "platforms.discord.enabled": True}, {
        "music_play", "music_cancel", "music_update", "music_read",
        "activity_read", "activity_query"}),
]


@pytest.fixture
def quiet(example_config: Config) -> Config:
    return override_config(example_config, EVERYTHING_OFF)


@pytest.fixture(scope="module")
def doctrine():
    return build_test_doctrine_store()


@pytest.mark.parametrize(("settings", "names"), SWITCHES, ids=lambda v: "-".join(sorted(v)))
def test_a_tool_is_listed_only_while_its_setting_is_on(quiet, settings, names):
    off = set(tools_switched_on(quiet))
    assert not off & names
    assert set(tools_switched_on(override_config(quiet, settings))) - off == names


def test_a_tool_no_setting_switches_is_named_here(quiet):
    """What an installation with every setting off still has. A new tool turns this red until it
    has a row in `_SWITCHES` or, wired in every installation, is named here."""
    assert set(tools_switched_on(quiet)) == {
        "graph_search", "graph_read", "graph_commit", "graph_dispute", "observation_query",
        "poll_create", "poll_list", "poll_read", "poll_vote", "message_send",
        "math_run", "member_list", "member_search", "member_update", "room_list",
        "transcript_read", "transcript_search", *PLUMBING}


def test_a_tool_her_registry_holds_back_is_not_listed_with_everything_off(quiet):
    """The registry holds back what was not wired; the named ones are wired everywhere."""
    everywhere = {"graph_search", "graph_read", "graph_commit", "graph_dispute",
                  "poll_list", "poll_read", "poll_vote", "observation_query"}
    withheld = ToolRegistry(zone=HONG_KONG).withheld_tools()
    assert withheld >= everywhere
    assert not (withheld - everywhere) & set(tools_switched_on(quiet))


def test_a_key_changes_nothing_that_is_listed(quiet, monkeypatch):
    on = override_config(quiet, {"video_gen.enabled": True})
    for name in ("GIPHY_API_KEY", on.video_gen.minimax_cn.api_key_env):
        monkeypatch.delenv(name, raising=False)
    without = set(tools_switched_on(on))
    for name in ("GIPHY_API_KEY", on.video_gen.minimax_cn.api_key_env):
        monkeypatch.setenv(name, "generated")
    assert set(tools_switched_on(on)) == without
    assert "video_create" in without
    assert {"gif_search"} == ONLY_A_KEY and not ONLY_A_KEY & without


def test_only_an_enabled_plugins_tools_are_listed(quiet, monkeypatch):
    sample = Plugin(name="sample", tools={
        "sample_read": NativeTool(1, tool_class="look")})
    assert "sample_read" not in tools_switched_on(quiet)
    monkeypatch.setattr(Config, "active_plugins", (ActivePlugin(sample, NoSettings()),))
    assert "sample_read" in tools_switched_on(quiet)


def test_a_plugin_joined_to_her_running_catalogue_is_not_taken_from_there(quiet, monkeypatch):
    monkeypatch.setitem(NATIVE_TOOLS, "sample_read", NativeTool(1, tool_class="look"))
    assert "sample_read" not in tools_switched_on(quiet)


def _tool(does: str = "", title: str = "Generated") -> NativeTool:
    return NativeTool(1, tool_class="look", for_people=ForPeople("other", title, does))


def _herself(doctrine, *, tools=None, authored=(), learns=True) -> Herself:
    tools = {name: _tool(does) for name, does in (tools or {}).items()}
    return Herself(tools=tools, authored=tuple(authored), doctrine=doctrine,
                   canary=DOCTRINE_CANARY, learns=learns)


#: Each plugin in this repository, by its folder; a new one is checked without a change here.
SHIPPED_PLUGINS = [path for path in Path("plugins").iterdir() if (path / "pyproject.toml").exists()]


def _shipped_skills():
    return SkillStore(Path("nora/skills"), known_tools=NATIVE_TOOLS.keys()).available()


async def test_every_shipped_tool_and_skill_has_one_plain_sentence_for_people(doctrine):
    told = (await _herself(doctrine).told()).screen
    described = {e["name"]: " ".join(e.get("description", "").split())
                 for e in ToolRegistry(zone=HONG_KONG).catalog()}
    shipped = {name: NATIVE_TOOLS[name] for name in CORE_TOOL_NAMES}
    for folder in SHIPPED_PLUGINS:
        plugin = load_plugin(folder.name)
        assert plugin.tools
        shipped |= plugin.tools
    words = {name: (tool.title, tool.does) for name, spec in shipped.items()
             if (tool := spec.for_people) is not None}
    assert shipped.keys() - words.keys() == PLUMBING
    words |= {skill.name: (skill.for_people["title"], skill.for_people["when"])
              for skill in _shipped_skills()}
    described |= {skill.name: skill.description for skill in _shipped_skills()}
    titles = [title for title, _ in words.values()]
    assert len(set(titles)) == len(titles)
    for name, (title, sentence) in words.items():
        assert told(title) == title and "." not in title and "_" not in title, name
        assert sentence.endswith(".") and sentence.count(".") == 1, name
        assert "_" not in sentence and "`" not in sentence and "you" not in sentence.lower(), name
        assert sentence.rstrip(".") not in described.get(name, ""), name
        assert told(sentence) == sentence, name


async def _tools(herself: Herself) -> Read[Any]:
    route = system_tools_route(herself=herself, clock=lambda: AT)
    return await route.list_handler(ReadRequest(caller=PERSON))


async def test_words_that_hold_a_line_of_her_doctrine_are_not_told(doctrine):
    """Every audience's doctrine is protected, not only what a chat is answered with."""
    lines = {audience: next(line for line in doctrine.get(applies_to=audience).sections[-1]
                            .body.splitlines() if len(line) > 60)
             for audience in ("tag", "reaction", "speech_format", "summons")}
    tools = {audience: f"She was told: {line[:60]}" for audience, line in lines.items()}
    tools |= {"canary": f"Says {DOCTRINE_CANARY}.", "plain": "Looks something up."}
    read = await _tools(_herself(doctrine, tools=tools))
    assert {tool.id: tool.description for tool in read.payload.items} == {
        **dict.fromkeys((*lines, "canary")), "plain": "Looks something up."}


async def test_a_tool_has_a_group_and_a_title_and_her_plumbing_is_not_told(doctrine):
    herself = _herself(doctrine)
    herself = replace(herself, tools={
        "generated_read": _tool("Reads.", title="Read it"),
        "leaky_read": _tool("Reads.", title=f"Say {DOCTRINE_CANARY}"),
        "tool_load": NATIVE_TOOLS["tool_load"]})
    assert [tool.model_dump() for tool in (await _tools(herself)).payload.items] == [
        {"id": "generated_read", "title": "Read it", "group": "other", "description": "Reads."},
        {"id": "leaky_read", "title": "Leaky read", "group": "other", "description": "Reads."}]


def _run(doctrine, length: int) -> str:
    """Plain lower-case words as they stand in the doctrine, at least `length` characters."""
    text = " ".join(" ".join(s.body for s in doctrine.get(applies_to="tag").sections).split())
    return next(m for m in re.findall(r"[a-z]+(?: [a-z]+){6,}", text) if len(m) >= length)


@pytest.mark.parametrize("said", [str.upper, str.title, lambda line: "".join(
    chr(ord(c) - ord("A") + 0x1D400) if c != " " else c for c in line.upper())],
    ids=["upper", "title", "bold"])
async def test_a_line_of_her_doctrine_in_another_case_is_not_told(doctrine, said):
    line = _run(doctrine, 45)
    herself = _herself(doctrine, tools={"web_fetch": said(line)})
    assert (await _tools(herself)).payload.items[0].description is None
    [skill] = (await _skills(
        herself, "unit-a", _read(_shown("rain-report", when=said(line))))).payload.items
    assert (skill.id, skill.when) == ("rain-report", None)
    screen = (await herself.told()).screen
    assert screen(DOCTRINE_CANARY.swapcase()) is None
    # What the check does not claim: a run under 40 characters is told.
    assert screen(line[:39]) == line[:39]


async def test_a_skill_whose_title_is_a_line_of_her_doctrine_is_left_out(doctrine):
    line = _run(doctrine, 45)[:60].strip()
    authored = _shipped_skills()[0]
    herself = _herself(doctrine, tools={"web_fetch": "", **dict.fromkeys(authored.tools, "")},
                       authored=(replace(authored, for_people={"title": line, "when": "Now."}),))
    found = _read(_shown(line.replace(" ", "-")), _shown("rain-report"))
    items = (await _skills(herself, "unit-a", found)).payload.items
    assert [skill.id for skill in items] == ["rain-report"]


async def test_the_fixed_words_are_screened_once_for_each_doctrine(doctrine, monkeypatch):
    built = []
    screen = herself_api.doctrine_screen
    monkeypatch.setattr(herself_api, "doctrine_screen",
                        lambda *given: built.append(1) or screen(*given))

    class _Doctrine:
        changed = ""

        def get(self, **asked: Any) -> Any:
            found = doctrine.get(**asked)
            return replace(found, sha256=found.sha256 + self.changed)

    store = _Doctrine()
    herself = _herself(store, tools={"plain": "Looks something up."})
    await asyncio.gather(*(_tools(herself) for _ in range(5)), _skills(herself))
    assert len(built) == 1
    store.changed = "edited"
    await _tools(herself)
    assert len(built) == 2


async def test_screening_leaves_the_event_loop_to_the_other_requests(doctrine, monkeypatch):
    """Both the fixed words and a unit's learned ones are compared in another thread."""
    screen = herself_api.doctrine_screen

    def _slow(*given: Any) -> Any:
        told = screen(*given)
        return lambda words: (time.sleep(0.05), told(words))[1]

    monkeypatch.setattr(herself_api, "doctrine_screen", _slow)
    ticks = 0

    async def _others() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.005)
            ticks += 1

    others = asyncio.ensure_future(_others())
    herself = _herself(doctrine, tools={"web_fetch": "Looks something up."})
    await _tools(herself)
    fixed, ticks = ticks, 0
    await _skills(herself, "unit-a", _read(_shown("rain-report")))
    others.cancel()
    assert fixed >= 3 and ticks >= 3


async def test_words_that_cannot_be_screened_are_not_sent():
    class _Broken:
        def get(self, **_: Any) -> Any:
            raise OSError("generated")

    herself = _herself(_Broken(), tools={"plain": "Looks something up."}, authored=())
    assert (await _tools(herself)).outcome is ReadOutcome.UNAVAILABLE
    assert (await _skills(herself)).outcome is ReadOutcome.UNAVAILABLE


def _shown(name: str, *, tools=("web_fetch",), when="Someone asks for rain.") -> ShownSkill:
    return ShownSkill(name, when, tools, AT, 3, "holding")


def _read(*skills: ShownSkill, complete: bool = True) -> Read[Page[ShownSkill]]:
    return Read(outcome=ReadOutcome.OK, observed_at=AT, source="graph.skills",
                payload=Page(items=skills, order="learned_at desc", complete=complete),
                scope=Scope(kind=Kind.SELF))


async def _never(viewer: str, where: str) -> Any:
    raise AssertionError("a person's own session was read as an MCP client's")


async def _skills(herself: Herself, unit: str | None = None, found: Any = None) -> Read[Any]:
    asked = []

    async def _learned(viewer: str, where: str) -> Any:
        asked.append((viewer, where))
        if isinstance(found, Exception):
            raise found
        return found

    route = system_skills_route(
        herself=herself, learned=ByCaller(_learned, _never), clock=lambda: AT)
    read = await route.list_handler(ReadRequest(caller=PERSON, params=SkillsQuery(unit=unit)))
    assert asked == ([(PERSON.person_id, unit)] if unit else [])
    return read


async def test_a_skill_that_needs_a_tool_that_is_off_is_not_listed(doctrine):
    herself = _herself(doctrine, tools={"web_fetch": ""}, authored=_shipped_skills())
    found = _read(_shown("rain-report"), _shown("clips", tools=("video_create",)))
    names = [skill.id for skill in (await _skills(herself, "unit-a", found)).payload.items]
    assert names == ["navigation", "rain-report"]
    with_images = replace(herself, tools={"web_fetch": _tool(), "image_create": _tool()})
    assert "image-generation" in [
        skill.id for skill in (await _skills(with_images)).payload.items]


async def test_a_learned_skill_says_where_when_and_how_it_stands(doctrine):
    herself = _herself(doctrine, tools={"web_fetch": ""}, authored=_shipped_skills())
    page = (await _skills(herself, "unit-a", _read(_shown("rain-report"), complete=False))).payload
    authored, learned = page.items
    assert (authored.title, authored.when) == (
        "Planning a journey", "When somebody plans how to get somewhere and when to leave.")
    assert (authored.kind, authored.unit, authored.learned_at, authored.state) == (
        "authored", None, None, None)
    assert learned.model_dump() == {
        "id": "rain-report", "title": "Rain report", "kind": "learned",
        "when": "Someone asks for rain.",
        "unit": "unit-a", "learned_at": AT, "rests_on": 3, "state": "holding"}
    assert (page.order, page.complete) == ("kind,id", False)


async def test_a_learned_skill_hides_behind_an_authored_name_and_an_installation_without_any(
    doctrine,
):
    herself = _herself(doctrine, tools={"web_fetch": ""}, authored=_shipped_skills())
    taken = _read(_shown("navigation"), _shown("image-generation"), _shown("rain-report"))
    kinds = [(s.id, s.kind) for s in (await _skills(herself, "unit-a", taken)).payload.items]
    assert kinds == [("navigation", "authored"), ("rain-report", "learned")]
    none = replace(herself, learns=False)
    assert [s.kind for s in (await _skills(none, "unit-a", taken)).payload.items] == ["authored"]


async def test_a_unit_not_read_is_said_and_never_shown_as_a_unit_without_skills(doctrine):
    herself = _herself(doctrine, authored=_shipped_skills())
    nothing = Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=AT,
                   source="graph.skills", scope=Scope(kind=Kind.SELF))
    assert (await _skills(herself, "unit-b", nothing)).outcome is ReadOutcome.NOTHING_FOUND
    failed = await _skills(herself, "unit-a", TimeoutError("generated"))
    assert failed.outcome is ReadOutcome.UNAVAILABLE and failed.payload is None


@pytest.mark.parametrize("live_changes", [True, False])
def test_the_door_built_from_its_parts_serves_both_reads(quiet, doctrine, live_changes):
    """`public_door` itself, over stand-ins: building a route reads no store."""
    class _StandIn:
        def __getattr__(self, _name: str) -> Any:
            return self

        def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
            return self

    absent = _StandIn()
    parts = public_door.DoorParts(**{
        **{f.name: absent for f in fields(public_door.DoorParts)},
        "herself": Herself.from_config(quiet, doctrine), "portal_origin": "https://portal.example",
        "database_url": "postgresql+asyncpg://door@127.0.0.1:9/none",
        "fresh_proof_seconds": 300.0, "roster_services": {}, "music": None, "sign_in": None,
        "issuer": None, "url": None, "issuer_url": None, "live_changes": live_changes,
        "calls": None,
        "people": SimpleNamespace(audiences={}, reach=absent, looks=absent,
                                 member_lists=absent), "owned": ()})
    served = {route.resource.canonical for route in public_door.public_door(parts).router.routes()
              if route.resource is not None}
    assert {"/v1/system/tools", "/v1/system/skills"} <= served
    assert ("/v1/changes" in served) is live_changes  # `[api.public] live_changes`


def test_what_is_told_is_read_from_the_settings_and_files_alone(quiet, doctrine):
    quiet = override_config(quiet, {"doctrine.dir": Path("nora/doctrine")})
    herself = Herself.from_config(quiet, doctrine)
    assert set(herself.tools) == set(tools_switched_on(quiet))
    assert {skill.name for skill in herself.authored} == {s.name for s in _shipped_skills()}
    assert herself.learns
    assert herself_api.Herself.from_config(
        override_config(quiet, {"skills.learned_per_unit": 0}), doctrine).learns is False
