"""Per-invocation policy for model-facing live social reads."""

from collections import Counter
from types import MappingProxyType

# Each row is (fetch calls, search calls, cacheable).
NETWORK_READ_POLICY = MappingProxyType({
    "instagram": (4, 4, False),
    "x": (6, 4, True),
    "linkedin": (4, 2, False),
})

LIVE_SOCIAL_TOOLS = frozenset({"social_fetch", "social_search"})


def social_network(platform: str) -> str:
    """Normalize public names for the network selected by a person or handle."""
    name = platform.strip().lower()
    return {"ig": "instagram", "twitter": "x"}.get(name, name)


class LiveReadBudget:
    """Charge each admitted call before it can await the provider."""

    def __init__(self) -> None:
        self._spent: Counter[tuple[str, str]] = Counter()

    def admit(self, platform: str, tool: str) -> bool:
        key = (platform, tool)
        limit = NETWORK_READ_POLICY[platform][tool == "social_search"]
        if self._spent[key] >= limit:
            return False
        self._spent[key] += 1
        return True
