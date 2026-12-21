"""An activity feed of generated observations in delivery order."""

from collections.abc import AsyncIterator, Iterable

from nora.domain.activity import ActivityObservation


class FakeActivitySource:
    def __init__(self, source: str, observations: Iterable[ActivityObservation]):
        self.source = source
        self._observations = tuple(observations)

    async def observations(self, accounts: frozenset[str]) -> AsyncIterator[ActivityObservation]:
        for item in self._observations:
            if item.source == self.source and item.account_id in accounts:
                yield item
