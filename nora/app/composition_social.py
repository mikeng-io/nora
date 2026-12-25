from __future__ import annotations

import functools
import importlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

from nora.app.composition_readers import (
    social_person_units,
    social_unit_rooms,
)
from nora.app.composition_recognition import RecognitionWiring, recognition
from nora.app.own_comment import OwnComments
from nora.app.public_turn import PublicTurn
from nora.app.social_expiry import StoryMediaExpiry
from nora.app.social_perception import SocialPerception
from nora.app.social_poller import SocialPoller
from nora.app.summons_inbox import SummonsInbox
from nora.domain.live import LiveMapping
from nora.infra.social.summons_client import InstagramSummonsClient
from nora.infra.sql.social_choice_store import social_store
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.platform.instagram.media import InstagramMediaSource

"""Social runtime wiring steps: inbox, summons, poller."""


log = logging.getLogger("nora.app.composition")


@dataclass(frozen=True)
class InboxWiring:
    summons_inbox: Any
    summons_wired: Any


def inbox(cfg: Any, metrics: Any)-> InboxWiring:

    # The public Instagram summons' intake: the Instagram adapter hands every `summons` SSE
    # event here. ALWAYS built, so a card that arrives while the summons is off is counted
    # `disabled` rather than silently absent; `enabled` only under BOTH `[social.instagram]…
    summons_wired = bool(cfg.social.instagram.enabled and cfg.social.instagram.summons.enabled)
    summons_inbox = SummonsInbox(enabled=summons_wired, metrics=metrics)
    return InboxWiring(summons_inbox=summons_inbox, summons_wired=summons_wired)


@dataclass(frozen=True)
class SummonsWiring:
    #: Writes a comment of Nora's own; None unless that is switched on.
    own_comments: OwnComments | None = None


def summons(
    background: Any, cfg: Any, clock: Any, content_checks: Any,
    doctrine_store: Any, engine: Any, limits: Any, metrics: Any,
    persons: Any, registry: Any, social_subjects: Any, summons_inbox: Any,
    summons_runner: Any, summons_wired: Any, tier: Any, tool_registry: Any,
) -> SummonsWiring:

    own_comments = _own_comments(
        cfg, clock, content_checks, doctrine_store, limits, metrics, persons, summons_runner,
        tier, tool_registry)
    # The public Instagram summons consumer, gated on BOTH `[social.instagram] enabled` and
    # its own `summons.enabled` (the config refuses the second without the first) — the same
    # `summons_wired` that enabled the inbox above, so a queued card always has a consumer.…
    if summons_wired and summons_runner is not None and social_subjects is not None:
        from nora.app.summons import SummonsOccasion
        from nora.app.summons_consumer import SummonsConsumer
        from nora.infra.sql.summons import SqlSummonsLedger

        summons_cfg = cfg.social.instagram.summons
        summons_client = InstagramSummonsClient(
            base_url=cfg.social.instagram.base_url,
            timeout_seconds=cfg.social.instagram.timeout_seconds,
        )
        summons_ledger = SqlSummonsLedger(engine)
        summons_consumer = SummonsConsumer(
            inbox=summons_inbox,
            occasion=SummonsOccasion(
                client=summons_client,
                ledger=summons_ledger,
                summoners=social_subjects,
                persons=persons,
                doctrine_store=doctrine_store,
                registry=tool_registry,
                runner=summons_runner,
                metrics=metrics,
                canary=cfg.doctrine.canary,
                handle=summons_cfg.handle,
                mode=summons_cfg.mode,
                max_age=timedelta(minutes=summons_cfg.max_age_minutes),
                limits=limits,
                timeout_seconds=tier.timeout_seconds,
                clock=clock,
                content_checks=content_checks,
            ),
            ledger=summons_ledger,
            metrics=metrics,
            clock=clock,
        )
        background.loop(summons_consumer.run())
        log.info("instagram summons consumer wired (mode=%s)", summons_cfg.mode)
        if "instagram" not in registry:
            # The cards arrive on the MESSAGING adapter's SSE stream, so a
            # summons needs `[platforms.instagram]` too. Said loudly rather
            # than refused at load: the consumer idles harmlessly without it.
            log.error(
                "[social.instagram.summons] is enabled but [platforms.instagram] "
                "is not: summons cards arrive on the Instagram adapter's event "
                "stream, so no summons will ever be received",
            )
    return SummonsWiring(own_comments=own_comments)


def _own_comments(
    cfg: Any, clock: Any, content_checks: Any, doctrine_store: Any, limits: Any, metrics: Any,
    persons: Any, runner: Any, tier: Any, tool_registry: Any,
) -> OwnComments | None:
    if not (cfg.social.actions.enabled and cfg.social.actions.proactive_comment_enabled):
        return None
    return OwnComments(
        client=InstagramSummonsClient(
            base_url=cfg.social.instagram.base_url,
            timeout_seconds=cfg.social.instagram.timeout_seconds),
        turn=PublicTurn(
            persons=persons, doctrine_store=doctrine_store, registry=tool_registry, runner=runner,
            metrics=metrics, canary=cfg.doctrine.canary, limits=limits,
            timeout_seconds=tier.timeout_seconds, clock=clock, content_checks=content_checks),
        handle=cfg.social.instagram.summons.handle, clock=clock,
    )


