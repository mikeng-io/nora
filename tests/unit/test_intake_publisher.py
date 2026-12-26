"""A bridge's journal handed over through `intake` (docs/design/platform/README.md, «Inbound» 4):
what the publisher does with each answer, the place it keeps, and the events it sets aside. Nora's
answers are scripted at the producer's HTTP boundary."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest

from nora.domain.models import NormalizedMessage
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.intake import (
    IntakeProducer,
    IntakeSpool,
    IntakeUnavailableError,
    inbound_route,
)
from nora.platform.bridge.journal import Journal, JournalError
from nora.platform.bridge.rehydrate import message_to_dict
from nora.platform.bridge.service import (
    JournalCaptureSink,
    JournalPublisher,
)
from nora.platform.bridge.serving import health_parts

KEY = b"test-correlation-key"
ROOM = "100/200"
Answer = tuple[int, dict[str, Any] | None]


def _envelope(n: int, *, room: str = ROOM) -> Envelope:
    source = canonical_source_key("discord", "example-account", room, "message", str(n))
    return Envelope(
        platform="discord", account_key="example-account", kind="message", source_key=source,
        event_id=event_id(source, key=KEY, key_version=1), conversation_id=room,
        conversation_type="group", sender_id="300", sender_name=None, sent_ms=n,
        received_ms=n, queued_ms=n, time_quality="upstream",
        message=message_to_dict(NormalizedMessage(
            platform="discord", conversation_id=room, conversation_type="group",
            sender_id="300", sender_name=None, timestamp=n, body=f"line {n}", raw={})),
        receipt={"emoji": "eyes"})


def complete(envelope: Envelope) -> Answer:
    return 200, {"outcome": "complete", "payload": {
        "id": envelope.event_id, "kind": "event", "event_id": envelope.event_id}}


def rejected(reason: str) -> Callable[[Envelope], Answer]:
    return lambda e: (200, {"outcome": "rejected", "payload": {
        "id": e.event_id, "kind": "event", "reason": reason}})


def unavailable(_envelope: Envelope) -> Answer:
    return 503, {"outcome": "unavailable", "payload": None}


class ScriptedNora(IntakeProducer):
    """An intake producer whose posts Nora answers from a script; `None` loses the answer."""

    def __init__(self, spool: IntakeSpool, answer: Callable[[Envelope], Answer | None]) -> None:
        super().__init__(url="http://nora.invalid", credential="unused", spool=spool)
        self.answer = answer
        self.posted: list[int] = []
        self.taken: list[int] = []
        self.asked = asyncio.Event()

    async def _post(self, envelope: Envelope) -> Answer:
        self.posted.append(envelope.sent_ms or 0)
        self.asked.set()
        answer = self.answer(envelope)
        if answer is None:
            raise IntakeUnavailableError("answer lost")
        if answer[1] is not None and answer[1].get("outcome") == "complete":
            self.taken.append(envelope.sent_ms or 0)
        return answer


class Bridge:
    """A journal, its spool and the publisher and capture sink a bridge builds over them."""

    def __init__(self, tmp_path: Any, answer: Callable[[Envelope], Answer | None]) -> None:
        self.journal = Journal(tmp_path / "journal.log")
        self.spool = IntakeSpool(tmp_path / "journal.log.intake")
        self.nora = ScriptedNora(self.spool, answer)
        self.receipts: list[tuple[int, list[int]]] = []

        async def _receipt(envelope: Envelope, _canonical: str) -> None:
            self.receipts.append((envelope.sent_ms or 0, list(self.nora.taken)))

        self.publisher = JournalPublisher(journal=self.journal, producer=self.nora,
                                          on_enqueued=_receipt)
        self.sink = JournalCaptureSink(journal=self.journal, publisher=self.publisher)

    async def run_until(self, done: Callable[[], bool]) -> None:
        """Run the publisher until `done` holds, looking again after each post it makes."""
        task = asyncio.ensure_future(self.publisher.run())
        try:
            async with asyncio.timeout(10):
                while not done():
                    self.nora.asked.clear()
                    await self.nora.asked.wait()
        finally:
            self.publisher.stop()
            await task

    def position(self) -> int:
        return int(json.loads(self.spool.position_path.read_text())["offset"])


async def _capture(bridge: Bridge, *numbers: int) -> None:
    for n in numbers:
        await bridge.sink.capture(_envelope(n))


async def test_an_event_passes_only_once_nora_answers_complete(tmp_path) -> None:
    answers = iter([None, unavailable, complete, complete])

    def script(envelope: Envelope) -> Answer | None:
        step = next(answers)
        return None if step is None else step(envelope)

    bridge = Bridge(tmp_path, script)
    await _capture(bridge, 1, 2)
    await bridge.run_until(lambda: len(bridge.nora.taken) == 2)
    assert bridge.nora.posted == [1, 1, 1, 2]
    assert bridge.position() == 2


async def test_one_rooms_events_are_handed_over_in_capture_order_across_a_retry_and_a_restart(
    tmp_path,
) -> None:
    failed: set[int] = set()

    def script(envelope: Envelope) -> Answer | None:
        n = envelope.sent_ms or 0
        if n == 2 and n not in failed:
            failed.add(n)
            return unavailable(envelope)
        return complete(envelope)

    bridge = Bridge(tmp_path, script)
    await _capture(bridge, 1, 2, 3)
    await bridge.run_until(lambda: len(bridge.nora.taken) == 3)
    await _capture(bridge, 4, 5)
    restarted = Bridge(tmp_path, script)
    await restarted.run_until(lambda: len(restarted.nora.taken) == 2)
    assert bridge.nora.taken + restarted.nora.taken == [1, 2, 3, 4, 5]
    assert restarted.nora.posted == [4, 5]


@pytest.mark.parametrize("answer", [
    lambda e: (401, {"error": "unauthorized"}),
    lambda e: (200, {"outcome": "denied", "payload": None}),
    rejected("unknown_version"),
    rejected("unknown_kind"),
], ids=["not signed in", "denied", "unknown version", "unknown kind"])
async def test_a_refused_installation_never_moves_the_position_and_capture_goes_on(
    tmp_path, answer: Callable[[Envelope], Answer],
) -> None:
    bridge = Bridge(tmp_path, answer)
    await _capture(bridge, 1)
    await bridge.run_until(lambda: len(bridge.nora.posted) >= 1)
    await _capture(bridge, 2)
    await bridge.run_until(lambda: len(bridge.nora.posted) >= 2)
    assert set(bridge.nora.posted) == {1}
    assert not bridge.spool.position_path.exists() and bridge.publisher.offset == 0
    assert len([r for r in bridge.journal.recover() if "envelope" in r]) == 2
    *others, hand_over = health_parts(session=None, hand_over=bridge.publisher.report())
    assert hand_over.state == "degraded" and hand_over.reason
    assert {part.state for part in others} == {"ok"}, "it still captures"
    assert bridge.receipts == []


@pytest.mark.parametrize("reason", ["broken", "too_large", "source_conflict"])
async def test_a_refused_event_is_set_aside_and_the_next_one_goes_on(tmp_path, reason) -> None:
    def script(envelope: Envelope) -> Answer:
        return rejected(reason)(envelope) if envelope.sent_ms == 1 else complete(envelope)

    bridge = Bridge(tmp_path, script)
    await _capture(bridge, 1, 2)
    await bridge.run_until(lambda: bridge.nora.taken == [2])
    held = bridge.spool.set_aside_entries()
    assert [(e["reason"], e["envelope"]["sent_ms"]) for e in held] == [(reason, 1)]
    assert bridge.position() == 2
    assert [n for n, _ in bridge.receipts] == [2]
    hand_over = health_parts(session=None, hand_over=bridge.publisher.report())[-1]
    assert hand_over.set_aside == 1 and hand_over.set_aside_oldest_seconds is not None
    assert hand_over.state == "ok" and "line 1" not in hand_over.model_dump_json()


async def test_the_queued_receipt_is_sent_after_complete_never_before(tmp_path) -> None:
    def script(envelope: Envelope) -> Answer | None:
        return None if len(bridge.nora.posted) == 1 else complete(envelope)

    bridge = Bridge(tmp_path, script)
    await _capture(bridge, 1)
    await bridge.run_until(lambda: bool(bridge.receipts))
    assert bridge.receipts == [(1, [1])]


async def test_a_restart_posts_nothing_already_handed_over_and_a_lost_position_loses_nothing(
    tmp_path,
) -> None:
    bridge = Bridge(tmp_path, complete)
    await _capture(bridge, 1, 2)
    await bridge.run_until(lambda: len(bridge.nora.taken) == 2)
    restarted = Bridge(tmp_path, complete)
    await _capture(restarted, 3)
    await restarted.run_until(lambda: len(restarted.nora.taken) == 1)
    assert restarted.nora.posted == [3]

    for damage in ("", "{not json", json.dumps({"offset": 3, "last": "another journal"})):
        if damage:
            restarted.spool.position_path.write_text(damage)
        else:
            restarted.spool.position_path.unlink()
        again = Bridge(tmp_path, complete)
        await again.run_until(lambda b=again: len(b.nora.taken) == 3)
        assert again.nora.posted == [1, 2, 3]


async def test_the_operator_has_set_aside_events_sent_again_by_creating_the_resend_file(
    tmp_path,
) -> None:
    refuse = {1}

    def script(envelope: Envelope) -> Answer:
        n = envelope.sent_ms or 0
        return rejected("broken")(envelope) if n in refuse else complete(envelope)

    bridge = Bridge(tmp_path, script)
    await _capture(bridge, 1, 2)
    await bridge.run_until(lambda: bridge.nora.taken == [2])
    refuse.clear()
    bridge.spool.resend_path.touch()
    await bridge.run_until(lambda: not bridge.spool.resend_path.exists())
    assert bridge.nora.taken == [2, 1]
    assert bridge.spool.set_aside_entries() == []


@pytest.mark.parametrize(("environ", "route"), [
    ({"NORA_REDIS_URL": "redis://r"}, "queue"),
    ({"NORA_BRIDGE_INTAKE_URL": "http://n", "NORA_BRIDGE_INTAKE_CREDENTIAL": "c"}, "intake"),
])
def test_a_bridge_hands_over_by_the_one_route_its_settings_name(environ, route) -> None:
    assert inbound_route(environ) == route


@pytest.mark.parametrize("environ", [
    {},
    {"NORA_REDIS_URL": "redis://r", "NORA_BRIDGE_INTAKE_URL": "http://n",
     "NORA_BRIDGE_INTAKE_CREDENTIAL": "c"},
    {"NORA_BRIDGE_INTAKE_URL": "http://n"},
], ids=["neither", "both", "intake without a credential"])
def test_a_bridge_set_to_both_routes_or_neither_refuses_to_start(environ) -> None:
    with pytest.raises(SystemExit):
        inbound_route(environ)


def test_a_set_aside_entry_after_a_torn_line_starts_a_line_of_its_own(tmp_path) -> None:
    spool = IntakeSpool(tmp_path / "spool")
    spool.directory.mkdir()
    spool.set_aside_path.write_bytes(b'{"at_ms": 1, "reason": "bro')  # a full disk tore it
    spool.set_aside(_envelope(1), "broken", at_ms=2)
    spool.set_aside(_envelope(2), "too_large", at_ms=3)
    held = IntakeSpool(tmp_path / "spool").set_aside_entries()
    assert [e.get("reason") for e in held] == [None, "broken", "too_large"]
    assert "unreadable" in held[0]


async def test_a_journal_that_was_mended_is_told_so_though_nobody_writes(tmp_path) -> None:
    bridge = Bridge(tmp_path, complete)
    path = bridge.journal._path
    bridge.journal.probe()
    path.chmod(0o444)
    with pytest.raises(JournalError):
        bridge.journal.probe()
    path.chmod(0o644)
    task = asyncio.create_task(bridge.publisher.run())
    try:
        async with asyncio.timeout(5):
            while bridge.journal.broken:  # noqa: ASYNC110 — the journal tells nobody
                await asyncio.sleep(0.01)
    finally:
        bridge.publisher.stop()
        task.cancel()
