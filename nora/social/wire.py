from dataclasses import dataclass
from typing import Any

from nora.domain.ports import SocialProvider
from nora.social.adapters.tools import build as _build

"""Compose this area's tool adapters from shared dependencies."""


def tool_specs(deps):
    return _build(deps)


@dataclass(frozen=True)
class ClientsWiring:
    social_client: Any
    social_subjects: Any


def clients(allowlist, cfg, persons) -> ClientsWiring:
    # Share one router across social tools so the registry need not distinguish independently wired
    # backends.
    social_client: SocialProvider | None = None
    opencli_client = None
    if cfg.social.enabled:
        from nora.infra.social import OpenCliBridgeClient

        opencli_client = OpenCliBridgeClient(
            bridge_url=cfg.social.bridge_url,
            timeout_seconds=cfg.social.timeout_seconds,
            content_max_chars=cfg.social.content_max_chars,
        )
    # Route supported Instagram story, profile, pasted post or reel, and search reads through the
    # Instagram backend.
    instagram_social = None
    social_subjects = None
    if cfg.social.instagram.enabled:
        from nora.infra.social import InstagramSocialClient, PersonsSubjectIndex

        instagram_social = InstagramSocialClient(
            base_url=cfg.social.instagram.base_url,
            timeout_seconds=cfg.social.instagram.timeout_seconds,
            content_max_chars=cfg.social.content_max_chars,
        )
        social_subjects = PersonsSubjectIndex(persons, allowlist)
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
    return ClientsWiring(social_client=social_client, social_subjects=social_subjects)
