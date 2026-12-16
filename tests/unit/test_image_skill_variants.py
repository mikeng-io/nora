"""Adaptive provider-variant contracts for the `image-generation` runtime skill."""

from __future__ import annotations

from pathlib import Path

from strands import Agent

from nora.agent.factory import _build_skills_plugin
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


def test_strands_plugin_preserves_native_paths_for_unrelated_skills():
    plugin = _build_skills_plugin(
        SKILLS_DIR,
        skill_variants=skill_variants_for(image_gen_provider="vertex"),
    )
    agent = Agent(plugins=[plugin])
    by_name = {s.name: s for s in plugin.get_available_skills(agent)}

    assert "image-generation" in by_name
    assert "navigation" in by_name
    assert by_name["navigation"].path == SKILLS_DIR / "navigation"
    assert by_name["image-generation"].path == SKILLS_DIR / "image-generation"
    assert "gemini-3.1-flash-image" in (by_name["image-generation"].instructions or "")


async def test_portal_skills_payload_includes_selected_provider_variant():
    payload = await build_skills_payload(
        skills_dir=SKILLS_DIR,
        variants=skill_variants_for(image_gen_provider="vertex"),
    )
    by_name = {item["name"]: item for item in payload}
    assert "gemini-3.1-flash-image" in by_name["image-generation"]["instructions"]
    assert "gpt-image" not in by_name["image-generation"]["instructions"]


def test_skill_sources_passes_unmodified_nonconformant_siblings_through_raw(tmp_path: Path):
    from nora.skills.loader import skill_sources

    img_dir = tmp_path / "image-generation"
    (img_dir / "providers").mkdir(parents=True)
    (img_dir / "SKILL.md").write_text(
        "---\nname: image-generation\ndescription: Draw images.\n---\nCore body.\n",
        encoding="utf-8",
    )
    (img_dir / "providers" / "vertex.md").write_text("### Vertex\nProse.\n", encoding="utf-8")

    # Sibling whose directory name does not match frontmatter name — SkillStore
    # would skip it, but Strands strict=False should still receive its raw Path.
    weird_dir = tmp_path / "custom-sibling"
    weird_dir.mkdir()
    (weird_dir / "SKILL.md").write_text(
        "---\nname: mismatched-name\ndescription: Custom sibling.\n---\nBody.\n",
        encoding="utf-8",
    )

    sources = skill_sources(tmp_path, {"image-generation": "vertex"})
    assert weird_dir in sources
    composed = [item for item in sources if isinstance(item, tuple)]
    assert len(composed) == 1
    assert composed[0][0].name == "image-generation"
    assert "### Vertex" in composed[0][0].instructions
