"""`[cards]`: whether Nora may put words to approve and choices to answer to people in the portal,
where the public API serves them (docs/design/web/cards.md)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class CardsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False


def check_cards(cards: CardsConfig, *, public_api: bool) -> None:
    """Refuse cards nobody could answer: approving one needs the public API."""
    if cards.enabled and not public_api:
        raise ValueError("[cards] enabled needs [api.public] enabled: nobody could approve a draft")
