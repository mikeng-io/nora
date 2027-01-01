"""Which outside services this Nora uses or could use, told from her settings alone, so that the
public door and the main process name them alike."""

from __future__ import annotations

from typing import TYPE_CHECKING

from nora.agent import no_model
from nora.config.models import BEDROCK, ModelRoute
from nora.domain.connections import KnownService, Way, model_service

if TYPE_CHECKING:
    from nora.config import Config

KEY, BOT_TOKEN = "key", "token"
TAVILY, EXA, GOOGLE_MAPS = "tavily", "exa", "google_maps"
TELEGRAM, DISCORD, WHATSAPP = "telegram", "discord", "whatsapp"
_CHATS: tuple[tuple[str, str, Way, tuple[str, ...]], ...] = (
    (TELEGRAM, "Telegram", "paste", (BOT_TOKEN,)), (DISCORD, "Discord", "paste", (BOT_TOKEN,)),
    (WHATSAPP, "WhatsApp", "scan", ()), ("signal", "Signal", "scan", ()),
    ("instagram", "Instagram", "host", ()))


def known_services(cfg: Config) -> tuple[KnownService, ...]:
    """Each once, in the order they are shown."""
    here = cfg.custody.on
    # A bridge has to be there and registered to ask for it, and takes no second one beside a
    # webhook's.
    asking = {service.connection for service in cfg.api.services.values()}
    taken = {TELEGRAM: here and TELEGRAM in asking and not cfg.platforms.telegram.webhook,
             DISCORD: here and DISCORD in asking and cfg.platforms.discord.mode == "bridge"}
    chats = tuple(
        KnownService(name, "chat", called, way, asks, part=f"platform.{name}",
                     enabled=(on := getattr(cfg.platforms, name).enabled),
                     connects=taken.get(name, False) and on,
                     relinks=name == WHATSAPP and on)
        for name, called, way, asks in _CHATS)
    search, maps = cfg.search, _maps_keys(cfg)
    searches = {search.provider, *search.fetch_order} if search.enabled else set()
    hosted = tuple(
        KnownService(name, "search", called, "paste", (KEY,), host_keys=(env,),
                     enabled=name in searches, connects=here)
        for name, called, env in (
            (TAVILY, "Tavily", search.tavily.api_key_env), (EXA, "Exa", search.exa.api_key_env)))
    return (
        *chats, *_models(cfg), *hosted,
        KnownService(GOOGLE_MAPS, "maps", "Google Maps", "paste", (KEY,), host_keys=maps,
                     enabled=bool(maps), connects=here and bool(maps)),
        KnownService("life360", "positions", "Life360", "sign_in", part="positions",
                     enabled=cfg.presence.enabled),
    )


def _maps_keys(cfg: Config) -> tuple[str, ...]:
    """The variables of the parts that ask Google Maps."""
    presence = cfg.presence
    asked = (cfg.route.api_key_env if cfg.route.enabled else "",
             presence.geocode_api_key_env if presence.geocode_provider == "google" else "")
    return tuple(dict.fromkeys(name for name in asked if name))


def answering_provider(cfg: Config) -> str:
    """The provider of the model that answers people, by its name; empty for the plain one."""
    return cfg.model_routes.get("tag", ModelRoute()).provider or cfg.llm.provider


def _models(cfg: Config) -> tuple[KnownService, ...]:
    """Those her settings send a call to, the one that answers people first, then the others."""
    describers = (cfg.media.describer_for(m) for m in ("image", "video", "audio"))
    answers = answering_provider(cfg)
    used = {name or cfg.llm.provider: None for name in (
        answers, cfg.llm.provider, *(route.provider for route in cfg.model_routes.values()),
        *(d.provider for d in describers if d is not None and d.enabled))}
    found = []
    # The others can be given a key before one of her jobs is sent there.
    known = cfg.known_providers
    for name in (*used, *(name for name in known if name not in used)):
        endpoint = known[name] if name else None
        if endpoint is not None and endpoint.api == BEDROCK:
            continue  # it signs in through AWS and holds no key
        env, url = ((cfg.llm.api_key_env, cfg.llm.base_url) if endpoint is None
                    else (endpoint.api_key_env, endpoint.base_url))
        if not (name or url):
            continue  # no provider was chosen yet, and the file names no address
        found.append(KnownService(
            # The plain one has no name, and the host of its address can be one inside.
            model_service(name), "models", name or "models", "paste", (KEY,),
            part="model" if name == answers else None, host_keys=(env,),
            enabled=name in used, connects=cfg.custody.on and bool(url)))
    return tuple(found)


def tried_model(cfg: Config, service: str) -> tuple[str, str | None]:
    """The address of a model provider, and a model that is asked for there, if any is yet."""
    for purpose in ("tag", *cfg.model_routes):
        provider = cfg.model_routes.get(purpose, ModelRoute()).provider or cfg.llm.provider
        if model_service(provider) == service:
            address, _, model = cfg.endpoint(purpose)
            if address != no_model.ADDRESS:
                return address, model
            # Nobody gave her a model yet, and the key comes first.
            return cfg.providers[provider].base_url if provider else cfg.llm.base_url, None
    for modality in ("image", "video", "audio"):
        describer = cfg.media.describer_for(modality)
        if describer is not None and model_service(describer.provider) == service:
            return cfg.providers[describer.provider].base_url, describer.model
    return next(p.base_url for name, p in cfg.known_providers.items()
                if model_service(name) == service), None
