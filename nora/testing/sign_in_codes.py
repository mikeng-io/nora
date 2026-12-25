"""In-memory `SignInCodes`, held to the same contract suite as `OtpService`."""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from nora.domain.authentication import SessionBinding
from nora.domain.identity import Identifier
from nora.domain.otp import OtpUnavailableError
from nora.domain.otp_account import VerifiedAccountCode

#: For a door over the fake, whose platforms always work.
CODE_PLATFORMS = ("signal", "whatsapp")


async def every_platform_well() -> tuple[str, ...]:
    return CODE_PLATFORMS


def _now_utc() -> datetime:
    return datetime.now(UTC)


class FakeSignInCodes:
    """Sends a code only to a known account on its own platform, as it records the request; a
    sign-in code proves it once."""

    def __init__(
        self,
        accounts: Mapping[tuple[str, str], tuple[Identifier, SessionBinding]] | None = None,
        *,
        managed: bool = True,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self.accounts = dict(accounts or {})
        self._managed = managed
        self._clock = clock
        self.deliveries: list[tuple[uuid.UUID, str, str, str]] = []
        self.sent: list[tuple[str, str]] = []
        self.valid_codes: dict[tuple[str, str], VerifiedAccountCode] = {}
        self.down = False

    @property
    def managed(self) -> bool:
        return self._managed

    def seed(self, challenge_id: str, code: str, account: Identifier,
             binding: SessionBinding) -> None:
        """Arrange a delivered sign-in code without sending one."""
        self.valid_codes[(challenge_id, code)] = VerifiedAccountCode(
            challenge_id=challenge_id, person_id=binding.person_id, account=account,
            binding=binding, verified_at=self._clock(),
        )

    async def record_request(
        self, *, challenge_id: uuid.UUID, identifier: str, platform: str, purpose: str,
    ) -> None:
        self.deliveries.append((challenge_id, identifier, platform, purpose))
        known = self.accounts.get((platform, identifier))
        if known is None:
            return
        code = f"{secrets.randbelow(10**6):06d}"
        self.sent.append((str(challenge_id), code))
        if purpose == "sign_in":
            self.seed(str(challenge_id), code, *known)

    async def verify_account(
        self, *, challenge_id: str, code: str, purpose: str,
    ) -> VerifiedAccountCode | None:
        if purpose != "sign_in":
            return None
        if self.down:
            raise OtpUnavailableError("sign-in codes unavailable")
        return self.valid_codes.pop((challenge_id, code), None)
