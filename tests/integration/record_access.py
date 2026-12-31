"""Nora's record of access over real Postgres, as a journey watches and disturbs it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.access_contract import Question, ResourceRegistry
from nora.domain.managed import CheckResult
from nora.infra.sql.engine import create_sql_engine
from nora.people import RecordGrantStore


class WatchedRecord(RecordGrantStore):
    """Counts what a read asks, does `meanwhile[n]` just before the n-th ask, can be cut off."""

    def __init__(self, engine: AsyncEngine) -> None:
        super().__init__(engine)
        self.meanwhile: dict[int, Callable[[], Awaitable[None]]] = {}
        self.count_anew()

    def count_anew(self) -> None:
        self.asks = self.questions = 0

    def cut_off(self) -> None:
        """From here on no question reaches the record: nobody listens at that address."""
        self._reads = create_sql_engine("postgresql+asyncpg://nobody@127.0.0.1:1/nowhere")

    async def ask(
        self, questions: Sequence[Question], registry: ResourceRegistry,
    ) -> tuple[CheckResult, ...]:
        self.asks += 1
        self.questions += len(questions)
        if (act := self.meanwhile.pop(self.asks, None)) is not None:
            await act()
        return await super().ask(questions, registry)
