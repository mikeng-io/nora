"""Scope scripted answers to each account or item. Unknown accounts and cursors miss. A checkpoint
halts all reads and marks the service unhealthy. Record each paginated request and cursor to
verify network use."""

from __future__ import annotations

from nora.domain.social_stream import (
    Account,
    Cap,
    Failed,
    FailureKind,
    ItemRef,
    Page,
    Probe,
    SocialItem,
    StorySnapshot,
)

_NOT_FOUND = Failed(FailureKind.NOT_FOUND, "not_found")
_HALT = Failed(FailureKind.HALT, "needs_human")


class FakeSocialSource:
    """Scripted per account (`probes`, `stories`, `pages`), per cursor
    (`after`) and per item (`items`, keyed by item id). `checkpointed` is the
    session needing a human: every read halts and `healthy` is False;
    `disconnected` is its network gone while the session stays signed in."""

    def __init__(
        self, *, network: str = "instagram", probe_cost: int = 2,
        capabilities: frozenset[Cap] = frozenset(Cap),
    ) -> None:
        self.network = network
        self.probe_cost = probe_cost
        self.capabilities = capabilities
        self.probes: dict[str, Probe | Failed] = {}
        self.stories: dict[str, StorySnapshot | Failed] = {}
        self.pages: dict[str, Page | Failed] = {}
        self.after: dict[str, Page | Failed] = {}
        self.items: dict[str, SocialItem | Failed] = {}
        self.checkpointed = False
        self.disconnected = False
        self.calls: list[tuple[str, str]] = []
        self.cursors: list[str | None] = []

    def reads(self, read: str) -> list[str]:
        """The ids `read` was called with, in order."""
        return [target for name, target in self.calls if name == read]

    async def probe(self, *, account: Account) -> Probe | Failed:
        self.calls.append(("probe", account.id))
        return _HALT if self.checkpointed else self.probes.get(account.id, _NOT_FOUND)

    async def story(self, *, account: Account) -> StorySnapshot | Failed:
        self.calls.append(("story", account.id))
        return _HALT if self.checkpointed else self.stories.get(account.id, _NOT_FOUND)

    async def list_items(self, *, account: Account, after: str | None) -> Page | Failed:
        self.calls.append(("items", account.id))
        self.cursors.append(after)
        if self.checkpointed:
            return _HALT
        if after:
            return self.after.get(after, _NOT_FOUND)
        return self.pages.get(account.id, _NOT_FOUND)

    async def read_item(self, *, ref: ItemRef) -> SocialItem | Failed:
        self.calls.append(("item", ref.item_id))
        return _HALT if self.checkpointed else self.items.get(ref.item_id, _NOT_FOUND)

    async def healthy(self) -> bool:
        self.calls.append(("health", ""))
        return not self.checkpointed

    async def connected(self) -> bool:
        return await self.healthy() and not self.disconnected


__all__ = ["FakeSocialSource"]