@dataclass(frozen=True)
class PollerWiring:
    social_perception: Any
    social_poller: Any
    recognition_loop: Any = None


def _units_of(allowlist: Any, access: Any) -> Callable[[str], Awaitable[tuple[str, ...]]]:
    """The units a person belongs to: their membership, or the rooms the file lists them in."""
    if access is not None and not access.is_file_backend:
        member_units: Callable[[str], Awaitable[tuple[str, ...]]] = access.member_units
        return member_units

    async def listed(person: str) -> tuple[str, ...]:
        return social_person_units(allowlist).get(person, ())

    return listed


def poller(
    allowlist: Any, blobs: Any, cfg: Any, comprehension: Any,
    engine: Any, media_objects: Any, metrics: Any,
    persons: Any, social_subjects: Any, access: Any = None, admission: Any = None,
) -> PollerWiring:

    # The social stream's poller (docs/design/cognition/loop.md): built here,
    # started by `nora/__main__.py`, because the eval subject composes this graph too and
    # must not read members' accounts through the deployment's login. `[social.poll]…
    social_poller: SocialPoller | None = None
    social_perception: SocialPerception | None = None
    recognised = RecognitionWiring()
    if cfg.social.poll.enabled and social_subjects is not None:
        from nora.infra.social.instagram_source import InstagramSocialSource
        from nora.infra.social.subjects import instagram_roster

        # ONE store for the poller and every reader, holding who opted out:
        # the read-side exclusion lives in the store's reads (§2).
        store = social_store(
            engine, persons, None if access is None else access.live_social_off, metrics=metrics,
            registration=engine.get_execution_options().get("item_registration"),
        )
        units_of = _units_of(allowlist, access)
        social_poller = SocialPoller(
            source=InstagramSocialSource(
                base_url=cfg.social.instagram.base_url,
                timeout_seconds=cfg.social.instagram.timeout_seconds,
            ),
            store=store,
            health=SqlSourceHealthLog(engine),
            roster=functools.partial(instagram_roster, social_subjects),
            settings=cfg.social.poll,
            metrics=metrics,
            units_of=units_of,
            rooms=LiveMapping(lambda: social_unit_rooms(allowlist)),
            timezone=cfg.cognition.timezone,
            # Its own source in every platform mode, because a post's file is at a public
            # address and a bridge holds only what a direct message brought.
            media=InstagramMediaSource(
                timeout_seconds=cfg.media.timeout_seconds, max_bytes=cfg.media.max_bytes,
            ) if blobs is not None else None,
            blobs=blobs,
            media_objects=media_objects,
            event_today=importlib.import_module("nora.memory").wire.EventsToday(
                engine, cfg.cognition.timezone),
        )
        recognised = recognition(cfg, engine, access, persons, blobs, metrics, admission)
        # Perception needs `[media] comprehension` (`comprehension` is None
        # without it, and then items stay unperceived).
        social_perception = SocialPerception(
            store=store,
            media_objects=media_objects,
            comprehension=comprehension,
            units_of=units_of,
            daily_cap=cfg.social.poll.perception_daily_cap,
            tz=ZoneInfo(cfg.cognition.timezone),
            chunk_seconds=cfg.media.describe.video.chunk_seconds,
            chunk_max=cfg.media.describe.video.chunk_max,
            tick_seconds=cfg.social.poll.tick_seconds,
            metrics=metrics,
            naming=recognised.naming,
        )
        log.info("social poller wired (instagram)")
    return PollerWiring(social_perception=social_perception, social_poller=social_poller,
                        recognition_loop=recognised.loop)


@dataclass(frozen=True)
class ExpiryWiring:
    story_expiry: Any


def expiry(blobs: Any, cfg: Any, engine: Any, metrics: Any)-> ExpiryWiring:

    # The bound is on bytes the poller already kept, so it holds while the
    # poller is off; it reads every person's frames, opted out or not.
    story_expiry = (
        StoryMediaExpiry(
            store=SqlSocialStreamStore(
                engine, registration=engine.get_execution_options().get("item_registration"),
            ),
            blobs=blobs,
            keep_days=cfg.social.story_media_keep_days,
            max_days=cfg.social.story_media_keep_max_days,
            tick_seconds=cfg.social.poll.tick_seconds,
            metrics=metrics,
            # ponytail: graph_search keys caption/alt text by (graph_id, unit),
            # so it holds no per-medium embedding state and cannot settle a frame early;
            # frames wait for story_media_keep_max_days, which expiry supports and counts.
        )
        if blobs is not None and cfg.social.story_expiry_enabled
        else None
    )
    return ExpiryWiring(story_expiry=story_expiry)
