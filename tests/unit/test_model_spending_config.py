"""A monthly limit starts only when Nora knows the price of every model she may call."""

from __future__ import annotations

import tomllib

import pytest
from pydantic import ValidationError

from nora.config import Config
from nora.config_models import configured_models

FREE = {"input": 0, "cached_input": 0, "output": 0}


def _config(path, *, without: str = "", **changes) -> Config:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    plain = Config.model_validate(data, context={"base": path.parent})
    prices = {model: FREE for model in configured_models(plain) if model != without}
    data["model_spending"] = {"monthly_limit_usd": 100, "prices": prices}
    for section, values in changes.items():
        data[section] = {**data.get(section, {}), **values}
    return Config.model_validate(data, context={"base": path.parent})


@pytest.mark.parametrize(("model", "where"), [
    ("ollamacloud/deepseek-v4-flash:0731", r"\[llm\] model"),
    ("nora-judge", r"\[judge\] model"),
    ("ollamacloud/glm-5.3-flash", r"\[media\] vision_model"),
    ("mimo-v2.6-flash", r"\[media\.describe\.audio\] model"),
])
def test_a_limit_with_a_price_missing_refuses_to_start_and_names_the_model(
        example_config_path, model, where):
    assert _config(example_config_path).model_spending.monthly_limit_usd == 100
    with pytest.raises(ValidationError, match=f"needs a price for '{model}' \\({where}\\)"):
        _config(example_config_path, without=model)


@pytest.mark.parametrize(("section", "values", "switch"), [
    ("memory", {"index": {"embedder_model": "m@1"}}, ("index", "embed")),
    ("computer", {"enabled": True, "browse": {"model": "m@1"}}, ("browse", "enabled")),
    ("reaction", {"model": "m@1"}, ("enabled",)),
])
def test_a_feature_needs_its_models_price_only_once_it_is_switched_on(
        example_config_path, section, values, switch):
    _config(example_config_path, **{section: values})
    *inner, last = switch
    place = values
    for name in inner:
        place = place[name]
    place[last] = True
    with pytest.raises(ValidationError, match="needs a price for 'm@1'"):
        _config(example_config_path, **{section: values})


@pytest.mark.parametrize("changes", [
    {"image_gen": {"enabled": True}}, {"video_gen": {"enabled": True}},
    {"speech": {"tts": {"enabled": True}}},
])
def test_a_limit_refuses_generation_it_could_not_count(example_config_path, changes):
    refusal = r"cannot count what \[(image_gen|video_gen|speech\.tts)\]"
    with pytest.raises(ValidationError, match=refusal):
        _config(example_config_path, **changes)


def test_a_price_is_written_in_full(example_config_path):
    data = tomllib.loads(example_config_path.read_text(encoding="utf-8"))
    data["model_spending"] = {"prices": {"m": {"input": 1, "output": 1}}}
    with pytest.raises(ValidationError, match="cached_input"):
        Config.model_validate(data, context={"base": example_config_path.parent})
