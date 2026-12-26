"""What the gate tells Nora, against a stand-in for her private door that a test makes lose
answers: one utterance keeps one id through all its attempts, and no log line holds its words."""

# ruff: noqa: S101, S105, S106 - synthetic protocol tests use assertions and a fake credential.

import asyncio
import logging
import os
import signal
from datetime import UTC, datetime
from types import SimpleNamespace

import aiohttp
import numpy as np
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from wakegate import intake
from wakegate import service as service_mod
from wakegate.gate import Utterance
from wakegate.service import Config, Speaker, WakeService

CREDENTIAL = "its-own-credential"
WORDS = "開下客廳燈"
HEARD = intake.Heard(guild_id="100000000000000203", channel_id="100000000000000401",
                     user_id="100000000000000501", words=WORDS,
                     heard_at=datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC))


def _said(outcome: str, status: int = 200, reason: str | None = None):
    payload = None if status == 503 else {"reason": reason}
    return web.json_response({"outcome": outcome, "payload": payload}, status=status)


@pytest.fixture
async def nora(monkeypatch):
    """Answers what `answers` holds, one for each attempt; None drops the connection."""
    monkeypatch.setattr(intake, "RETRY_AFTER_S", (0.0, 0.0, 0.0))
    seen: list[tuple[str, str | None, dict]] = []
    answers: list = []

    async def take(request: web.Request) -> web.StreamResponse:
        seen.append((request.path, request.headers.get("Authorization"), await request.json()))
        answer = answers.pop(0)
        if answer is None:
            request.transport.close()
            return web.Response()
        return answer() if callable(answer) else answer

    app = web.Application()
    app.router.add_post("/v1/intake/operations", take)
    server = TestServer(app)
    await server.start_server()
    server.seen, server.answers = seen, answers  # type: ignore[attr-defined]
    yield server
    await server.close()


async def _tell(nora, heard=HEARD) -> str:
    async with aiohttp.ClientSession() as session:
        return await intake.tell_nora(
            session, nora_url=str(nora.make_url("")), credential=CREDENTIAL, heard=heard)


async def test_an_utterance_is_told_with_its_own_credential_and_the_channel_it_was_heard_in(nora):
    nora.answers.append(_said("complete"))

    assert await _tell(nora) == "complete"

    assert nora.seen == [("/v1/intake/operations", f"Bearer {CREDENTIAL}", {
        "id": HEARD.id, "kind": "woken_utterance", "subject": "100000000000000203",
        "platform": "discord", "voice_room": "100000000000000401",
        "account": "100000000000000501", "words": WORDS,
        "heard_at": "2030-01-02T03:04:05+00:00"})]


@pytest.mark.parametrize("first", [
    None, lambda: _said("uncertain", 503), lambda: _said("unavailable", 503),
    lambda: web.Response(status=502, text="<html>")])
async def test_an_utterance_whose_answer_was_lost_is_told_again_under_the_same_id(nora, first):
    nora.answers.extend([first, _said("complete")])

    assert await _tell(nora) == "complete"

    assert [body["id"] for _, _, body in nora.seen] == [HEARD.id] * 2


@pytest.mark.parametrize(("answer", "outcome"), [
    (lambda: _said("rejected", reason="no_voice_room"), "rejected"),
    (lambda: _said("denied", 403), "denied"),
    (lambda: web.json_response({"error": "unauthorized"}, status=401), "refused"),
    (lambda: web.json_response({"error": "not_found"}, status=404), "refused")])
async def test_an_utterance_that_was_refused_is_not_told_again(nora, answer, outcome):
    nora.answers.append(answer)

    assert await _tell(nora) == outcome

    assert len(nora.seen) == 1


async def test_it_gives_up_in_the_end_and_the_log_names_the_utterance_but_not_its_words(
        nora, caplog):
    nora.answers.extend([None] * 4)

    with caplog.at_level(logging.DEBUG):
        assert await _tell(nora) == "unanswered"

    assert len(nora.seen) == 4
    assert HEARD.id in caplog.text
    assert WORDS not in caplog.text


async def test_two_utterances_of_one_speaker_have_two_ids_and_the_metrics_count_them(
        nora, monkeypatch):
    async def words(*_args, **_kwargs):
        return WORDS

    monkeypatch.setattr(service_mod, "transcribe", words)
    svc = WakeService(Config(model_path="/nonexistent", nora_url=str(nora.make_url("")),
                             nora_credential=CREDENTIAL, bridge_token="t"))
    nora.answers.extend([_said("complete"), _said("rejected", reason="no_voice_room")])
    state = type("State", (), {"utterances": 0})()
    said = Utterance(audio=np.zeros(1600, dtype=np.int16), peak_score=0.9)

    for _ in range(2):
        await svc._handle_utterance(
            Speaker("100000000000000203", "100000000000000401", "100000000000000501"),
            said, state, HEARD.heard_at)

    assert len({body["id"] for _, _, body in nora.seen}) == 2
    assert 'nora_wake_utterances_total{outcome="complete"} 1' in svc.metrics()
    assert 'nora_wake_utterances_total{outcome="rejected"} 1' in svc.metrics()


async def test_a_stop_request_lets_nora_be_told_what_is_in_recognition(nora, monkeypatch):
    recognising, recognised = asyncio.Event(), asyncio.Event()

    async def words(*_args, **_kwargs):
        recognising.set()
        await recognised.wait()
        return WORDS

    monkeypatch.setattr(service_mod, "transcribe", words)
    svc = WakeService(Config(
        model_path="/nonexistent", nora_url=str(nora.make_url("")), nora_credential=CREDENTIAL,
        bridge_token="t", listen_host="127.0.0.1", listen_port=0, health_host="127.0.0.1",
        health_port=0))
    nora.answers.append(_said("complete"))
    running = asyncio.create_task(svc.run())
    async with asyncio.timeout(20):
        while svc._server is None:
            await asyncio.sleep(0.01)
        state = SimpleNamespace(model=SimpleNamespace(reset=lambda: None), vad=None, wakes=0,
                                utterances=0)
        svc._fire(Speaker("100000000000000203", "100000000000000401", "100000000000000501"),
                  Utterance(audio=np.zeros(1600, dtype=np.int16), peak_score=0.9), state)
        await recognising.wait()

        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(0.2)
        assert not running.done()
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL, "a second one ends it at once"
        recognised.set()
        await running

    assert [body["words"] for _, _, body in nora.seen] == [WORDS]


async def test_a_stop_request_that_comes_while_the_gate_starts_is_kept():
    svc = WakeService(Config(
        model_path="/nonexistent", bridge_token="t", listen_host="127.0.0.1", listen_port=0,
        health_host="127.0.0.1", health_port=0))
    asyncio.get_running_loop().call_soon(os.kill, os.getpid(), signal.SIGTERM)

    await asyncio.wait_for(svc.run(), timeout=20)
