"""What an ID token from Telegram must say, against a stand-in that signs real ones. Every number
is generated."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import AsyncIterator
from typing import Any

import aiohttp
import pytest

import nora.infra.telegram_sign_in as telegram_sign_in
from nora.domain.identity import Identifier
from nora.infra.telegram_sign_in import TelegramSignIn
from tests.integration.telegram_oidc import CLIENT_ID, CLIENT_SECRET, TelegramOidc

ACCOUNT, NONCE, VERIFIER = 5000000101, "generated-nonce", "generated-verifier"


@pytest.fixture
def telegram() -> TelegramOidc:
    return TelegramOidc()


@pytest.fixture
async def client(
    aiohttp_server: Any, telegram: TelegramOidc, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[TelegramSignIn]:
    server = await aiohttp_server(telegram.app())
    monkeypatch.setattr(TelegramSignIn, "address", str(server.make_url("")).rstrip("/"))
    async with aiohttp.ClientSession() as session:
        yield TelegramSignIn(session, client_id=CLIENT_ID, client_secret=CLIENT_SECRET,
                             redirect_url="https://portal.example/back", timeout_seconds=5.0)


async def _told(client: TelegramSignIn, telegram: TelegramOidc) -> tuple[str, Identifier | None]:
    proof = hashlib.sha256(VERIFIER.encode()).digest()
    url = client.page(state="s", nonce=NONCE,
                      challenge=base64.urlsafe_b64encode(proof).rstrip(b"=").decode())
    outcome, account = await client.account(
        code=telegram.approve(url, ACCOUNT)["code"], verifier=VERIFIER, nonce=NONCE)
    return outcome.status.value, account


@pytest.mark.parametrize("told", [str(ACCOUNT), ACCOUNT], ids=["text, as sent", "as documented"])
async def test_the_account_is_the_tokens_id(
    client: Any, telegram: TelegramOidc, told: str | int,
) -> None:
    telegram.changes = {"id": told}
    assert await _told(client, telegram) == (
        "complete", Identifier("telegram", "user_id", str(ACCOUNT)))


@pytest.mark.parametrize(("changes", "said"), [
    ({"nonce": None}, "nonce missing"), ({"nonce": "generated-other"}, "nonce wrong"),
    ({"nonce": None, "id": None}, "nonce, id missing"), ({"nonce": 5}, "nonce wrong"),
    ({"id": None}, "id missing"), ({"id": True}, "id wrong"),
    ({"id": -ACCOUNT}, "id wrong"), ({"id": 0}, "id wrong"), ({"id": float(ACCOUNT)}, "id wrong"),
    *(({"id": text}, "id wrong") for text in (
        f"+{ACCOUNT}", f"-{ACCOUNT}", f" {ACCOUNT}", f"{ACCOUNT}\n", f"0{ACCOUNT}", "0", "5_000",
        "somebody", "٥٠٠٠٠٠٠١٠١", "５０００", "9" * 20, f"{ACCOUNT}.0")),
    ({"iss": "https://elsewhere.example"}, "iss wrong"), ({"aud": None}, "aud missing"),
    ({"aud": [CLIENT_ID]}, "aud wrong"), ({"exp": 1_700_000_000}, "exp wrong"),
    ({"iat": 4_000_000_000}, "iat wrong"),
], ids=str)
async def test_a_token_that_does_not_fit_is_refused_and_the_log_names_the_claim_and_no_value(
    client: Any, telegram: TelegramOidc, caplog: pytest.LogCaptureFixture,
    changes: dict[str, Any], said: str,
) -> None:
    telegram.changes = changes
    assert await _told(client, telegram) == ("denied", None)
    assert [record.getMessage() for record in caplog.records
            if record.name == telegram_sign_in.log.name] == [
        f"an ID token from telegram is refused: {said}"]


async def test_an_answer_without_an_end_is_not_read_to_its_end(
    client: Any, telegram: TelegramOidc, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(telegram_sign_in, "_LONGEST_ANSWER", 100)
    assert await _told(client, telegram) == ("unavailable", None)
    assert "its answer is too long" in caplog.text
