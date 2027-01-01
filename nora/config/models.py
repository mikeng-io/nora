"""Settings for where her models are reached: `[providers.<name>]`, `[model_routes.<purpose>]`."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nora.agent.bedrock_models import ADDRESS_SCHEME

BEDROCK = "bedrock-converse"
_REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-\d")
MediaModality = Literal["image", "audio", "video"]
#: What a provider takes for how much a model thinks.
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
ALL_MEDIA_MODALITIES: tuple[MediaModality, ...] = ("image", "audio", "video")
_FORBIDDEN_HEADER_NAMES = frozenset({
    "authorization", "proxy-authorization", "x-api-key", "api-key",
    "x-goog-api-key", "x-auth-token", "cookie",
})


def _is_credential_header(name: str) -> bool:
    low = name.lower()
    return low in _FORBIDDEN_HEADER_NAMES or "api-key" in low or "apikey" in low


class ProviderConfig(BaseModel):
    """One model connection. `bedrock-converse` signs in through AWS's own chain, so it takes a
    Region and holds no address, key, headers or media modalities."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    base_url: str = ""
    api_key_env: str = ""
    api: Literal["openai-chat-completions", "bedrock-converse"] = "openai-chat-completions"
    region: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    session_header: str = ""
    accepts: tuple[MediaModality, ...] | None = None

    @model_validator(mode="after")
    def _has_what_its_api_needs(self) -> ProviderConfig:
        if self.api == BEDROCK:
            missing = [] if self.region else ["region"]
            unused = [
                name for name in ("base_url", "api_key_env", "headers", "session_header", "accepts")
                if getattr(self, name) is not None and getattr(self, name) != ""
                and getattr(self, name) != {}
            ]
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
        for key in self.headers:
            clean = key.strip()
            if not clean or clean != key:
                raise ValueError(f"header name {key!r} must be non-empty without outer whitespace")
            if _is_credential_header(clean):
                raise ValueError(
                    f"credential header {key!r} belongs in api_key_env / secret.toml, "
                    "never in provider headers"
                )
        if self.session_header:
            clean = self.session_header.strip()
            if clean != self.session_header or _is_credential_header(clean):
                raise ValueError(f"invalid session_header {self.session_header!r}")
        return self

    @property
    def address(self) -> str:
        """What tells two connections apart: the base URL, or the api and its Region."""
        return f"{ADDRESS_SCHEME}{self.region}" if self.api == BEDROCK else self.base_url

    @property
    def media_modalities(self) -> tuple[MediaModality, ...]:
        """Which media modalities this endpoint may receive."""
        if self.api == BEDROCK:
            return ()
        return ALL_MEDIA_MODALITIES if self.accepts is None else self.accepts


class ModelRoute(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    provider: str = ""
    model: str = ""


#: The jobs whose route is a declared setting. `judge` is the judge she keeps beside her main
#: model, which `lesson_check` is unless that has a route of its own.
SETTABLE_ROUTES = ("judge", "lesson_check", "dreamer", "vision")


def with_judge(routes: dict[str, ModelRoute]) -> dict[str, ModelRoute]:
    """The routes with what `lesson_check` leaves open taken from `judge`: its provider, and its
    model where that is the same provider's."""
    judge, own = routes.get("judge"), routes.get("lesson_check", ModelRoute())
    if judge is None:
        return routes
    provider = own.provider or judge.provider
    model = own.model or (judge.model if provider == judge.provider else "")
    return {**routes, "lesson_check": ModelRoute(provider=provider, model=model)}


def same_model_ignoring_maker_prefix(one: str, other: str) -> bool:
    """Whether two names are of one model: a provider of many puts the maker's before it. Only a
    new choice is held to it: a start compares whole names, or hosts that run would stop."""
    return one.rpartition("/")[2] == other.rpartition("/")[2]


def provider_for(cfg: Any, purpose: str) -> ProviderConfig | None:
    """Return the declared ProviderConfig for `purpose`, or None when using legacy [llm]."""
    route = cfg.model_routes.get(purpose, ModelRoute())
    name = route.provider or cfg.llm.provider
    return cfg.providers.get(name) if name else None


def check_named_media_providers(cfg: Any) -> None:
    """Refuse a media provider that is not declared, is no chat-completions one or does not take
    the modality. It asks for no declared setting, so whoever reads the file alone applies it."""
    for modality in ALL_MEDIA_MODALITIES:
        describer = getattr(cfg.media.describe, modality)
        if describer is None or not describer.provider:
            continue
        if describer.provider not in cfg.providers:
            raise ValueError(
                f"unknown media model provider: {describer.provider!r} "
                f"(define [providers.{describer.provider}] or omit provider)"
            )
        endpoint = cfg.providers[describer.provider]
        if endpoint.api == BEDROCK:
            raise ValueError("a media provider must be openai-chat-completions")
        if describer.enabled and modality not in endpoint.media_modalities:
            raise ValueError(f"media provider {describer.provider!r} does not accept {modality}")


def validate_media_providers(cfg: Any) -> None:
    """Refuse a media model that is missing, or an inherited provider that does not take the
    modality."""
    vision_route = cfg.model_routes.get("vision", ModelRoute())
    inherited = vision_route.provider or cfg.llm.provider
    for modality in ALL_MEDIA_MODALITIES:
        describer = cfg.media.describer_for(modality)
        if describer is None:
            continue
        if describer.provider:
            if describer.enabled and not describer.model:
                raise ValueError("a media provider requires an explicit model")
        elif describer.enabled:
            # Minimal configs (such as eval subjects) omit [media] altogether and leave
            # encryption_key_env empty (custody off). Refuse a missing image model only when
            # media custody or image reading is actually configured.
            media_configured = (
                bool(cfg.media.encryption_key_env)
                or "image" in cfg.media.describe.model_fields_set
                or "vision_model" in cfg.media.model_fields_set
            )
            if (
                modality == "image" and cfg.media.enabled and media_configured
                and not describer.model and not vision_route.model
            ):
                raise ValueError(
                    "enabled image describer requires [media] vision_model, "
                    "[media.describe.image] model, or [model_routes.vision] model"
                )
            if inherited and inherited in cfg.providers:
                endpoint = cfg.providers[inherited]
                if endpoint.api != BEDROCK and modality not in endpoint.media_modalities:
                    raise ValueError(
                        f"media provider {inherited!r} does not accept {modality}"
                    )


def check_models_together(cfg: Any, *, none: bool) -> None:
    """Refuse models that do not go together. With `none` nobody has given her main one yet, and
    only its provider is looked at."""
    if cfg.llm.provider and cfg.llm.provider not in cfg.providers:
        raise ValueError("unknown default model provider")
    if none:
        return
    if not cfg.llm.provider and not cfg.llm.base_url:
        raise ValueError("llm requires provider or base_url")
    for route in cfg.model_routes.values():
        if route.provider and route.provider != cfg.llm.provider and not route.model:
            raise ValueError("a changed provider requires an explicit model")
    validate_media_providers(cfg)
    check_bedrock_purposes(cfg)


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
