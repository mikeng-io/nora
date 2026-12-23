"""`[cards]`: whether Nora may put a card beside her words in the portal, where the public API
serves it (docs/design/web/cards.md)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class CardsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False


def check_cards(cards: CardsConfig, *, public_api: bool) -> None:
    """Refuse cards nobody could see: the public API alone serves them."""
    if cards.enabled and not public_api:
        raise ValueError("[cards] enabled needs [api.public] enabled: nobody could see a card")
