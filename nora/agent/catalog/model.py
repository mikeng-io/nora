from __future__ import annotations

from dataclasses import dataclass

from nora.agent.link_owners import LinkInput


@dataclass(frozen=True)
class NativeTool:
    """Keep budgets and terminal status together so no tool misses either decision. Terminal
    defaults off to avoid truncating turns. Plugins share the guard budget but supply their own
    descriptions only where installed."""

    budget: int
    terminal: bool = False
    # None: no time dimension; False: the answer describes this instant and decays; True: it
    # accepts a target time.
    time_shiftable: bool | None = None
    plugin: bool = False
    # Prefer the closest available source over open web results.
    source_tier: str | None = None
    # Do not cache results whose disclosure depends on the room or person at call time.
    cacheable: bool = False
    # Background research may look but cannot act outside the turn.
    read_only: bool = False
    # Declare effects, idempotency and retry together so replay accounts for a failed call's
    # possible effects.
    side_effect_state: str = "none"
    idempotency: str = "non_idempotent"
    retry: str = "never"
    # The adapter checks each returned value against this contract before exposing it to the model.
    output_contract: str | None = None
    # Description budgets are 80 tokens for basics, 160 with a constraint and 320 with distinct
    # outcomes.
    level: int | None = None
    # Declare link parameters so tool construction can route claimed links to their owners.
    link_inputs: tuple[LinkInput, ...] = ()
    # Occasions add resident schemas to the common set when tool loading is deferred.
    hot_on: frozenset[str] = frozenset()
    outside: bool = False


SIDE_EFFECT_STATES: frozenset[str] = frozenset({"none", "confirmed", "unknown"})

IDEMPOTENCY_VALUES: frozenset[str] = frozenset({"idempotent", "non_idempotent"})

RETRY_POLICIES: frozenset[str] = frozenset({"safe", "unsafe_without_key", "never"})

TOOL_OCCASIONS: frozenset[str] = frozenset({"voice"})


def turn_occasion(*, voice: bool) -> str | None:
    """Derive the same occasion for tag and fire paths. None selects the text-turn resident set."""
    return "voice" if voice else None
