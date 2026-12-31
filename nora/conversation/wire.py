import logging
from dataclasses import dataclass
from typing import Any

from nora.agent.relay import UNSENT, Relay
from nora.app.composition_helpers import _reasoning_effort
from nora.app.fire import relay_occasion
from nora.app.raw_clients import _AgentCompletionClient
from nora.conversation.adapters.drafts_store import SqlDrafts
from nora.conversation.adapters.tools import build as _build
from nora.domain.quote_window import QuoteWindow

"""Compose this area's tool adapters from shared dependencies."""


def tool_specs(deps):
    return _build(deps)


log = logging.getLogger("nora.app.composition")


@dataclass(frozen=True)
class QuoteWiring:
    quote_window: Any


def quote(record_store, cfg, metrics) -> QuoteWiring:
    # Share one resolver between tag and fire so both can extend the transcript to resolve quotes.
    quote_window = QuoteWindow(
        record_store=record_store,
        metrics=metrics,
        quote_margin=cfg.store.quote_margin,
        quote_window_multiplier=cfg.store.quote_window_multiplier,
    )
    return QuoteWiring(quote_window=quote_window)


@dataclass(frozen=True)
class ReactionsWiring:
    giphy_client: Any
    reaction_picker: Any


def reactions(cfg, content_checks, doctrine_store, metrics) -> ReactionsWiring:
    giphy_client = None
    if giphy_key := cfg.credentials.get("GIPHY_API_KEY"):
        from nora.infra.giphy import GiphyClient

        giphy_client = GiphyClient(api_key=giphy_key, base_url=cfg.tool_origins.giphy_url)
    reaction_picker = None
    if cfg.reaction.enabled and giphy_client is not None:
        from nora.agent.reaction import ReactionPicker
        from nora.config.models import provider_for

        provider = provider_for(cfg, "reaction")
        reaction_picker = ReactionPicker(
            client=_AgentCompletionClient(
                base_url=cfg.endpoint("reaction")[0],
                api_key=cfg.endpoint("reaction")[1],
                max_tokens=cfg.reaction.max_tokens,
                temperature=0.3,
                model=cfg.endpoint("reaction", cfg.reaction.model or cfg.llm.model)[2],
                timeout_seconds=cfg.reaction.timeout_seconds,
                reasoning_effort=_reasoning_effort(
                    cfg.reaction.reasoning_effort or cfg.llm.reasoning_effort,
                    source="[reaction] reasoning_effort",
                ),
                agent_name="reaction",
                default_headers=provider.headers if provider else None,
                session_header=provider.session_header if provider else "",
            ),
            prompts=doctrine_store,
            gifs=giphy_client,
            metrics=metrics,
            timeout_seconds=cfg.reaction.timeout_seconds,
            content_checks=content_checks,
        )
    return ReactionsWiring(giphy_client=giphy_client, reaction_picker=reaction_picker)


@dataclass(frozen=True)
class RelayWiring:
    relay: Any


async def relay(
    access, allowlist, cfg, content_checks, engine, metrics, presence_reader, slots, fire_path,
    sending,
) -> RelayWiring:
    # Relay through a destination fire turn so the message follows the normal links and is audited
    # where it lands. The fire path dependency is circular.
    async def _relay_speak(occasion: Any) -> str:
        fp = fire_path()
        if fp is None:
            # Every occasion needs a fire path, and this deployment has none
            # (compute off). `room_send` turns this into an honest «I couldn't».
            log.warning("relay asked to speak with no fire path wired")
            return UNSENT
        return await fp.speak(occasion)

    relay = Relay(
        policy=allowlist,
        access=access,
        sending=sending,
        speak=_relay_speak,
        slots=slots,
        occasion_for=relay_occasion,
        metrics=metrics,
        # The SAME reader `<presence>` renders from,
        # so «Discord is down» in the block and `room_send` refusing into Discord
        # are one read of one mapping, never two opinions.
        transport=presence_reader.state,
        content_checks=content_checks,
        drafts=SqlDrafts(engine) if cfg.cards.enabled else None,
    )
    return RelayWiring(relay=relay)
