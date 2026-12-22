"""Settings for where her models are reached: `[providers.<name>]`, `[model_routes.<purpose>]`."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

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
