"""Fail-closed configuration for Tier 1 (`social_engage`) and Tier 2 (`social_relation`) acts."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator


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


__all__ = ["SocialActionsConfig"]
