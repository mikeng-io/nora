"""Fail-closed configuration for what Nora does on a social network."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nora.domain.social_actions import ProactiveAudience


class SocialActionsConfig(BaseModel):
    """Fail-closed configuration for mutative social actions across the isolated write bridge."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    write_bridge_url: str = "http://social-write:19827"
    auth_token_env: str = "NORA_SOCIAL_WRITE_TOKEN"  # noqa: S105 - env var name, not a secret
    signing_secret_env: str = "NORA_SOCIAL_ACTION_SECRET"  # noqa: S105 - env var name, not a secret
    account: str = "primary"
    timeout_seconds: float = Field(default=30.0, gt=0)
    token_ttl_seconds: int = Field(default=60, ge=5, le=300)
    enabled_networks: tuple[str, ...] = ()
    tier1_enabled: bool = False
    tier2_enabled: bool = False
    # Whom Nora's own likes, follows and comments may reach; each verb is switched on alone.
    proactive_audience: ProactiveAudience = "members"
    proactive_like_enabled: bool = False
    proactive_like_daily_budget: int = Field(default=5, ge=0, le=50)
    proactive_follow_enabled: bool = False
    proactive_follow_daily_budget: int = Field(default=2, ge=0, le=5)
    proactive_comment_enabled: bool = False
    proactive_comment_daily_budget: int = Field(default=1, ge=0, le=5)
    # Conversation ids and person ids. An empty list permits nobody.
    permitted_rooms: tuple[str, ...] = ()
    permitted_callers: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _tiers_require_actions_enabled(self) -> SocialActionsConfig:
        if (self.tier1_enabled or self.tier2_enabled) and not self.enabled:
            raise ValueError(
                "[social.actions] tier1_enabled/tier2_enabled require enabled = true"
            )
        if self.proactive_like_enabled and not (self.enabled and self.tier1_enabled):
            raise ValueError(
                "[social.actions] proactive_like_enabled requires enabled = true "
                "and tier1_enabled = true"
            )
        if self.proactive_follow_enabled and not (self.enabled and self.tier2_enabled):
            raise ValueError(
                "[social.actions] proactive_follow_enabled requires enabled = true "
                "and tier2_enabled = true"
            )
        if self.proactive_comment_enabled and not self.enabled:
            raise ValueError(
                "[social.actions] proactive_comment_enabled requires enabled = true"
            )
        return self


class InstagramSummonsConfig(BaseModel):
    """Enable consumption and live posting separately. Dry runs stage replies. Live
    posting also needs bridge permission. Events arrive by SSE, so poll_seconds
    exists only for config compatibility."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    mode: Literal["dry_run", "live"] = "dry_run"
    poll_seconds: float | None = None  # DEPRECATED, read by nothing: see above
    # Only backlog brake: a card replayed later than this is recorded stale, never answered.
    max_age_minutes: float = Field(default=60.0, gt=0)
    handle: str = "noraexample"


def check_own_comments(
    actions: SocialActionsConfig, instagram_enabled: bool, summons: InstagramSummonsConfig,
) -> None:
    """Refuse comments of Nora's own where she cannot read the post or find what she wrote."""
    if not actions.proactive_comment_enabled:
        return
    if not instagram_enabled:
        raise ValueError(
            "[social.actions] proactive_comment_enabled needs [social.instagram] enabled: "
            "the post is read again before anything is written under it"
        )
    placeholder = InstagramSummonsConfig.model_fields["handle"].default
    if summons.handle.strip().removeprefix("@").casefold() in ("", placeholder):
        raise ValueError(
            "[social.actions] proactive_comment_enabled needs her own username in "
            "[social.instagram.summons] handle: it is how her comment on a post is found"
        )


__all__ = ["InstagramSummonsConfig", "SocialActionsConfig", "check_own_comments"]
