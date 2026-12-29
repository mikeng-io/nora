"""Settings for which observed events wake reflection, and how often each source may."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from nora.domain.graph_stimuli import (
    DEFAULT_EMISSION,
    PASSIVE_SOURCES,
    PERSON_AUTHORED_SOURCES,
    EmissionDisposition,
    WakeDisposition,
)


def _parts(key: str, most: int) -> list[str]:
    parts = key.split(":")
    if len(parts) > most or not all(part and part == part.strip() for part in parts):
        shape = ":".join(("source", "platform", "event_kind")[:most])
        raise ValueError(f"{key!r} is not {shape} or a prefix of it")
    return parts


class SourceWakeRuleConfig(BaseModel):
    """One source's cadence; an unset window or batch takes the `[cognition]` value."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    disposition: WakeDisposition
    quiet_seconds: float | None = Field(default=None, ge=0)
    batch_min: int | None = Field(default=None, ge=1)
    max_age_seconds: float | None = Field(default=None, gt=0)
    sweep_seconds: float | None = Field(default=None, gt=0)
    source_cooldown_seconds: float = Field(default=0.0, ge=0)
    daily_wake_cap: int | None = Field(default=None, ge=1)


class WakeConfig(BaseModel):
    """`[cognition.wake.sources.*]` and `[cognition.wake.emission.*]`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sources: dict[str, SourceWakeRuleConfig] = Field(default_factory=dict)
    emission: dict[str, dict[str, EmissionDisposition]] = Field(default_factory=dict)

    @field_validator("sources")
    @classmethod
    def _rules_hold_for_their_source(
        cls, value: dict[str, SourceWakeRuleConfig],
    ) -> dict[str, SourceWakeRuleConfig]:
        for key, rule in value.items():
            source = _parts(key, 3)[0]
            if source == "default":
                raise ValueError("the default rule is the [cognition] values themselves")
            if source == "aggregate_crossing" and rule.disposition != "ride_along":
                raise ValueError("an aggregate crossing only rides along (DEC-279)")
            if source in PASSIVE_SOURCES and rule.disposition == "urgent_capable":
                raise ValueError(f"{key!r} is a passive feed and is never urgent")
        return value

    @model_validator(mode="after")
    def _emission_keeps_the_fixed_dispositions(self) -> WakeConfig:
        for key, kinds in self.emission.items():
            source = _parts(key, 2)[0]
            if source in PERSON_AUTHORED_SOURCES:
                raise ValueError(f"{key!r} is person-authored and always stimulates (DEC-233)")
            if source == "aggregate_crossing":
                raise ValueError("an aggregate crossing only rides along (DEC-279)")
            for kind, disposition in kinds.items():
                if disposition == "urgent":
                    raise ValueError(f"{key}.{kind}: urgency is read from structure, never set")
                if disposition == "ignore" and source in DEFAULT_EMISSION:
                    raise ValueError(
                        f"{key}.{kind}: {source} is already recorded in the graph; "
                        "use record_only",
                    )
        return self
