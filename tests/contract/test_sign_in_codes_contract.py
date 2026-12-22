"""Contract suite for `SignInCodes`: the shared fake and the real `OtpService` must agree."""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import pytest

from nora.domain.authentication import SessionBinding
from nora.domain.otp import OtpUnavailableError
from nora.people import SignInCodes
from nora.testing.sign_in_codes import FakeSignInCodes
from tests.infra.test_managed_otp import PHONE, world  # noqa: F401 — the real service's fixture

PERSON, ACCOUNT = "generated-person", "generated-account"
UNKNOWN = "+85290000199"


@dataclass
class _World:
    codes: SignInCodes
    sent: Callable[[], list[str]]
    go_down: Callable[[], None]
    # What sends a recorded request: the fake sends as it records, the real one on a sender tick.
    send: Callable[[], Awaitable[None]]


async def _sent_as_recorded() -> None:
    return None


@pytest.fixture(params=["fake", "otp"])
def codes_world(request) -> _World:
    if request.param == "fake":
        fake = FakeSignInCodes(
            {("signal", PHONE.value): (PHONE, SessionBinding(PERSON, "0", ACCOUNT, "0"))})
        return _World(fake, lambda: [code for _, code in fake.sent],
                      lambda: setattr(fake, "down", True), _sent_as_recorded)
    service, _, _, adapter, _, registry = request.getfixturevalue("world")
    return _World(
        service,
        lambda: [re.search(r"\b(\d{6})\b", text).group(1) for _, text, *_ in adapter.sent],
        lambda: setattr(registry, "down", True),
        service.send_waiting,
    )


async def _deliver(cw: _World, identifier: str = PHONE.value, purpose: str = "sign_in",
                   platform: str = "signal") -> tuple[str, str | None]:
    challenge = uuid.uuid4()
    before = len(cw.sent())
    await cw.codes.record_request(
        challenge_id=challenge, identifier=identifier, platform=platform, purpose=purpose,
    )
    await cw.send()
    sent = cw.sent()
    return str(challenge), (sent[-1] if len(sent) > before else None)


async def test_a_delivered_code_proves_the_account_once(codes_world) -> None:
    assert codes_world.codes.managed is True
    challenge, code = await _deliver(codes_world)
    assert code is not None
    proof = await codes_world.codes.verify_account(
        challenge_id=challenge, code=code, purpose="sign_in")
    assert proof is not None and proof.account == PHONE
    assert (proof.binding.person_id, proof.binding.account_id) == (PERSON, ACCOUNT)
    assert await codes_world.codes.verify_account(
        challenge_id=challenge, code=code, purpose="sign_in") is None


async def test_a_wrong_code_or_another_challenge_proves_nothing(codes_world) -> None:
    challenge, code = await _deliver(codes_world)
    assert code is not None
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    verify = codes_world.codes.verify_account
    assert await verify(challenge_id=challenge, code=wrong, purpose="sign_in") is None
    assert await verify(challenge_id=str(uuid.uuid4()), code=code, purpose="sign_in") is None
    assert await verify(challenge_id=challenge, code=code, purpose="sign_in") is not None


async def test_a_code_for_another_purpose_does_not_sign_in(codes_world) -> None:
    challenge, code = await _deliver(codes_world, purpose="adopt")
    assert code is not None
    assert await codes_world.codes.verify_account(
        challenge_id=challenge, code=code, purpose="sign_in") is None


async def test_an_unknown_address_is_sent_nothing(codes_world) -> None:
    _, code = await _deliver(codes_world, identifier=UNKNOWN)
    assert code is None


async def test_an_account_on_another_platform_is_sent_nothing(codes_world) -> None:
    _, code = await _deliver(codes_world, platform="whatsapp")
    assert code is None


async def test_an_unreadable_identity_is_unavailable_not_a_wrong_code(codes_world) -> None:
    challenge, code = await _deliver(codes_world)
    assert code is not None
    codes_world.go_down()
    with pytest.raises(OtpUnavailableError):
        await codes_world.codes.verify_account(
            challenge_id=challenge, code=code, purpose="sign_in")
