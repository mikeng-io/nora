"""The note Discord signs on what it passes to an app: only one its own application signed, for
that application and lately enough, names an account."""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nora.domain.authentication import App, DiscordApplication, SignedNote
from nora.domain.identity import Identifier
from nora.people.adapters.discord_note import read_discord_note
from tests.fakes import signed_discord_note

KEY = Ed25519PrivateKey.generate()
APPLICATION, ACCOUNT = "100000000000000001", "200000000000000002"
APP = App("example-game", "Example Game", "https://game.example/enter",
          "https://game.example/enter/back", timedelta(hours=1),
          DiscordApplication(APPLICATION, KEY.public_key().public_bytes_raw()))
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
AT = int(NOW.timestamp())


def _note(key: Ed25519PrivateKey = KEY, **said: Any) -> SignedNote:
    return SignedNote(**signed_discord_note(
        key, **{"application_id": APPLICATION, "user_id": ACCOUNT, "created_at": AT, **said}))


def _signed(payload: bytes, timestamp: int = AT) -> SignedNote:
    return SignedNote(base64.b64encode(payload).decode(),
                      base64.b64encode(KEY.sign(payload)).decode(), str(timestamp))


def test_a_note_names_the_account_that_discord_signed_it_for() -> None:
    assert read_discord_note(_note(), APP, NOW) == Identifier("discord", "user_id", ACCOUNT)
    # Discord says more in it, and may say more yet.
    assert read_discord_note(_note(guild_id="3", is_developer=True, new=[1]), APP, NOW)


@pytest.mark.parametrize(("created", "until", "taken"), [
    (0, 43200, True), (-3599, 43200, True), (-3600, 43200, False),  # the app lets people stay 1 h
    (-100, 1, True), (-100, 0, False),
    (60, 43200, True), (61, 43200, False),
])
def test_a_note_is_taken_no_longer_than_the_app_and_discord_let_it_be(
    created: int, until: int, taken: bool,
) -> None:
    note = _note(created_at=AT + created, expires_at=AT + until)
    assert (read_discord_note(note, APP, NOW) is not None) is taken


def test_a_note_another_key_signed_or_for_another_application_names_nobody() -> None:
    assert read_discord_note(_note(Ed25519PrivateKey.generate()), APP, NOW) is None
    assert read_discord_note(_note(application_id="100000000000000009"), APP, NOW) is None
    assert read_discord_note(_note(), replace(APP, discord=None), NOW) is None


def _altered(note: SignedNote) -> SignedNote:
    said = json.loads(base64.b64decode(note.payload))
    return replace(note, payload=base64.b64encode(
        json.dumps({**said, "user_id": "200000000000000009"}).encode()).decode())


def _loose_bits(text: str) -> str:
    """The same bytes, written with a last letter whose spare bits are not zero."""
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    assert text.endswith("==")
    loose = f"{text[:-3]}{letters[letters.index(text[-3]) + 1]}=="
    assert base64.b64decode(loose) == base64.b64decode(text)
    return loose


@pytest.mark.parametrize("spoil", [
    _altered,
    lambda note: replace(note, timestamp=str(AT + 1)),
    lambda note: replace(note, timestamp=f"0{AT}"),
    lambda note: replace(note, timestamp=""),
    lambda note: replace(note, signature=""),
    lambda note: replace(note, signature=_loose_bits(note.signature)),
    lambda note: replace(note, signature=note.signature.rstrip("=")),
    lambda note: replace(note, payload=f"{note.payload}\n"),
    lambda note: replace(note, payload=""),
    lambda note: replace(note, payload="\u00e9"),
], ids=["another account", "another time", "a time written otherwise", "no time", "no signature",
        "loose signature", "unpadded signature", "payload with a line break", "no payload",
        "not base64"])
def test_a_note_changed_in_any_part_names_nobody(spoil: Any) -> None:
    assert read_discord_note(spoil(_note()), APP, NOW) is None


@pytest.mark.parametrize("change", [
    {"user_id": None}, {"user_id": 200000000000000002}, {"user_id": "someone"}, {"user_id": ""},
    {"user_id": "2\n"}, {"application_id": None}, {"created_at": str(AT)}, {"created_at": True},
    {"expires_at": None}, {"expires_at": float(AT + 9)},
])
def test_a_signed_note_that_lacks_what_it_must_say_names_nobody(change: dict[str, Any]) -> None:
    said = {"application_id": APPLICATION, "user_id": ACCOUNT, "created_at": AT,
            "expires_at": AT + 43200}
    assert read_discord_note(_signed(json.dumps(said).encode()), APP, NOW)
    assert read_discord_note(_signed(json.dumps(said | change).encode()), APP, NOW) is None


@pytest.mark.parametrize("payload", [b"", b"[]", b"null", b"{", b"\xff", (
    f'{{"application_id":"{APPLICATION}","user_id":"1","user_id":"{ACCOUNT}",'
    f'"created_at":{AT},"expires_at":{AT + 9}}}').encode()],
    ids=["empty", "list", "null", "cut off", "no text", "an account said twice"])
def test_a_signed_payload_that_cannot_be_read_one_way_names_nobody(payload: bytes) -> None:
    assert read_discord_note(_signed(payload), APP, NOW) is None
