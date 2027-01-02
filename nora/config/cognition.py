"""Memory, doctrine, dreamer, cognition, subagent, assessment, lineage, and skills configuration."""

from __future__ import annotations

import os
from functools import cached_property
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from nora.config.common import _resolve_context_field
from nora.config.wake import WakeConfig
from nora.domain.standing import DEFAULT_STANDING_STORE_TIMEOUT_SECONDS


class SkillsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # How many learned skills one unit's catalogue lists: each one's name and when-to-load line
    # rides every prompt in that unit. Zero lists none.
    learned_per_unit: int = Field(default=8, ge=0, le=64)
    # How many achieved deeds, from distinct passes, ground a learned skill without a member's
    # teaching; one deed suffices with it.
    learned_min_deeds: int = Field(default=3, ge=1, le=20)


class MemoryIndexConfig(BaseModel):
    """Graph retrieval can run without vectors. Verify the embedder's model file
    before stamping its fingerprint on vectors."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    refresh_seconds: float = Field(default=60.0, gt=0)
    embed: bool = False
    embedder_url: str = "http://embedder:8080"
    embedder_model: str = "Qwen3-VL-Embedding-2B.Q4_K_M.gguf@7812c91cd1e0"
    embed_batch: int = Field(default=64, ge=1, le=1000)
    #: Match a claim on its title and value too, and rank that before a mention in its note.
    search_titles: bool = False



class StandingConfig(BaseModel):
    """Standing store budget, and the model route the eval harness reads."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    store_timeout_seconds: float = Field(
        default=DEFAULT_STANDING_STORE_TIMEOUT_SECONDS, gt=0)
    model: str = ""


class RetentionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    horizon_days: dict[str, Annotated[int, Field(strict=True, ge=1)]] = Field(default_factory=dict)

    @field_validator("horizon_days")
    @classmethod
    def _known_sources(cls, values: dict[str, int]) -> dict[str, int]:
        from nora.memory import ITEM_SOURCES, PROTECTED_ITEM_SOURCES

        allowed = {*ITEM_SOURCES, "source_health"} - {*PROTECTED_ITEM_SOURCES, "presence_fixes"}
        if unsupported := values.keys() - allowed:
            raise ValueError(f"unsupported retention sources: {', '.join(sorted(unsupported))}")
        return values


class MemoryConfig(BaseModel):
    """The memory index and retention settings."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    index: MemoryIndexConfig = MemoryIndexConfig()
    retention: RetentionConfig = RetentionConfig()


class LessonsConfig(BaseModel):
    """`[lessons]`: the lesson settings the graph's lesson check reads.

    **Off by default, and off is the safe reading.** The old key `render` is refused at
    load: tag and fire turns read the graph's lessons."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    #: The lesson check uses low effort by default to judge against the law.
    check_reasoning_effort: str = ""
    #: Its wall clock and output ceiling. The answer is one JSON object with a sentence in it; 2048
    #: leaves a reasoning model room before it answers.
    check_timeout_seconds: float = Field(default=60.0, gt=0)
    check_max_tokens: int = Field(default=2048, ge=128)


class JudgeConfig(BaseModel):
    """Independent judge for lesson checks and grading. Evals use `[evals] judge_model`."""

    model_config = ConfigDict(extra="forbid")
    model: str = ""  # An empty value falls back to [llm] model.



class DoctrineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dir: Path
    reload: Literal["mtime", "startup"]
    strict: bool
    # BCP 47 tag for deployment language, shared across prompts.
    language_hint: str
    canary: str

    @cached_property
    def display_name(self) -> str:
        from nora.doctrine.loader import identity_name

        return identity_name(self.dir)

    @model_validator(mode="after")
    def _resolve_paths(self, info: ValidationInfo) -> DoctrineConfig:
        _resolve_context_field(self, "dir", info)
        return self


# Cognition sessions span tasks and need larger round, token and time budgets than a tag.
COGNITION_TURNS = 200
COGNITION_TOTAL_TOKENS = 10_240_000
COGNITION_OUTPUT_TOKENS = 120_000
COGNITION_TIMEOUT_SECONDS = 3600.0
# A review grades one page of due rows, so it stops well before a wake would.
REVIEW_TURNS = 40
REVIEW_TOTAL_TOKENS = 2_048_000
REVIEW_OUTPUT_TOKENS = 24_000
REVIEW_TIMEOUT_SECONDS = 900.0


