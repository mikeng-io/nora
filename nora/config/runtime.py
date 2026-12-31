"""Core runtime, LLM, engagement, store, routing, scheduling, and tool configuration models."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from nora.config.common import _resolve_context_field


class LimitsConfig(BaseModel):
    """All three caps bound the whole tag loop. Require an explicit output cap
    because Strands treats an omitted cap as unbounded."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    turns: int
    total_tokens: int
    output_tokens: int


class LLMConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = ""
    base_url: str = Field(default_factory=str)
    api_key_env: str = "OMNIROUTE_API_KEY"
    model: str
    max_tokens: int
    temperature: float
    timeout_seconds: float
    # Reasoning shares the output budget and can crowd out tool calls. DeepSeek V4
    # rejects auto effort and forced tool choice while thinking.
    reasoning_effort: str = "low"
    # Deferred loading sends full schemas only for hot tools. Other admitted tools can
    # be loaded on demand in tag and fire turns.
    defer_tools: bool = False
    limits: LimitsConfig
    # Override named native budgets without discarding the remaining defaults.
    budgets: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _budget_values_are_real(self) -> LLMConfig:
        # The names are checked by `Config`, which knows the enabled plugins' tools too.
        for name, value in self.budgets.items():
            if value < 1:
                raise ValueError(
                    f"[llm.budgets] {name} = {value}: a budget below 1 would "
                    "make the tool unreachable. Remove the tool instead of "
                    "starving it."
                )
        return self


class TriggerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Default on to preserve text matching when the key is omitted.
    enabled: bool = True
    text: str
    min_interval_seconds: float


class ReactionsConfig(BaseModel):
    """Progress reactions on the triggering message. Disabling them must leave reply
    delivery intact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # On by default: with reactions off, a tag that dies leaves no trace in the group.
    enabled: bool = True


class QueueConfig(BaseModel):
    """Bound the per-conversation FIFO for tags that arrive during an active turn, and say when a
    room that went quiet is looked at."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # No staleness rule: queued tags keep their place; only the arrival past max_depth is shed.
    max_depth: int = Field(default=16, ge=1)
    # One look at what people said, in a room with `ambient` and `proactive` where nobody called
    # her, once it has been quiet this long.
    look_when_quiet: bool = False
    quiet_seconds: float = Field(default=120, ge=10)


class EngagementConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    policy: Literal["trigger_text"]
    trigger: TriggerConfig
    reactions: ReactionsConfig = ReactionsConfig()
    queue: QueueConfig = QueueConfig()


class ProactiveConfig(BaseModel):
    """Settings for deciding how to act in the originating room when a reminder falls due."""

    model_config = ConfigDict(extra="forbid")

    reasoning_effort: str = "none"
    # Reasoning counts against this turn's separate per-call output ceiling.
    max_tokens: int = Field(default=20000, gt=0)


class ReactionConfig(BaseModel):
    """Bound reaction selection on the first reply. On timeout, send the original
    reply without delaying it further."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    model: str = ""
    # "none", not inherited: a reasoning budget spent inside `max_tokens` truncates the verdict.
    reasoning_effort: Literal[
        "", "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] = "none"
    timeout_seconds: float = Field(default=6.0, gt=0)
    max_tokens: int = Field(default=200, ge=16)


class StoreConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Name the PostgreSQL URL variable so credentials stay out of configuration.
    database_url_env: str = "DATABASE_URL"
    # False: a start only checks the schema, which `nora migrate` brings to head.
    migrate_at_start: bool = True
    # False: a connection closes after use, so none stays open while Nora is idle.
    keep_connections: bool = True
    # A PostgreSQL URL supplies no directory for local media storage.
    data_dir: Path
    max_per_conversation: int
    context_window: int
    # A quoted parent can pull the transcript back by a bounded read depth.
    quote_margin: int = 10
    quote_window_multiplier: int = 3
    # How many read rows the TAG prompt renders. `context_window` remains the
    # quote-read depth; verbatim attribution is a separate whole-history search.
    # An explicit value above `context_window` is refused.
    prompt_window: int | None = Field(default=None, ge=1)

    @property
    def effective_prompt_window(self) -> int:
        """Default to 20 rows clamped to context_window. Reject an explicit value
        beyond that window."""
        return min(20 if self.prompt_window is None else self.prompt_window,
                   self.context_window)
    # Enable the count-based message prune independently of source horizons.
    prune_enabled: bool = True

    @model_validator(mode="after")
    def _resolve_paths(self, info: ValidationInfo) -> StoreConfig:
        _resolve_context_field(self, "data_dir", info)
        if self.prompt_window is not None and self.prompt_window > self.context_window:
            raise ValueError(
                f"[store] prompt_window ({self.prompt_window}) cannot exceed "
                f"context_window ({self.context_window}): it is a slice of what "
                "was read, not a second read"
            )
        return self



class RouteConfig(BaseModel):
    """Google routing. Restrict the named Maps key to Routes, Places and Geocoding."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    api_key_env: str = "GOOGLE_MAPS_API_KEY"
    routes_url: str = "https://routes.googleapis.com/directions/v2:computeRoutes"
    places_url: str = "https://places.googleapis.com/v1/places:searchText"
    # Region and language that bias place search and route text; empty sends none.
    region_code: str = ""
    language_code: str = ""


