"""What differs between Amazon's models on Bedrock, each fact beside the AWS page that states it.
A model not listed here is refused: nothing is known about what it accepts. Where AWS's pages do
not settle a question, the value is the one that refuses."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: What `ProviderConfig.address` puts before the Region.
ADDRESS_SCHEME = "bedrock-converse://"

_BEDROCK = "https://docs.aws.amazon.com/bedrock/latest/userguide"
_NOVA = "https://docs.aws.amazon.com/nova/latest/nova2-userguide"

#: The two neutral tool choices that force nothing (`nora.agent.tool_choice`).
_UNFORCED = ("auto", "none")


class ModelChoiceError(RuntimeError):
    """A model, or a setting for it, that Nora's guarantees do not hold on."""


@dataclass(frozen=True)
class ModelFacts:
    """How one model takes a request. `sources` maps a field to the page that states it."""

    model: str
    #: Geographic profile prefix to the Region prefixes that may call it. `global.` is separate.
    geo_profiles: Mapping[str, tuple[str, ...]]
    #: Regions AWS does not list for the global profile.
    no_global: tuple[str, ...]
    efforts: tuple[str, ...]
    #: Whether the effort is sent. A model with one fixed effort is sent none.
    sends_effort: bool
    #: Whether a call may force a tool, without and with reasoning on.
    forces_tool: bool
    forces_tool_reasoning: bool
    sends_temperature: bool
    min_output_tokens: int
    max_output_tokens: int
    sources: Mapping[str, str]

    def check_tool_choice(self, choice: Any, effort: str) -> None:
        """Refuse a forced tool AWS does not document for this model at this effort."""
        allowed = self.forces_tool if effort == "none" else self.forces_tool_reasoning
        if choice in _UNFORCED or allowed:
            return
        remedy = (' Set its reasoning_effort to "none".' if self.forces_tool
                  else " Choose another model where Nora must call a tool first.")
        raise ModelChoiceError(
            f"{self.model}: AWS does not document a required tool with reasoning_effort = "
            f"{effort!r}, and a conversation turn requires one.{remedy}")

    def check(self, *, max_tokens: int, effort: str, tool_choice: Any) -> None:
        """Refuse a setting this model does not accept, naming the setting."""
        if effort not in self.efforts:
            raise ModelChoiceError(
                f"{self.model} does not run at reasoning_effort = {effort!r}; "
                f"it takes {', '.join(self.efforts)}")
        if not self.min_output_tokens <= max_tokens <= self.max_output_tokens:
            raise ModelChoiceError(
                f"{self.model} takes max_tokens from {self.min_output_tokens} to "
                f"{self.max_output_tokens}, not {max_tokens}")
        self.check_tool_choice(tool_choice, effort)


MODELS = (
    ModelFacts(
        model="amazon.nova-2-lite-v1:0",
        geo_profiles={"us": ("us-", "ca-"), "eu": ("eu-",), "jp": ("ap-northeast-",)},
        no_global=("ap-east-1",),
        # `high` is absent: AWS wants maxTokens unset there, and Nora always sends a limit.
        efforts=("none", "low", "medium"),
        sends_effort=True,
        forces_tool=True,
        forces_tool_reasoning=False,  # not established
        sends_temperature=True,
        min_output_tokens=1,
        max_output_tokens=64_000,
        sources={
            "model": f"{_BEDROCK}/model-card-amazon-nova-2-lite.html",
            "geo_profiles": f"{_BEDROCK}/model-card-amazon-nova-2-lite.html",
            "no_global": f"{_BEDROCK}/model-card-amazon-nova-2-lite.html",
            "efforts": f"{_NOVA}/extended-thinking.html",
            "sends_effort": f"{_NOVA}/extended-thinking.html",
            "forces_tool": f"{_NOVA}/using-tools.html",
            "forces_tool_reasoning": f"{_BEDROCK}/tool-use-client-side.html",
            "sends_temperature": f"{_NOVA}/using-converse-api.html",
            "min_output_tokens": f"{_NOVA}/using-converse-api.html",
            "max_output_tokens": f"{_BEDROCK}/model-card-amazon-nova-2-lite.html",
        },
    ),
    ModelFacts(
        model="amazon.ergo-1.0",
        geo_profiles={"us": ("us-",)},
        no_global=("ap-east-1", "me-central-1", "me-south-1"),
        # Every value but `none` is accepted and none changes how much it reasons.
        efforts=("low", "medium", "high", "xhigh", "max"),
        sends_effort=False,
        forces_tool=False,  # not established
        forces_tool_reasoning=False,  # not established
        sends_temperature=False,  # not established
        min_output_tokens=8_192,
        max_output_tokens=131_072,
        sources={
            "model": f"{_BEDROCK}/model-card-amazon-ergo-1-0.html",
            "geo_profiles": f"{_BEDROCK}/model-card-amazon-ergo-1-0.html",
            "no_global": f"{_BEDROCK}/model-card-amazon-ergo-1-0.html",
            "efforts": f"{_BEDROCK}/model-card-amazon-ergo-1-0.html",
            "sends_effort": f"{_BEDROCK}/model-card-amazon-ergo-1-0.html",
            "forces_tool": f"{_BEDROCK}/tool-use-client-side.html",
            "forces_tool_reasoning": f"{_BEDROCK}/tool-use-client-side.html",
            "sends_temperature": f"{_BEDROCK}/model-card-amazon-ergo-1-0.html",
            "min_output_tokens": f"{_BEDROCK}/model-card-amazon-ergo-1-0-coding-tools.html",
            "max_output_tokens": f"{_BEDROCK}/model-card-amazon-ergo-1-0.html",
        },
    ),
)


def facts_for(model_id: str, region: str) -> ModelFacts:
    """The facts for an inference profile id, refused unless `region` may call it."""
    for facts in MODELS:
        if model_id == facts.model:
            raise ModelChoiceError(
                f"{model_id} is called through an inference profile: use global.{model_id}")
        prefix = model_id.removesuffix(f".{facts.model}")
        if prefix == model_id:
            continue
        if prefix == "global":
            callable_here = region not in facts.no_global
        else:
            callable_here = region.startswith(facts.geo_profiles.get(prefix, ()))
        if not callable_here:
            raise ModelChoiceError(f"{model_id} cannot be called from the Region {region}")
        return facts
    raise ModelChoiceError(
        f"{model_id!r} is not a Bedrock model Nora knows; she knows "
        + ", ".join(f"global.{facts.model}" for facts in MODELS))
