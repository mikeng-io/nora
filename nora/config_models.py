"""Settings for where her models are reached: `[providers.<name>]`, `[model_routes.<purpose>]`."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nora.agent.bedrock_models import ADDRESS_SCHEME

BEDROCK = "bedrock-converse"
_REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-\d")


class ProviderConfig(BaseModel):
    """One model connection. `bedrock-converse` signs in through AWS's own chain, so it takes a
    Region and holds no address and no key."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    base_url: str = ""
    api_key_env: str = ""
    api: Literal["openai-chat-completions", "bedrock-converse"] = "openai-chat-completions"
    region: str = ""

    @model_validator(mode="after")
    def _has_what_its_api_needs(self) -> ProviderConfig:
        if self.api == BEDROCK:
            missing = [] if self.region else ["region"]
            unused = [name for name in ("base_url", "api_key_env") if getattr(self, name)]
        else:
            # Present but empty is allowed: the block may be a placeholder nothing uses.
            missing = [name for name in ("base_url", "api_key_env")
                       if name not in self.model_fields_set]
            unused = ["region"] if self.region else []
        if missing:
            raise ValueError(f'a provider with api = "{self.api}" requires {missing[0]}')
        if unused:
            raise ValueError(f'a provider with api = "{self.api}" takes no {unused[0]}')
        if self.region and not _REGION.fullmatch(self.region):
            raise ValueError(f"region = {self.region!r} is not an AWS Region name")
        return self

    @property
    def address(self) -> str:
        """What tells two connections apart: the base URL, or the api and its Region."""
        return f"{ADDRESS_SCHEME}{self.region}" if self.api == BEDROCK else self.base_url


class ModelRoute(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    provider: str = ""
    model: str = ""


class ModelPriceConfig(BaseModel):
    """US dollars for one million tokens. A model that runs at home is written as three zeros."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    input: Decimal = Field(ge=0)
    cached_input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)


class ModelSpendingConfig(BaseModel):
    """`[model_spending]`: the most a UTC calendar month's model calls may cost, unset for none."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    monthly_limit_usd: Decimal | None = Field(default=None, gt=0)
    background_share: Decimal = Field(default=Decimal("0.8"), gt=0, le=1)
    prices: dict[str, ModelPriceConfig] = {}


def configured_models(cfg: Any) -> dict[str, str]:
    """Every model a switched-on feature calls, each with the first setting that names it."""
    media, llm, embedder = cfg.media, cfg.llm.model, cfg.memory.index
    routes = [
        ("tag", llm, "[llm] model", True),
        ("proactive", llm, "[model_routes.proactive]", True),
        ("summons", llm, "[model_routes.summons]", cfg.social.instagram.summons.enabled),
        ("dreamer", cfg.dreamer_model(), "[dreamer] model", True),
        ("lesson_check", cfg.judge.model, "[judge] model", True),
        ("subagent", cfg.dreamer_model(), "[model_routes.subagent]", cfg.subagent.enabled),
        ("browse", cfg.computer.browse.model, "[computer.browse] model",
         cfg.computer.enabled and cfg.computer.browse.enabled),
        ("reaction", cfg.reaction.model or llm, "[reaction] model", cfg.reaction.enabled),
        ("vision", media.vision_model, "[media] vision_model", media.enabled),
        ("vision", media.comprehension_text_model, "[media] comprehension_text_model",
         media.enabled and bool(media.comprehension_text_model)),
    ]
    found = [(cfg.endpoint(purpose, model)[2], where)
             for purpose, model, where, used in routes if used]
    for modality in ("image", "audio", "video"):
        describer = media.describer_for(modality)
        if media.enabled and describer is not None and describer.enabled and describer.model:
            routed = describer.provider == "omniroute" and "vision" in cfg.model_routes
            found.append((
                cfg.endpoint("vision", describer.model)[2] if routed else describer.model,
                f"[media.describe.{modality}] model"))
    if embedder.embed:
        found.append((embedder.embedder_model, "[memory.index] embedder_model"))
    return dict(reversed(found))


def check_model_prices(cfg: Any) -> None:
    """With a spending limit set, refuse a model or feature whose cost it could not count."""
    spending = cfg.model_spending
    if spending.monthly_limit_usd is None:
        return
    for model, where in configured_models(cfg).items():
        if model not in spending.prices:
            raise ValueError(
                f'[model_spending] monthly_limit_usd needs a price for {model!r} ({where}): add '
                f'[model_spending.prices."{model}"], with zeros if it runs at home')
    for enabled, section in ((cfg.image_gen.enabled, "image_gen"),
                             (cfg.video_gen.enabled, "video_gen"),
                             (cfg.speech.tts.enabled, "speech.tts")):
        if enabled:
            raise ValueError(
                f"[model_spending] monthly_limit_usd cannot count what [{section}] costs: set "
                f"[{section}] enabled = false, or remove the limit")


def check_bedrock_purposes(cfg: Any) -> None:
    """Refuse a switched-on feature whose model calls exist only for chat completions."""
    features = (
        ("reaction", cfg.reaction.enabled, "[reaction] enabled = false"),
        ("speech_format", cfg.speech.tts.enabled and cfg.speech.tts.format.mode == "model",
         '[speech.tts.format] mode = "normalise"'),
        ("browse", cfg.computer.enabled and cfg.computer.browse.enabled,
         "[computer.browse] enabled = false"),
        ("vision", cfg.media.comprehension, "[media] comprehension = false"),
    )
    for purpose, enabled, off in features:
        route = cfg.model_routes.get(purpose, ModelRoute())
        provider = cfg.providers.get(route.provider or cfg.llm.provider)
        if enabled and provider is not None and provider.api == BEDROCK:
            raise ValueError(
                f"{purpose} cannot run on a {BEDROCK} provider: name an openai-chat-completions "
                f"provider in [model_routes.{purpose}], or set {off}")