class DreamBudgetConfig(BaseModel):
    """Configuration defaults for the Dreamer model budget."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    turns: int = Field(default=6, ge=1)
    total_tokens: int = Field(default=40_000, ge=1)
    output_tokens: int = Field(default=4_000, ge=1)
    timeout_seconds: float = Field(default=120.0, gt=0)
    # Legacy call ceilings remain readable. Cognition rejects all three.
    max_memory_calls: int = Field(default=2, ge=1)

    tool_calls: dict[str, int] = Field(default_factory=dict)

    max_tool_calls: int | None = Field(default=None, ge=1)

    @field_validator("tool_calls")
    @classmethod
    def _positive_tool_calls(cls, value: dict[str, int]) -> dict[str, int]:
        for name, ceiling in value.items():
            if ceiling < 1:
                raise ValueError(
                    f"tool_calls[{name!r}] = {ceiling} — a ceiling below 1 is a "
                    "tool the adaptor holds and may never call; drop it from "
                    "the adaptor's subset instead, where it is visible"
                )
        return value


class DreamerConfig(BaseModel):
    """Dreamer model, instruction corpus and budgets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dir: Path = Path("nora/prompts/reflection")
    reload: Literal["mtime", "startup"] = "mtime"
    strict: bool = True
    # Empty = `[llm].model`. Never read directly — `Config.dreamer_model()` is the only resolver.
    model: str = ""
    # 0 inherits the main per-call ceiling, not budgets.output_tokens; binding raises
    # PartialReplyError.
    max_tokens: int = Field(default=0, ge=0)
    # Empty inherits the main model's reasoning effort. Typed so a typo fails at boot, not
    # as a provider 400. Reasoning is billed as completion: at "low" it can fill the
    # ceiling and return an empty list where "none" does not.
    reasoning_effort: Literal[
        "", "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] = ""
    budgets: dict[str, DreamBudgetConfig] = Field(default_factory=dict)

    def budget_for(self, adaptor: str) -> DreamBudgetConfig:
        """Return a bounded fallback even for an adaptor without an explicit budget."""
        if adaptor == "cognition" and adaptor not in self.budgets:
            # Override generic adaptor defaults: sessions bound rounds, tokens, time.
            return DreamBudgetConfig(
                turns=COGNITION_TURNS, total_tokens=COGNITION_TOTAL_TOKENS,
                output_tokens=COGNITION_OUTPUT_TOKENS,
                timeout_seconds=COGNITION_TIMEOUT_SECONDS,
            )
        if adaptor == "review" and adaptor not in self.budgets:
            return DreamBudgetConfig(
                turns=REVIEW_TURNS, total_tokens=REVIEW_TOTAL_TOKENS,
                output_tokens=REVIEW_OUTPUT_TOKENS, timeout_seconds=REVIEW_TIMEOUT_SECONDS,
            )
        return self.budgets.get(adaptor, DreamBudgetConfig())


class ClaimReviserConfig(BaseModel):
    """The upkeep that gives stored claims the title, summary and attribute they lack."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    #: Between two model calls, each about at most ten claims.
    pause_seconds: float = Field(default=60.0, gt=0)
    max_tokens: int = Field(default=20000, ge=1000)


def _is_a_zone(name: str) -> bool:
    """Whether the tz database has it; a folder of zones, such as `America`, is none."""
    try:
        ZoneInfo(name)
    except (LookupError, ValueError, OSError):
        return False
    return True


def _zone_of_the_process() -> str:
    """What `TZ` names, else Hong Kong: the one fallback for a zone that nobody set."""
    name = os.environ.get("TZ", "").lstrip(":")
    return name if _is_a_zone(name) else "Asia/Hong_Kong"


class CognitionConfig(BaseModel):
    """Graph wake and review settings. Wake enablement follows the Dreamer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tick_seconds: float = Field(default=30.0, gt=0)
    quiet_seconds: float = Field(default=1800.0, ge=0, le=604_800)  # a week
    cue_quiet_seconds: float = Field(default=120.0, ge=0)
    batch_max: int = Field(default=80, ge=1)
    batch_min: int = Field(default=10, ge=1)
    max_age_seconds: float = Field(default=3600.0, gt=0)
    sweep_seconds: float = Field(default=86_400.0, gt=0)
    cooldown_seconds: float = Field(default=300.0, ge=0)
    wake: WakeConfig = Field(default_factory=WakeConfig)
    reviser: ClaimReviserConfig = Field(default_factory=ClaimReviserConfig)
    max_concurrent_sessions: int = Field(default=2, ge=1)
    #: The zone she lives in. `[analytics] tz_name` follows it where that is empty.
    timezone: str = Field(default_factory=_zone_of_the_process)
    store_timeout_seconds: float = Field(default=5.0, gt=0)
    intention_events: bool = False  # An intention may say when and where it takes place.
    # The pass timeout must expire before this deadline. An expired wake releases its
    # unit and returns its stimuli to pending.
    session_timeout_seconds: float = Field(default=3900.0, gt=0)
    # Double the delay on consecutive failures up to the cap. A closed session resets backoff.
    backoff_max_seconds: float = Field(default=21600.0, gt=0)
    # Prompt budget for Record rows; the oldest messages drop first.
    record_chars: int = Field(default=40000, ge=500)

    @property
    def zone(self) -> ZoneInfo:
        """Her zone, as composition hands it on."""
        return ZoneInfo(self.timezone)

    @field_validator("timezone")
    @classmethod
    def _zone_exists(cls, value: str) -> str:
        if not _is_a_zone(value):
            raise ValueError(f"unknown timezone {value!r}")
        return value


class SubagentConfig(BaseModel):
    """Background worker for one objective and one deferred report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    # Keep reasoning effort low to leave tokens for the worker's task.
    reasoning_effort: Literal[
        "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] = "low"


class AssessConfig(BaseModel):
    """Nightly data quality checks and model-based assessment."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Off refuses `nora assess run-nightly`; it never skips a read silently.
    mode: Literal["off", "on"] = "off"


class LineageConfig(BaseModel):
    """Prefill lineage mode. Shadow measures withholding while serving the block.
    On withholds failed blocks. Graph reads apply scope in every mode."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["off", "shadow", "on"] = "off"
