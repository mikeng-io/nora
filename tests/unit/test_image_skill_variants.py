"""Adaptive provider-variant contracts for the `image-generation` runtime skill."""

from __future__ import annotations

import asyncio
from pathlib import Path

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.domain.learned_skills import NullLearnedSkills
from nora.skills.catalogue import SkillCatalogueSource
from nora.skills.loader import SkillStore, skill_variants_for
from nora.web.skills import build_skills_payload

SKILLS_DIR = Path(__file__).resolve().parents[2] / "nora" / "skills"
_TOKEN_CEILING = 1500


def _body_tokens(text: str) -> int:
    import tiktoken

    return len(tiktoken.get_encoding("cl100k_base").encode(text))


def test_every_image_skill_variant_stays_within_budget_and_isolated(example_config):
    from tests.test_skill_content import _SCENARIOS

    cases = (
        ("xai", (example_config.image_gen.xai.model, example_config.image_gen.xai.quality_model)),
        ("openai", (example_config.image_gen.openai.model,)),
        ("openai_codex", (example_config.image_gen.openai_codex.model,)),
        (
            "vertex",
            (example_config.image_gen.vertex.model, example_config.image_gen.vertex.quality_model),
        ),
    )
    for provider, models in cases:
        store = SkillStore(SKILLS_DIR, variants=skill_variants_for(image_gen_provider=provider))
        skill = store.resolve("image-generation")
        assert skill is not None
        headings = [ln for ln in skill.instructions.splitlines() if ln.startswith("### ")]
        for model in models:
            assert any(model in h for h in headings), (provider, model, headings)
        assert _body_tokens(skill.instructions) <= _TOKEN_CEILING, provider
        assert "—" not in skill.instructions and "–" not in skill.instructions, provider
        haystack = (skill.description + "\n" + skill.instructions).lower()
        for scenario in _SCENARIOS["image-generation"]:
            assert scenario not in haystack, (provider, scenario)

    vertex = SkillStore(
        SKILLS_DIR, variants=skill_variants_for(image_gen_provider="vertex"),
    ).resolve("image-generation")
    assert vertex is not None
    assert example_config.image_gen.openai.model not in vertex.instructions
    assert example_config.image_gen.xai.model not in vertex.instructions


def test_the_live_catalogue_loads_the_selected_variant_and_leaves_other_skills_plain():
    source = SkillCatalogueSource(
        authored=SkillStore(
            SKILLS_DIR, variants=skill_variants_for(image_gen_provider="vertex"),
            known_tools=NATIVE_TOOLS,
        ),
        learned=NullLearnedSkills(), learned_cap=0,
    )
    catalogue = asyncio.run(source.for_pass(offered=frozenset(NATIVE_TOOLS), scope=None))
    image = asyncio.run(catalogue.load("image-generation"))
    navigation = asyncio.run(catalogue.load("navigation"))

    assert "gemini-3.1-flash-image" in image["instructions"]
    assert "gpt-image" not in image["instructions"]
    assert navigation["instructions"] == SkillStore(SKILLS_DIR).resolve("navigation").instructions


async def test_portal_skills_payload_includes_selected_provider_variant():
    payload = await build_skills_payload(
        skills_dir=SKILLS_DIR,
        variants=skill_variants_for(image_gen_provider="vertex"),
    )
    by_name = {item["name"]: item for item in payload}
    assert "gemini-3.1-flash-image" in by_name["image-generation"]["instructions"]
    assert "gpt-image" not in by_name["image-generation"]["instructions"]
