"""The model providers a release knows by itself, each at its fixed address, so that a new
installation is given a key and a model without a `[providers.<name>]` table. The file may change
what is sent to one or add its own; nothing asked over the API makes an address
(docs/design/system/settings.md)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from types import MappingProxyType
from typing import Any

from nora.config.models import ProviderConfig

CATALOG: Mapping[str, ProviderConfig] = MappingProxyType({
    "openai": ProviderConfig(
        base_url="https://api.openai.com/v1", api_key_env="OPENAI_API_KEY",
        accepts=("image", "audio")),
    "openrouter": ProviderConfig(
        base_url="https://openrouter.ai/api/v1", api_key_env="OPENROUTER_API_KEY",
        accepts=("image", "audio", "video")),
    "gemini": ProviderConfig(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        api_key_env="GEMINI_API_KEY", accepts=("image", "audio", "video")),
    "anthropic": ProviderConfig(
        base_url="https://api.anthropic.com/v1", api_key_env="ANTHROPIC_API_KEY",
        accepts=("image",)),
})


def _named(data: Mapping[str, Any]) -> Iterator[Any]:
    """The provider of each job in the raw tables."""
    def table(of: Any, key: str) -> Mapping[str, Any]:
        found = of.get(key) if isinstance(of, Mapping) else None
        return found if isinstance(found, Mapping) else {}

    jobs = (*table(data, "model_routes").values(),
            *table(table(data, "media"), "describe").values(), table(data, "llm"))
    return (job.get("provider") for job in jobs if isinstance(job, Mapping))


def with_catalog(data: Mapping[str, Any]) -> dict[str, Any]:
    """The raw tables with each provider of the catalogue that a job names. The others stay out:
    an unused one is no part of a configuration, and asks for no key."""
    declared = data.get("providers", {})
    if not isinstance(declared, Mapping):  # the config model says what is wrong with it
        return dict(data)
    providers = dict(declared)
    for name, preset in CATALOG.items():
        own = providers.get(name)
        # A table that says where it is stands alone, as it did before there was a catalogue.
        if isinstance(own, Mapping) and not {"base_url", "api", "region"} & own.keys():
            providers[name] = {**preset.model_dump(exclude_unset=True), **own}
    for name in _named(data):
        if isinstance(name, str) and name in CATALOG and name not in providers:
            providers[name] = CATALOG[name].model_dump(exclude_unset=True)
    return {**data, "providers": providers} if providers else dict(data)
