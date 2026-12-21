"""Shipped skills must load, fit their budgets and keep private material in its scope."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from nora.skills.loader import SkillStore

SKILLS_DIR = Path(__file__).resolve().parents[1] / "nora" / "skills"

# Per-skill scenario lists: the concrete trips/asks a skill must NOT name,
# because naming one is the failure mode.
_SCENARIOS: dict[str, tuple[str, ...]] = {
    "navigation": ("dinner", "airport", "shopping", "晚飯", "機場", "食飯", "買嘢"),
    # The skill is about making ANY image and judging whether she is in it; a
    # named occasion or subject is the closed set that fails its neighbour.
    "image-generation": ("birthday", "a logo", "meme", "watercolour", "watercolor",
                         "cat", "生日", "卡"),
    # The computer skill (S3a) is about ANY task on the computer; a named job
    # is the closed set that fails its neighbour.
    "computer-use": ("regression", "scrape", "trip", "osaka", "stock", "invoice",
                     "旅行", "報告"),
    # The document skill is about ANY document; a named one (a holiday plan, a
    # report for a named person) is the closed set that fails its neighbour.
    # `itinerary` is the TOOL's example and stays there.
    "document-creation": ("trip", "itinerary", "holiday", "flight", "hotel", "tokyo",
                          "budget", "birthday", "旅行", "行程", "報告"),
    # The video skill is about making ANY clip and judging whether she is in it; a named
    # occasion or subject is the closed set that fails its neighbour.
    "video-generation": ("birthday", "dance", "meme", "wedding", "cat", "tiktok",
                         "生日", "跳舞"),
}


@pytest.fixture(scope="module")
def store() -> SkillStore:
    return SkillStore(SKILLS_DIR)


@pytest.fixture
def skills(store: SkillStore) -> tuple:
    return store.available()


def test_every_shipped_skill_loads_and_is_well_formed(skills):
    assert skills, "at least one skill must ship in nora/skills/"
    for skill in skills:
        assert skill.name.strip()
        assert skill.description.strip()
        assert skill.instructions.strip()


def test_every_description_says_both_when_to_load_and_when_not_to(skills):
    """A skill costs a turn to activate, so it must earn it — a
    bare live check does NOT need it, a plan does. The description carries both:
    a when-to-load trigger and a negative half naming what it is NOT for."""
    for skill in skills:
        desc = skill.description
        assert len(desc) > 40, f"{skill.name}: description too thin to steer"
        # The negative half — the load-trigger names something it is NOT for.
        assert "Not for" in desc or "not for" in desc, (
            f"{skill.name}: description must say when NOT to load")


def test_every_skill_names_no_scenario(skills):
    """A skill handles the dinner run, the airport run and the shopping trip by
    being about wayfinding, not about any one of them. Naming a scenario is the
    failure mode."""
    for skill in skills:
        haystack = (skill.description + "\n" + skill.instructions).lower()
        for scenario in _SCENARIOS.get(skill.name, ()):
            assert scenario not in haystack, (
                f"{skill.name} names a scenario: {scenario!r}")


#: ADR 0016 §4: a skill body's ceiling in cl100k tokens, not lines (lines are
#: not tokens). The default is 1,500; a skill above it is listed here with its
#: reason, where the number is. The published hard limit is 5,000 (agentskills.io).
#:
#: **Measured on the body with whitespace COLLAPSED before encoding**: a raw
#: cl100k count is not reflow-invariant — `skill.instructions` is markdown whose
#: line width is cosmetic, and tiktoken tokenizes a run of spaces and a line
#: break differently. The fixture `test_the_body_ceiling_is_reflow_invariant`
#: builds shows it: the same 63 words, wrapped at width 20 versus width 100,
#: raw-encode to 88 and 69 tokens, so a raw token ceiling can be gamed by
#: rewrapping. `_body_tokens` below collapses every run of whitespace to one
#: space first (`" ".join(text.split())`), which gives the SAME count for every
#: rewrap of the same words while staying in cl100k tokens.
_TOKEN_CEILING = 1_500
# image-generation: her 2D appearance (identity, not compressible) plus the GIF rule.
_TOKEN_CEILINGS: dict[str, int] = {"image-generation": 1_525}
_HARD_LIMIT = 5_000
_DESCRIPTION_CEILING = 80


def _tokens(text: str) -> int:
    import tiktoken

    return len(tiktoken.get_encoding("cl100k_base").encode(text))


def _body_tokens(text: str) -> int:
    """Collapse every run of whitespace to a single space, THEN cl100k-encode.

    The reflow-invariant measure ADR 0016 §4 uses. `test_every_skill_stays_small`
    reaches it through `_skill_fits`, not directly: a reflow test that only
    proves THIS function has the property does not prove the SIZE TEST does,
    because nothing stops the size test from being edited to call `_tokens`
    directly and skip this collapse, and a helper-only reflow test cannot see
    that edit — it never reads `_TOKEN_CEILINGS` or decides a pass/fail verdict,
    only compares two numbers this function produces either way."""
    return _tokens(" ".join(text.split()))


def _skill_fits(
    skill_name: str, text: str, *, ceilings: dict[str, int] | None = None,
) -> tuple[int, int, bool]:
    """`(measured, ceiling, ok)` — the ONE decision `test_every_skill_stays_small`
    makes for every skill, and the ONE function
    `test_a_reflowed_skill_is_measured_identically_by_the_real_ceiling_check`
    below calls too. That sharing is the whole point: a mutation to EITHER
    `_body_tokens`'s own collapse or to this function's own choice of what to
    measure moves `measured`, and the reflow test's ceiling is chosen to make
    that movement flip `ok` — so both mutation shapes are caught by the same
    assertion, not by two tests that happen to agree on the numbers they were
    each independently given.

    `ceilings` defaults to the real `_TOKEN_CEILINGS`; the reflow test passes
    a synthetic one instead, which is why this takes a mapping rather than
    reading the module-level dict directly."""
    lookup = _TOKEN_CEILINGS if ceilings is None else ceilings
    ceiling = lookup.get(skill_name, _TOKEN_CEILING)
    measured = _body_tokens(text)
    return measured, ceiling, measured <= ceiling


def test_every_skill_stays_small(skills):
    """Most of what looks like skill content belongs a layer up or down; what is
    left is judgement, and it is sized in tokens (ADR 0016 §4), measured on the
    whitespace-collapsed body so a rewrap cannot move it (see `_skill_fits`)."""
    for skill in skills:
        ceiling = _TOKEN_CEILINGS.get(skill.name, _TOKEN_CEILING)
        assert ceiling <= _HARD_LIMIT, skill.name
        n, _, ok = _skill_fits(skill.name, skill.instructions)
        assert ok, f"{skill.name} skill body is {n} tokens (ceiling {ceiling})"


#: The 63-word fixture every reflow test below shares: raw cl100k-encoded at
#: width 20 it is 88 tokens, at width 100 it is 69; collapsed (`_body_tokens`)
#: it is 64 either way.
_REFLOW_PROSE = (
    "Judgement that other domains also need is doctrine not a skill "
    "a skill cannot rely on another skill being loaded in the same "
    "turn this is longer sample prose meant to simulate a real skill "
    "body paragraph that wraps across several lines of markdown text "
    "testing whether wrapping the same words differently changes what "
    "is measured under two different units of account here"
)


def test_the_body_ceiling_is_reflow_invariant():
    """The property `_body_tokens` needs in order to mean anything: a skill
    body is markdown, and rewrapping it onto a different line width with no
    word added, changed or removed is a purely cosmetic edit. It must not
    change what the ceiling measures.

    It also rules out the raw-token alternative: the same 63 words, wrapped at
    width 20 versus width 100, raw cl100k-encode to 88 and 69 tokens — an over
    27% swing from rewrapping alone. `_body_tokens` gives 64 for both. This is
    the helper in isolation; `test_a_reflowed_skill_is_measured_identically_by_
    the_real_ceiling_check` below proves the same property of the actual
    pass/fail decision, which this test cannot (see `_skill_fits`'s docstring)."""
    import textwrap

    words = _REFLOW_PROSE.split()
    assert len(words) == 63
    narrow = textwrap.fill(_REFLOW_PROSE, width=20)
    wide = textwrap.fill(_REFLOW_PROSE, width=100)
    assert narrow != wide, "the two reflows must actually differ byte-for-byte"

    # The raw count DOES move — the residual gap a collapsed count closes.
    assert _tokens(narrow) == 88
    assert _tokens(wide) == 69
    assert _tokens(narrow) != _tokens(wide)

    # The collapsed count does not.
    assert _body_tokens(narrow) == _body_tokens(wide) == 64


def test_a_reflowed_skill_is_measured_identically_by_the_real_ceiling_check(tmp_path):
    """The real ceiling check measures a reflowed skill identically.

    Calling `_body_tokens` directly against the REAL 1,500 default would be
    vacuous (64 tokens either way, nowhere near 1,500), and a test that never
    goes through the function `test_every_skill_stays_small` calls would not
    notice that test being edited to measure raw tokens. So this calls
    `_skill_fits` — the exact function `test_every_skill_stays_small` calls —
    and passes a SYNTHETIC ceiling
    that sits strictly between the fixture's two RAW token counts (69 and
    88). If `_skill_fits` ever fell back to an uncollapsed measurement — by
    `_body_tokens` losing its collapse, or by `_skill_fits` itself calling
    `_tokens` directly and skipping `_body_tokens` — the verdict would FLIP
    between the two reflows: the narrow one (88) would fail a straddling
    ceiling the wide one (69) passes. `n_narrow == n_wide` alone could not
    have caught that class of mutation, since two unequal numbers can still
    land on the same side of a ceiling far above both — which is exactly
    what makes the 1,500 comparison vacuous. Loads two real `SKILL.md` files
    through the real `SkillStore` (`parse_skill`, not a shortcut) rather than
    calling `_skill_fits` on bare strings, so the invariance is proved on the
    actual load-to-ceiling path."""
    import textwrap

    skills_dir = tmp_path / "skills"
    narrow_dir, wide_dir = skills_dir / "narrow-fixture", skills_dir / "wide-fixture"
    narrow_dir.mkdir(parents=True)
    wide_dir.mkdir(parents=True)
    (narrow_dir / "SKILL.md").write_text(
        "---\nname: narrow-fixture\ndescription: A reflow fixture for the ceiling test.\n---\n\n"
        + textwrap.fill(_REFLOW_PROSE, width=20)
    )
    (wide_dir / "SKILL.md").write_text(
        "---\nname: wide-fixture\ndescription: A reflow fixture for the ceiling test.\n---\n\n"
        + textwrap.fill(_REFLOW_PROSE, width=100)
    )
    loaded = {s.name: s for s in SkillStore(skills_dir).available()}
    assert set(loaded) == {"narrow-fixture", "wide-fixture"}
    assert loaded["narrow-fixture"].instructions != loaded["wide-fixture"].instructions

    # 69 < 75 < 88: strictly between the two RAW counts, so an uncollapsed
    # measurement would pass "wide" and fail "narrow" — the flip this proves
    # does not happen. Both are well clear of it collapsed (64 each).
    straddle = {"narrow-fixture": 75, "wide-fixture": 75}
    n_narrow, ceiling_narrow, ok_narrow = _skill_fits(
        "narrow-fixture", loaded["narrow-fixture"].instructions, ceilings=straddle,
    )
    n_wide, ceiling_wide, ok_wide = _skill_fits(
        "wide-fixture", loaded["wide-fixture"].instructions, ceilings=straddle,
    )
    assert ceiling_narrow == ceiling_wide == 75
    assert n_narrow == n_wide == 64, (
        f"the real ceiling check measures the two reflows differently: "
        f"{n_narrow} vs {n_wide} (expected 64 both, straddling ceiling 75)"
    )
    assert ok_narrow and ok_wide, (
        f"a straddling ceiling should pass both reflows once collapsed; got "
        f"ok_narrow={ok_narrow}, ok_wide={ok_wide}"
    )


def test_a_skill_ceiling_is_argued_not_bumped():
    """A raised ceiling is a claim that no lower layer owns the content; it is
    argued in `_TOKEN_CEILINGS`, and it never passes the published limit."""
    assert all(v <= _HARD_LIMIT for v in _TOKEN_CEILINGS.values())
    assert _TOKEN_CEILING < _HARD_LIMIT


def test_every_description_fits(skills):
    """The description is the only part of a skill in every prompt (ADR 0016
    §3): what it covers, when to load it, what it is not for, in 80 tokens of
    the raw `description` string."""
    for skill in skills:
        n = _tokens(skill.description)
        assert n <= _DESCRIPTION_CEILING, f"{skill.name} description is {n} tokens"


def test_no_dash_in_any_skill(skills):
    """ADR 0016 §5 carries 0015's writing rule to skills: no em or en dash."""
    for skill in skills:
        for text in (skill.description, skill.instructions):
            assert "\u2014" not in text and "\u2013" not in text, skill.name


ROOT = Path(__file__).resolve().parents[1]
PORTAL_ROUTES_DIR = ROOT / "app" / "src" / "app" / "[locale]" / "(portal)"
_IMAGE_SKILL = "image-generation"


def _image_skill(store: SkillStore):
    skill = store.resolve(_IMAGE_SKILL)
    assert skill is not None, "the image-generation skill must ship and be discoverable"
    return skill


def _flat(text: str) -> str:
    """Whitespace-insensitive, so a reflow of the markdown is not a claim change."""
    return " ".join(text.split())


def test_her_appearance_lives_only_in_the_image_skill(store):
    from nora.doctrine.loader import DoctrineStore
    from nora.obs.metrics import Metrics

    doctrine = DoctrineStore(ROOT / "nora" / "doctrine", canary="C", metrics=Metrics())
    skill_look = _flat(_image_skill(store).instructions).lower()
    skill_look = skill_look.split("## what you look like", 1)[1]
    for anchor in ("bun", "clasp", "waistcoat"):
        assert anchor in skill_look, f"the image skill's appearance section lost {anchor!r}"
        for audience in ("tag", "heartbeat", "proactive"):
            text = doctrine.get(applies_to=audience).doctrine_text.lower()
            assert not re.search(rf"\b{anchor}\b", text), f"{audience} doctrine names {anchor!r}"


def test_the_image_skill_has_one_section_per_configured_model(example_config):
    """Each configured image-generation provider ships its own adaptive guide."""
    from nora.skills.loader import skill_variants_for

    ig = example_config.image_gen
    for p, ms in (("xai", (ig.xai.model, ig.xai.quality_model)), ("vertex", (ig.vertex.model,))):
        s = _image_skill(SkillStore(SKILLS_DIR, variants=skill_variants_for(image_gen_provider=p)))
        assert all(f"### {m}" in s.instructions or m in s.instructions for m in ms)


def test_the_image_skill_is_not_in_the_assembled_doctrine():
    from nora.doctrine.loader import DoctrineStore
    from nora.obs.metrics import Metrics

    store = DoctrineStore(ROOT / "nora" / "doctrine", canary="C", metrics=Metrics())
    for audience in ("tag", "heartbeat", "proactive"):
        text = store.get(applies_to=audience).doctrine_text
        assert "Eight anchors" not in text
        assert "[image 535e4da5" not in text
        assert "mascot" not in text.lower()
    assert not (ROOT / "nora" / "doctrine" / "appearance.md").exists()


@pytest.fixture(scope="module")
def self_account() -> str:
    from nora.doctrine.loader import DoctrineStore
    from nora.obs.metrics import Metrics

    doctrine = DoctrineStore(
        ROOT / "nora" / "doctrine", canary="C", metrics=Metrics(),
    ).get(applies_to="tag")
    bodies = {s.name: s.body for s in doctrine.sections}
    missing = {"identity", "voice", "room-constraints"} - set(bodies)
    if missing:
        raise AssertionError(f"{sorted(missing)} must ship and must apply to the tag path")
    return "\n".join(bodies[n] for n in ("identity", "voice", "room-constraints"))


def _portal_routes() -> tuple[str, ...]:
    return tuple(sorted(p.name for p in PORTAL_ROUTES_DIR.iterdir() if p.is_dir()))


SENTINEL_ORIGIN = "https://portal.invalid"


def _baked_inputs() -> tuple[tuple[str, str], ...]:
    from nora.doctrine.loader import DoctrineStore
    from nora.obs.metrics import Metrics

    doctrine = DoctrineStore(
        ROOT / "nora" / "doctrine", canary="C", metrics=Metrics(),
    ).get(applies_to="tag")
    inputs = [(f"doctrine:{s.name}", s.body) for s in doctrine.sections]
    inputs += [
        (f"skill:{s.name}", s.description + "\n" + s.instructions)
        for s in SkillStore(SKILLS_DIR).available()
    ]
    return tuple(inputs)


def _live_inputs() -> tuple[tuple[str, str], ...]:
    import asyncio
    import json
    from datetime import UTC, datetime
    from uuid import UUID

    from nora.agent.room import Room
    from nora.agent.tools import build_tool_specs
    from nora.app.fire import compute_occasion
    from nora.domain.compute import ComputeJob, ComputeJobState
    from nora.domain.ports import ImageResult, JobResult, JobStatus
    from nora.obs.metrics import Metrics
    from nora.persons import Persons

    class _ImageGenerator:
        @property
        def max_reference_images(self) -> int:
            return 3

        async def generate(self, *, prompt, reference_images=None, size=None,
                            quality=None, reference_resolver=None, gif_frames=None) -> ImageResult:
            return ImageResult(
                status="ok", artifact=f"{SENTINEL_ORIGIN}/img/xYz9", provider="test",
            )

        async def health(self) -> bool:
            return True

    persons = Persons(by_person={}, index={})
    room = Room(platform="signal", conversation_id="g1",
                roster_source=None, persons=persons, tagger=None)
    tools = {
        s.name: s
        for s in build_tool_specs(
            store=None, conversation_id="g1", conversation_type="group",
            persons=persons, deliverer=None, metrics=Metrics(),
            room=room,
            transit_source=None, route_source=None,
            question="點去", context_window=40,
            image_generator=_ImageGenerator(),
        )
    }
    image = asyncio.run(tools["image_create"].call(prompt="a cat"))

    job = ComputeJob(
        id=UUID(int=1), backend_job_id="j1", task="draw something", artifact_id=None,
        platform="signal", conversation_id="g1", conversation_type="group",
        requester_person_id="p1", created_at=datetime(2026, 9, 13, tzinfo=UTC),
        state=ComputeJobState.FIRING, completed_at=None, result_url=None,
        result_summary=None, error=None, task_sha256="0" * 64, context_sha256="0" * 64,
        kind="subagent",
    )
    finished = compute_occasion(job, JobResult(
        status=JobStatus.SUCCEEDED, summary="one chart",
        url=f"{SENTINEL_ORIGIN}/artifacts/aBc1234",
    ))

    return (
        ("occasion:compute", finished.body),
        ("tool-result:image_create", json.dumps(image, ensure_ascii=False)),
    )


def test_the_self_account_names_no_portal_route_as_a_page(self_account):
    routes = _portal_routes()
    assert len(routes) >= 2, "the portal's route directory must be readable here"
    body = self_account.lower()
    for route in routes:
        for noun in ("page", "tab", "section", "view", "endpoint"):
            assert f"{route} {noun}" not in body, f"names a route as a {noun}: {route}"


def test_the_self_account_carries_no_address(self_account):
    assert not re.search(r"https?://", self_account)
    assert "/app/v1/" not in self_account
    hosts = set(re.findall(
        r"\b[a-z0-9][a-z0-9-]*\.(?:com|net|org|io|dev|app|test|xyz|hk)\b",
        self_account.lower(),
    ))
    assert not hosts, "private deployment addresses do not belong in the identity body"
    from nora.doctrine.loader import parse_section

    identity = parse_section(ROOT / "nora/doctrine/core/identity.md")
    assert identity.metadata["source_repository"] == "https://github.com/mikeng-io/nora"


def test_no_input_of_hers_carries_a_baked_address_or_an_inventory():
    routes = _portal_routes()
    baked, live = _baked_inputs(), _live_inputs()
    assert baked and live, "both halves of the haystack must be readable here"

    for where, body in baked:
        assert "http://" not in body and "https://" not in body, where
        assert "/app/v1/" not in body, where

    for where, body in live:
        found = set(re.findall(r"https?://[^\s\"'<>)\]]+", body))
        assert found, f"{where} is meant to be a channel that CARRIES a link"
        strays = {u for u in found if not u.startswith(SENTINEL_ORIGIN)}
        assert not strays, f"{where} hands her an address nobody gave it: {strays}"

    for where, body in baked + live:
        low = body.lower()
        for route in routes:
            for noun in ("page", "tab", "section"):
                assert f"{route} {noun}" not in low, f"{where} names {route} {noun}"


def test_the_portal_serves_the_self_account_as_doctrine_only(self_account):
    import asyncio

    from nora.agent.registry import ToolRegistry
    from nora.doctrine.loader import DoctrineStore
    from nora.obs.metrics import Metrics
    from nora.web.doctrine import build_doctrine_payload
    from nora.web.skills import build_skills_payload
    from nora.web.tools import build_tools_payload

    store = DoctrineStore(ROOT / "nora" / "doctrine", canary="C", metrics=Metrics())
    served = build_doctrine_payload(doctrine_store=store)
    in_her_prompt = {s.body.strip() for s in store.get(applies_to="tag").sections}
    assert served and all(s["body"] for s in served)
    assert {s["body"] for s in served} == in_her_prompt

    assert {t["name"] for t in build_tools_payload()} == set(ToolRegistry().tool_names())

    # Her place among people lives in voice, beside who she is in identity.
    halves = [s.body.strip() for s in store.get(applies_to="tag").sections
              if s.name in ("identity", "voice")]
    assert len(halves) == 2
    assert all(_flat(h) in _flat(self_account) for h in halves)
    skills = {s["instructions"] for s in asyncio.run(build_skills_payload(skills_dir=SKILLS_DIR))}
    for half in halves:
        assert half in in_her_prompt
        assert not any(_flat(half) in _flat(skill) for skill in skills)


def test_portal_access_resolves_the_callers_own_roster_entry():
    gate = (ROOT / "app" / "src" / "server" / "session.ts").read_text()
    allowlist = (ROOT / "app" / "src" / "server" / "allowlist.ts").read_text()
    assert "resolveDiscordPerson" in gate
    assert "IDENTITY_TOML_PATH" in gate
    assert "Object.entries(persons)" in allowlist
    assert "discord" in allowlist
    assert "block.user_id === discordUserId" in allowlist
    assert "user?.discordId" in gate and "user?.personId" in gate
    assert "personById" in gate
    assert re.findall(r"person\.(\w+) \?\? \[\]", allowlist) == ["discord"]
    persons = (ROOT / "nora" / "persons.py").read_text()
    assert 'DIRECT_PLATFORMS = ("signal", "whatsapp")' in persons
    auth = (ROOT / "app" / "src" / "auth.ts").read_text()
    assert sorted(re.findall(r'account\?\.provider === "(\w+)"', auth)) == ["dev", "discord", "otp"]


def test_the_document_skill_names_only_tools_that_exist() -> None:
    """A rule that tells her to call a tool she does not hold is a dead rule: a rename would
    otherwise leave her following an instruction to nothing."""
    from nora.agent.catalog.entries import NATIVE_TOOLS

    body = (SKILLS_DIR / "document-creation" / "SKILL.md").read_text(encoding="utf-8")
    named = {"document_publish", "document_read", "document_set_status", "computer_export"}
    for tool in named:
        assert f"`{tool}`" in body, f"the skill stopped naming {tool}"
        assert tool in NATIVE_TOOLS, f"the skill names {tool}, which is not a tool"


def test_the_document_skill_passes_the_egress_scan() -> None:
    from nora.agent.egress import scan_reply

    body = " ".join(
        (SKILLS_DIR / "document-creation" / "SKILL.md").read_text(encoding="utf-8").split()
    )
    assert scan_reply(body) is None, "the skill itself carries something egress would block"



def test_every_declared_tool_is_registered() -> None:
    """`tools` lists what a skill's procedure requires; a name the registry lacks is a typo that
    would hide the skill everywhere, so the strict store refuses it."""
    from nora.agent.catalog.entries import NATIVE_TOOLS

    assert SkillStore(SKILLS_DIR, known_tools=NATIVE_TOOLS).available()


def _listed(offered: frozenset[str]) -> list[str]:
    import asyncio

    from nora.domain.learned_skills import NullLearnedSkills
    from nora.skills.catalogue import SkillCatalogueSource

    source = SkillCatalogueSource(
        authored=SkillStore(SKILLS_DIR), learned=NullLearnedSkills(), learned_cap=0,
    )
    catalogue = asyncio.run(source.for_pass(offered=offered, scope=None))
    return [e.name for e in catalogue.entries]


def test_a_worker_lists_the_computer_and_document_skills() -> None:
    """A skill lists where its required tools are offered, not every tool its text mentions:
    the worker holds the computer and document tools, though never `image_create`."""
    from nora.agent.registry import ToolRegistry
    from nora.agent.subagent_tools import NEVER, granted_names

    listed = _listed(frozenset(granted_names(ToolRegistry()) - NEVER))
    assert {"computer-use", "document-creation"} <= set(listed)


def test_a_deployment_without_image_create_loses_only_the_image_skill() -> None:
    from nora.agent.catalog.entries import NATIVE_TOOLS

    every = _listed(frozenset(NATIVE_TOOLS))
    without = _listed(frozenset(NATIVE_TOOLS) - {"image_create"})
    assert sorted(set(every) - set(without)) == ["image-generation"]
