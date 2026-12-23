"""An activity feed of generated observations in delivery order."""

from collections.abc import AsyncIterator, Iterable

from nora.domain.activity import ActivityObservation, SourceAnswer


class FakeActivitySource:
    def __init__(
        self, source: str, observations: Iterable[ActivityObservation],
        answers: Iterable[SourceAnswer] = (SourceAnswer("ok"),),
    ):
        self.source = source
        self._observations = tuple(observations)
        self._answers = tuple(answers)

    async def observations(
        self, accounts: frozenset[str],
    ) -> AsyncIterator[ActivityObservation | SourceAnswer]:
        for answer in self._answers if accounts else ():
            yield answer
        for item in self._observations:
            if item.source == self.source and item.account_id in accounts:
                yield item
