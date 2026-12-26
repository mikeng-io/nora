"""What differs between Amazon's models on Bedrock. Beside each value is the AWS page that states
it, under docs.aws.amazon.com/bedrock/latest/userguide/ or, from `nova2-userguide`, /nova/latest/.
A model not listed is refused: nothing is known about what it accepts. Where AWS's pages do not
settle a question, the value is what the model was seen to do, or else the one that refuses."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: What `ProviderConfig.address` puts before the Region.
ADDRESS_SCHEME = "bedrock-converse://"

#: The two neutral tool choices that force nothing (`nora.agent.tool_choice`).
_UNFORCED = ("auto", "none")


class ModelChoiceError(RuntimeError):
    """A model, or a setting for it, that Nora's guarantees do not hold on."""


@dataclass(frozen=True)
class ModelFacts:
    """How one model takes a request."""

    model: str
    #: Inference profile prefix to the Regions AWS lists as its sources.
    profiles: Mapping[str, tuple[str, ...]]
    efforts: tuple[str, ...]
    #: Whether the effort is sent. A model with one fixed effort is sent none.
    sends_effort: bool
    #: Whether a call may force a tool, without and with reasoning on.
    forces_tool: bool
    forces_tool_reasoning: bool
    #: The accepted range, or None for a model that is sent no temperature.
    temperature: tuple[float, float] | None
    min_output_tokens: int
    max_output_tokens: int
    #: Whether a mark after text, in the system prompt or a message, has AWS keep what is before it.
    keeps_marked: bool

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

    def check(self, *, max_tokens: int, temperature: float, effort: str,
              tool_choice: Any) -> None:
        """Refuse a setting this model does not accept, naming the setting."""
        if effort not in self.efforts:
            raise ModelChoiceError(
                f"{self.model} does not run at reasoning_effort = {effort!r}; "
                f"it takes {', '.join(self.efforts)}")
        if not self.min_output_tokens <= max_tokens <= self.max_output_tokens:
            raise ModelChoiceError(
                f"{self.model} takes max_tokens from {self.min_output_tokens} to "
                f"{self.max_output_tokens}, not {max_tokens}")
        if self.temperature and not self.temperature[0] <= temperature <= self.temperature[1]:
            raise ModelChoiceError(
                f"{self.model} takes a temperature from {self.temperature[0]} to "
                f"{self.temperature[1]}, not {temperature}")
        self.check_tool_choice(tool_choice, effort)


_US = ("us-east-1", "us-east-2", "us-west-1", "us-west-2")
_CANADA = ("ca-central-1", "ca-west-1")
_EU_GEO = ("eu-central-1", "eu-north-1", "eu-south-1", "eu-south-2", "eu-west-1", "eu-west-3")
#: What both cards list for `global.`, beyond the groups above.
_REST = ("eu-west-2", "il-central-1", "ap-east-2", "ap-northeast-1", "ap-northeast-2",
         "ap-south-1", "ap-southeast-1", "ap-southeast-2", "ap-southeast-3", "ap-southeast-4",
         "ap-southeast-5", "ap-southeast-6", "ap-southeast-7")
_GLOBAL = (*_US, *_CANADA, *_EU_GEO, *_REST)

MODELS = (
    ModelFacts(
        model="amazon.nova-2-lite-v1:0",  # model-card-amazon-nova-2-lite.html
        profiles={  # model-card-amazon-nova-2-lite.html
            "global": (*_GLOBAL, "me-central-1"),
            "us": (*_US, *_CANADA),
            "eu": _EU_GEO,
            "jp": ("ap-northeast-1",),
        },
        # `high` is absent: AWS wants maxTokens unset there, and Nora always sends a limit.
        efforts=("none", "low", "medium"),  # nova2-userguide/extended-thinking.html
        sends_effort=True,  # nova2-userguide/extended-thinking.html
        forces_tool=True,  # nova2-userguide/using-tools.html
        forces_tool_reasoning=False,  # not established; tool-use-client-side.html
        temperature=(0.0, 1.0),  # nova2-userguide/using-converse-api.html
        min_output_tokens=1,  # nova2-userguide/using-converse-api.html
        max_output_tokens=64_000,  # model-card-amazon-nova-2-lite.html
        keeps_marked=True,  # prompt-caching.html: 5 minutes, up to 20,000 tokens
    ),
    ModelFacts(
        model="amazon.ergo-1.0",  # model-card-amazon-ergo-1-0.html
        profiles={  # model-card-amazon-ergo-1-0.html
            "global": (*_GLOBAL, "eu-central-2", "ap-northeast-3", "ap-south-2", "af-south-1",
                       "mx-central-1", "sa-east-1"),
            "us": _US,
        },
        # Every value but `none` is accepted and none changes how much it reasons.
        efforts=("low", "medium", "high", "xhigh", "max"),  # model-card-amazon-ergo-1-0.html
        sends_effort=False,  # model-card-amazon-ergo-1-0.html
        # AWS's API reference names other makers and Nova for a named tool, and not Ergo. Asked on
        # 26 December 2026 with words that tempt it not to, it used a tool in all 30 calls that
        # required any, the right one in all 30 that named one, and one in 15 of 30 left free.
        forces_tool=True,
        forces_tool_reasoning=True,
        temperature=None,  # not established; model-card-amazon-ergo-1-0.html
        min_output_tokens=8_192,  # model-card-amazon-ergo-1-0-coding-tools.html
        max_output_tokens=131_072,  # model-card-amazon-ergo-1-0.html
        keeps_marked=False,  # prompt-caching.html: it takes no mark in the messages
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
        if region not in facts.profiles.get(prefix, ()):
            raise ModelChoiceError(f"{model_id} cannot be called from the Region {region}")
        return facts
    raise ModelChoiceError(
        f"{model_id!r} is not a Bedrock model Nora knows; she knows "
        + ", ".join(f"global.{facts.model}" for facts in MODELS))
