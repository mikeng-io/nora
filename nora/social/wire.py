import logging
import os
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from nora.domain.ports import SocialProvider
from nora.social.adapters.tools import build as _build

"""Compose this area's tool adapters from shared dependencies."""

log = logging.getLogger("nora.social.wire")


def tool_specs(deps):
    return _build(deps)


@dataclass(frozen=True)
class ClientsWiring:
    social_client: Any
    social_subjects: Any
    social_actions: Any = None


def clients(
    allowlist, cfg, persons, *, zone: ZoneInfo, act_envelope=None, recorded_items=None,
    metrics=None, clock=None, access=None,
) -> ClientsWiring:
    # Share one router across social tools so the registry need not distinguish independently wired
    # backends.
    social_client: SocialProvider | None = None
    opencli_client = None
    if cfg.social.enabled:
        from nora.infra.social import OpenCliBridgeClient

        accounts = cfg.social.accounts
        opencli_client = OpenCliBridgeClient(
            bridge_url=accounts.bridge_url if accounts.enabled else cfg.social.bridge_url,
            credential=(
                cfg.credentials.get(accounts.credential_env, "") if accounts.enabled else ""),
            timeout_seconds=cfg.social.timeout_seconds,
            content_max_chars=cfg.social.content_max_chars,
        )
    # Route supported Instagram story, profile, pasted post or reel, and search reads through the
    # Instagram backend.
    instagram_social = None
    social_subjects = None
    if cfg.social.instagram.enabled:
        from nora.infra.social import (
            InstagramSocialClient,
            ManagedSubjectIndex,
            PersonsSubjectIndex,
        )

        instagram_social = InstagramSocialClient(
            base_url=cfg.social.instagram.base_url, zone=zone,
            timeout_seconds=cfg.social.instagram.timeout_seconds,
            content_max_chars=cfg.social.content_max_chars,
            **({"clock": clock} if clock is not None else {}),
        )
        social_subjects = (
            PersonsSubjectIndex(persons, allowlist)
            if access is None or access.is_file_backend else ManagedSubjectIndex(access)
        )
    if opencli_client is not None or instagram_social is not None:
        from nora.infra.social import EXCEPTION_ROUTES, SocialRouter

        social_client = SocialRouter(
            default=opencli_client,
            linkedin_enabled=cfg.social.linkedin.enabled,
            exceptions=(
                dict.fromkeys(EXCEPTION_ROUTES, instagram_social)
                if instagram_social is not None
                else {}
            ),
            subjects=social_subjects,
            # A typed handle or a pasted link names a USERNAME, and the bridge's exact lookup is the
            # only thing that turns one into an igid. The same client: the lookup is a GET on the
            # same bridge.
            accounts=instagram_social,
        )
    social_actions = _build_social_actions(
        cfg=cfg,
        social_subjects=social_subjects,
        instagram_social=instagram_social,
        act_envelope=act_envelope,
        recorded_items=recorded_items,
        metrics=metrics,
        clock=clock,
        zone=zone,
    )
    return ClientsWiring(
        social_client=social_client,
        social_subjects=social_subjects,
        social_actions=social_actions,
    )


def _build_social_actions(
    *, cfg: Any, social_subjects: Any, instagram_social: Any,
    act_envelope: Any, recorded_items: Any, metrics: Any, clock: Any,
    zone: ZoneInfo,
) -> Any:
    actions_cfg = getattr(cfg.social, "actions", None)
    if actions_cfg is None or not actions_cfg.enabled:
        return None
    auth_token = os.environ.get(actions_cfg.auth_token_env, "").strip()
    signing_secret = os.environ.get(actions_cfg.signing_secret_env, "").strip().encode("utf-8")
    if not auth_token or not signing_secret:
        log.warning("social.actions enabled without auth token or signing secret env; disabled")
        return None
    tiers = frozenset(
        tier
        for tier, on in ((1, actions_cfg.tier1_enabled), (2, actions_cfg.tier2_enabled))
        if on
    )
    if not tiers:
        return None
    from nora.infra.social.action_client import InstagramSocialActionAdapter
    from nora.social.app.actions import SocialActionExecutor

    adapters: dict[str, Any] = {}
    enabled_tiers: dict[str, frozenset[int]] = {}
    if "instagram" in actions_cfg.enabled_networks:
        adapters["instagram"] = InstagramSocialActionAdapter(
            base_url=actions_cfg.write_bridge_url,
            auth_token=auth_token,
            account=actions_cfg.account,
            timeout_seconds=actions_cfg.timeout_seconds,
        )
        enabled_tiers["instagram"] = tiers
    if not adapters:
        return None
    kwargs: dict[str, Any] = {}
    if clock is not None:
        kwargs["clock"] = clock
    return SocialActionExecutor(
        adapters=adapters,
        subjects=social_subjects,
        accounts=instagram_social,
        envelope=act_envelope,
        signing_secret=signing_secret,
        zone=zone,
        enabled_tiers=enabled_tiers,
        token_ttl_seconds=actions_cfg.token_ttl_seconds,
        proactive_like_enabled=actions_cfg.proactive_like_enabled,
        proactive_like_daily_budget=actions_cfg.proactive_like_daily_budget,
        # An empty list stays empty, and empty denies everybody.
        permitted_rooms=frozenset(actions_cfg.permitted_rooms),
        permitted_callers=frozenset(actions_cfg.permitted_callers),
        recorded_items=recorded_items,
        metrics=metrics,
        **kwargs,
    )