class ToolOriginsConfig(BaseModel):
    """Fixed origins for shared tool catalogues."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    releases_url: str = "https://api.github.com/repos/mikeng-io/nora"
    giphy_url: str = "https://api.giphy.com/v1/gifs"


class PreviewConfig(BaseModel):
    """Optional sender-generated link cards. Disabled by default to avoid fetching
    outbound URLs implicitly."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    timeout_seconds: float = Field(default=3.0, gt=0)
    max_bytes: int = Field(default=262_144, gt=0)
    # Separately switchable: the image is the expensive half (a second fetch, base64 in the body).
    image: bool = True
    image_max_bytes: int = Field(default=262_144, gt=0)



class HeartbeatConfig(BaseModel):
    """Enable and bound the graph proactive delivery poller."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    tick_seconds: float = 60.0
    timeout_seconds: float = 120.0


class ComputeConfig(BaseModel):
    """Optional poller for jobs whose results arrive after the initiating turn."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    poll_tick_seconds: float = 10.0



class OtpConfig(BaseModel):
    """One-time code delivery by private Signal or WhatsApp message. A code goes only to
    somebody in identity.toml."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    # HMAC key the codes are hashed under, so the table cannot be turned back into codes.
    secret_env: str = "NORA_OTP_SECRET"  # noqa: S105 — names an env var, not a secret
    ttl_seconds: int = Field(default=300, gt=0, le=3600)
    max_attempts: int = Field(default=5, gt=0, le=20)
    max_per_hour: int = Field(default=5, gt=0, le=60)
    # The day cap bounds what a stranger who knows somebody's number can send them and guess.
    max_per_day: int = Field(default=10, gt=0, le=200)



class AgentConfig(BaseModel):
    """Agent identity shared by configuration and doctrine."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Lowercase and stable: changing it starts a new trace lineage.
    name: str = "nora"
    # Public handles are display text people address the agent by, never an identity:
    # nothing matches a sender against them.
    handles: dict[str, str] = Field(default_factory=dict)

    @field_validator("handles")
    @classmethod
    def _handles_are_network_keys(cls, value: dict[str, str]) -> dict[str, str]:
        """Network keys must match wire names for platform joins."""
        for network, handle in value.items():
            if network != network.strip().lower() or not network:
                raise ValueError(
                    f"[agent.handles] key {network!r} must be a lowercase network "
                    "key such as \"signal\" or \"whatsapp\""
                )
            if not handle.strip().lstrip("@"):
                raise ValueError(
                    f"[agent.handles] {network} is empty; delete the key instead "
                    "of declaring a handle with nothing in it"
                )
        return value


class McpMountConfig(BaseModel):
    """Scope permissions to the mounted server because dynamically discovered tools
    have no stable config-time identity."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    base_url: str
    token_env: str
    budget: int


class ToolsConfig(BaseModel):
    """The `[tools.mcp.<name>]` mount points. A second server is a second `mcp` dict entry — no
    schema change, matching the documented target ("add an MCP server -> no Python")."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mcp: dict[str, McpMountConfig] = Field(default_factory=dict)


class ContentChecksConfig(BaseModel):
    """Optional content/disclosure filters; credentials and doctrine stay guarded."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
