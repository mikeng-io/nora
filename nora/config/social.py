"""Social network reading, polling, accounts sandbox, and write-action configuration models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

from nora.config.common import settings_unread


class LinkedInSocialConfig(BaseModel):
    """LinkedIn reads through the host's OpenCLI session. Off by default because it reads
    a logged-in account's view: use a dedicated account with profile viewing private."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False


class AccountsSandboxConfig(BaseModel):
    """Read X and LinkedIn through the social bridge a release runs, on the accounts sandbox
    (docs/design/social/accounts.md). Off: `[social] bridge_url` names the bridge on the host."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    bridge_url: str = "http://social-bridge:19826"
    credential_env: str = "SOCIAL_BRIDGE_CREDENTIAL"  # what the bridge knows Nora by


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
    # Off by default; when enabled, restricted strictly to `like` on listed members' recorded items.
    proactive_like_enabled: bool = False
    proactive_like_daily_budget: int = Field(default=5, ge=0, le=50)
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
        return self


class InstagramSummonsConfig(BaseModel):
    """Enable consumption and live posting separately. Dry runs stage replies. Live
    posting also needs bridge permission."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    mode: Literal["dry_run", "live"] = "dry_run"
    # Only backlog brake: a card replayed later than this is recorded stale, never answered.
    max_age_minutes: float = Field(default=60.0, gt=0)
    handle: str = "noraexample"


class InstagramSocialConfig(BaseModel):
    """Instagram profile, story and account reads share the bridge session with
    independently enabled messaging."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    base_url: str = "http://instagram-bridge:18082"
    # Comfortably under the tool's own budget and well over a reel read: the bridge
    # does a cheap `latest_reel_media` probe and then at most one `FetchReel`,
    # neither of which drives a browser, so nothing here needs the OpenCLI path's 90s.
    timeout_seconds: float = Field(default=30.0, gt=0)
    summons: InstagramSummonsConfig = Field(default_factory=InstagramSummonsConfig)

    @model_validator(mode="after")
    def _summons_needs_the_instagram_backend(self) -> InstagramSocialConfig:
        if self.summons.enabled and not self.enabled:
            raise ValueError(
                "[social.instagram.summons] enabled needs [social.instagram] "
                "enabled: a summons is read and answered over the same bridge"
            )
        return self


class SocialPollConfig(BaseModel):
    """Poll member accounts for new social content before fetching details."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Off: it reads through her messaging login, so a checkpoint costs her Instagram presence.
    enabled: bool = False
    tick_seconds: float = Field(default=600.0, gt=0)
    floor_minutes: float = Field(default=30.0, gt=0)
    activity_multiplier: float = Field(default=3.0, ge=1)
    ceiling_hours: float = Field(default=6.0, gt=0)
    hourly_budget: int = Field(default=60, ge=1)
    back_off_start_minutes: float = Field(default=15.0, gt=0)
    back_off_max_hours: float = Field(default=6.0, gt=0)
    jitter_seconds: float = Field(default=10.0, ge=0)
    # 0 turns that stage off, here and in the page and recount knobs below.
    perception_daily_cap: int = Field(default=200, ge=0)
    backfill_full_history: bool = False
    backfill_max_days: float = Field(default=90.0, gt=0)
    backfill_max_items: int = Field(default=50, ge=0)
    backfill_pages_per_tick: int = Field(default=2, ge=0)
    relist_pages_per_tick: int = Field(default=2, ge=0)
    recount_interval_hours: float = Field(default=24.0, ge=0)

    @model_validator(mode="after")
    def _bounds_are_ordered(self) -> SocialPollConfig:
        if self.floor_minutes > self.ceiling_hours * 60:
            raise ValueError(
                "[social.poll] floor_minutes must not exceed ceiling_hours: no member "
                "could be probed by the ceiling"
            )
        if self.back_off_start_minutes > self.back_off_max_hours * 60:
            raise ValueError(
                "[social.poll] back_off_start_minutes must not exceed back_off_max_hours"
            )
        return self


class SocialConfig(BaseModel):
    """Read-only social providers backed by host or bridge sessions. The bridge enforces
    its own read-only allowlist before spawning any opencli subprocess."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    bridge_url: str = "http://127.0.0.1:19826"
    # Must exceed the bridge's subprocess timeout (~75 s, over OpenCLI's 60 s browser timeout).
    timeout_seconds: float = Field(default=90.0, gt=0)
    content_max_chars: int = Field(default=4000, ge=1)
    # Off: expiry deletes story bytes for good. Post and reel bytes are never deleted.
    story_expiry_enabled: bool = False
    story_media_keep_days: int = Field(default=7, ge=0)
    story_media_keep_max_days: int = Field(default=30, ge=1)
    instagram: InstagramSocialConfig = Field(default_factory=InstagramSocialConfig)
    linkedin: LinkedInSocialConfig = Field(default_factory=LinkedInSocialConfig)
    accounts: AccountsSandboxConfig = Field(default_factory=AccountsSandboxConfig)
    poll: SocialPollConfig = Field(default_factory=SocialPollConfig)
    actions: SocialActionsConfig = Field(default_factory=SocialActionsConfig)

    @model_validator(mode="after")
    def _what_reads_through_the_bridge_needs_it(self, info: ValidationInfo) -> SocialConfig:
        if settings_unread(info):
            return self
        for name in ("linkedin", "accounts"):
            if getattr(self, name).enabled and not self.enabled:
                raise ValueError(f"[social.{name}] enabled needs [social] enabled: LinkedIn is "
                                 "read through the same bridge as X")
        return self

    @model_validator(mode="after")
    def _the_story_bounds_are_ordered(self) -> SocialConfig:
        if self.story_media_keep_days > self.story_media_keep_max_days:
            raise ValueError(
                "[social] story_media_keep_days must not exceed story_media_keep_max_days: "
                "the hard limit is the latest a story frame's bytes are kept"
            )
        return self

    @model_validator(mode="after")
    def _the_poller_needs_the_instagram_backend(self) -> SocialConfig:
        if self.poll.enabled and not self.instagram.enabled:
            raise ValueError(
                "[social.poll] enabled needs [social.instagram] enabled: the poller "
                "reads through the same bridge"
            )
        return self
