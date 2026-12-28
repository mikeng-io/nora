"""What was said of a provider's key ends when another is given, before anybody writes: the real
keyring, record and door (docs/design/system/connections.md)."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from nora.app.connection_trials import Tried
from nora.app.source_health import AdapterHealthRecorder, record_model
from nora.app.status_api import RecordedHealth, recorded_parts
from nora.domain.model_answers import ModelAnswers
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.obs.metrics import Metrics
from tests.fakes import FakeClock
from tests.infra.test_connection_operations_door import EVERYTHING, OTHER, VALUE, Nora
from tests.infra.test_connection_operations_door import logins as logins
from tests.infra.test_connection_operations_door import nora as nora


async def test_which_key_she_has_is_named_anew_only_with_another_one(nora: Nora) -> None:
    """So `ModelAnswers` knows whether what a provider said is still of the key she has."""
    nora.answers.update({VALUE: Tried("works"), OTHER: Tried("works")})
    seen = [nora.keyring.version("tavily")]

    async def then(asked: Any) -> None:
        assert await nora.done(asked) == ("complete", None)
        seen.append(nora.keyring.version("tavily"))

    await then(await nora.give("tavily", VALUE))
    await then(await nora.ask("pause_connection", "tavily"))
    await then(await nora.ask("resume_connection", "tavily"))
    await then(await nora.give("tavily", OTHER))
    none, first, paused, again, second = seen
    assert (none, paused) == (None, None)
    assert first and second and first == again != second
    assert not {VALUE, OTHER} & {first, second}, "its name, and never the key"


async def test_a_new_key_ends_that_the_one_before_was_turned_away_though_nobody_writes(
    nora: Nora, example_config: Any,
) -> None:
    nora.answers.update({VALUE: Tried("works"), OTHER: Tried("works")})
    await nora.done(await nora.give("tavily", VALUE))
    [part] = (part for part in recorded_parts(example_config) if part.id == "model")
    [service] = (s for s in nora.connections.services(None) if s.id == "tavily")
    connections = replace(
        nora.connections, services=lambda _: [replace(service, part="model")],
        health=RecordedHealth((part,), SqlHealthHistory(nora.owner)))
    clock = FakeClock(time.time() - 600)
    answers = ModelAnswers(clock, key=lambda: nora.keyring.version("tavily"))
    recorder = AdapterHealthRecorder(
        log=SqlSourceHealthLog(nora.owner), metrics=Metrics(), clock=clock)

    async def told(*, later: int = 0) -> list[tuple[str, str | None]]:
        """The part and the connection, as somebody who may manage is told of them."""
        at = datetime.now(UTC) + timedelta(seconds=later)
        now = (await connections.health.history.present(
            [part], now_ms=int(at.timestamp() * 1000)))["model"]
        [item] = await connections.items(at, person=EVERYTHING, everything=True)
        return [(now.state, now.reason), (item.state, item.reason)]

    answers.failed(clock(), "key")
    for then in (clock() + 60, time.time()):  # it goes on being recorded
        clock.t = then
        await record_model(answers, recorder)
    # Looked at later, for the first key is as new as the test.
    assert await told(later=200) == [("unavailable", "refused"), ("needs_you", "refused")]

    await nora.done(await nora.give("tavily", OTHER))
    clock.t = time.time()
    await record_model(answers, recorder)
    assert await told() == [("unknown", "not_asked"), ("connecting", None)]
    assert await told(later=200) == [("unknown", "not_asked"), ("unknown", "not_asked")]
