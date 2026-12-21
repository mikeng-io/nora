"""Send only to the selected account. Revalidate managed bindings at redemption and exchange. Blank
the audited code and store only its HMAC. Return a challenge ID even for unknown and rate-limited
accounts to prevent enumeration through the response. A real send can still take longer."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from nora.app.otp_identity import OtpIdentities
from nora.domain.actions import ActionOwner
from nora.domain.audience import ONE_TIME_CODE
from nora.domain.managed_ports import BindingStore, IdentityRegistry
from nora.domain.otp import PURPOSES, OtpUnavailableError
from nora.domain.otp_account import VerifiedAccountCode
from nora.engagement.stages import deliver
from nora.infra.sql.otp import SqlOtpStore
from nora.persons import DIRECT_PLATFORMS, Persons, direct_account_target

log = logging.getLogger("nora.app.otp")

_CODE = re.compile(r"[0-9]{6}")

_MESSAGES = {
    "sign_in": "{code} is your Nora sign-in code. It expires in {lifetime}. "
               "Nobody will ever ask you for it, not even Nora.",
    "adopt": "{code} is your Nora confirmation code. It expires in {lifetime}. "
             "Nobody will ever ask you for it, not even Nora.",
}


class OtpService:
    def __init__(
        self, *, store: SqlOtpStore, persons: Persons, adapters: Mapping[str, Any],
        records: Any, doctrine_store: Any, canary: str, metrics: Any, secret: bytes,
        ttl: timedelta, max_attempts: int, max_per_hour: int, max_per_day: int,
        clock: Callable[[], datetime],
        bindings: BindingStore | None = None, registry: IdentityRegistry | None = None,
    ) -> None:
        self._store = store
        self._persons = persons
        self._identities = OtpIdentities(persons, bindings, registry)
        self._adapters = adapters
        self._records = records
        self._doctrine_store = doctrine_store
        self._canary = canary
        self._metrics = metrics
        self._secret = secret
        self._ttl = ttl
        self._max_attempts = max_attempts
        self._max_per_hour = max_per_hour
        self._max_per_day = max_per_day
        self._clock = clock

    def _lifetime(self) -> str:
        """`ttl` in words for the message: whole minutes, or seconds below two."""
        seconds = int(self._ttl.total_seconds())
        return f"{seconds // 60} minutes" if seconds >= 120 else f"{seconds} seconds"

    def _hash(self, challenge_id: uuid.UUID, code: str) -> str:
        """Bind the secret hash to its challenge so repeated codes cannot be correlated."""
        message = f"{challenge_id}:{code}".encode()
        return hmac.new(self._secret, message, hashlib.sha256).hexdigest()

    @property
    def managed(self) -> bool:
        return self._identities.managed

    async def request(self, *, identifier: str, platform: str, purpose: str) -> str:
        """Return a challenge ID for every outcome except invalid platform or purpose, which raises
        ValueError."""
        if platform not in DIRECT_PLATFORMS or purpose not in PURPOSES:
            raise ValueError(f"unknown platform {platform!r} or purpose {purpose!r}")
        challenge_id = uuid.uuid4()
        await self.deliver_request(
            challenge_id=challenge_id,
            identifier=identifier,
            platform=platform,
            purpose=purpose,
        )
        return str(challenge_id)

    async def deliver_request(
        self, *, challenge_id: uuid.UUID, identifier: str, platform: str, purpose: str,
    ) -> None:
        """Resolve, rate-limit, record and send one code for a pre-minted `challenge_id`."""
        if platform not in DIRECT_PLATFORMS or purpose not in PURPOSES:
            raise ValueError(f"unknown platform {platform!r} or purpose {purpose!r}")
        try:
            outcome = await self._request(challenge_id, identifier, platform, purpose)
        except Exception as error:  # noqa: BLE001 — public requests never disclose the roster
            log.error("OTP request unavailable: %s", type(error).__name__)
            outcome = "unavailable"
        self._metrics.inc("nora_otp_requests_total", platform=platform, outcome=outcome)

    async def _request(
        self, challenge_id: uuid.UUID, identifier: str, platform: str, purpose: str,
    ) -> str:
        recipient = await self._identities.resolve(platform, identifier)
        if recipient is None:
            return "unknown"
        account = recipient.account
        person_id = account.person_id
        target = direct_account_target(account)
        if target is None:
            return "no_account"
        adapter = self._adapters.get(platform)
        if adapter is None:
            return "unavailable"
        now = self._clock()
        # ponytail: Separate count and insert allow small concurrent overruns behind the portal
        # token. The hourly limit bounds bursts and the daily limit bounds messages and guesses.
        for window, cap in ((timedelta(hours=1), self._max_per_hour),
                            (timedelta(days=1), self._max_per_day)):
            if await self._store.issued_since(
                person_id=person_id, since=now - window,
            ) >= cap:
                return "rate_limited"
        code = f"{secrets.randbelow(10**6):06d}"
        # Recorded BEFORE the send, deliberately: a send that fails still
        # supersedes the person's earlier code and counts toward the hourly cap,
        # because a send that times out may have arrived anyway.
        await self._store.issue(
            challenge_id=challenge_id, person_id=person_id, purpose=purpose,
            platform=platform, code_hash=self._hash(challenge_id, code),
            issued_at=now, expires_at=now + self._ttl,
            account=recipient.proof,
        )
        text = _MESSAGES[purpose].format(code=code, lifetime=self._lifetime())
        try:
            identity = await adapter.resolve_identity()
            # Commit the challenge before sending because the bridge revalidates that durable
            # authority.
            if hasattr(adapter, "bind_owner"):
                adapter = adapter.bind_owner(ActionOwner(
                    kind="otp_challenge", id=str(challenge_id)))
            handle = deliver.build(
                store=self._records, adapter=adapter, target=target,
                doctrine=self._doctrine_store.get(), canary=self._canary,
                tag_id=f"otp-{challenge_id}", nora_sender_id=identity.primary,
                conversation_id=target.conversation_id,
                # One message, no tools: nothing here is a model turn.
                budgets={"message_send": 1}, terminal=frozenset(),
                metrics=self._metrics, audience=ONE_TIME_CODE, composer=None,
            )
            sent = await handle.deliverer.deliver(
                text, source=ONE_TIME_CODE,
                record_text=_MESSAGES[purpose].format(code="······", lifetime=self._lifetime()),
            )
        except Exception as error:  # noqa: BLE001 — never log challenge, account or code on failure
            log.error("one-time code send failed: %s", type(error).__name__)
            sent = False
        return "sent" if sent else "send_failed"

    async def verify(self, *, challenge_id: str, code: str, purpose: str) -> str | None:
        """Return the recipient for a live purpose-bound match and None for any failure. The API
        token limits access because timing can distinguish invented IDs and verification can burn
        attempts."""
        person_id = None
        try:
            parsed = uuid.UUID(challenge_id)
        except (ValueError, AttributeError, TypeError):
            parsed = None
        if parsed is not None and isinstance(code, str) and _CODE.fullmatch(code):
            person_id = await self._store.attempt(
                challenge_id=parsed, purpose=purpose, code_hash=self._hash(parsed, code),
                now=self._clock(), max_attempts=self._max_attempts,
            )
        self._metrics.inc(
            "nora_otp_checks_total", outcome="ok" if person_id else "refused",
        )
        return person_id

    async def verify_account(
        self, *, challenge_id: str, code: str, purpose: str,
    ) -> VerifiedAccountCode | None:
        if purpose != "sign_in":
            self._metrics.inc("nora_otp_checks_total", outcome="refused")
            return None
        receipt = None
        try:
            parsed = uuid.UUID(challenge_id)
        except (ValueError, AttributeError, TypeError):
            parsed = None
        try:
            if parsed is not None and isinstance(code, str) and _CODE.fullmatch(code):
                receipt = await self._store.attempt_account(challenge_id=parsed, purpose=purpose,
                    code_hash=self._hash(parsed, code), now=self._clock(),
                    max_attempts=self._max_attempts)
            proof = receipt.account if receipt is not None else None
            binding = proof.binding if proof is not None else None
            if (receipt is not None and proof is not None and binding is not None
                    and await self._identities.current(receipt)):
                self._metrics.inc("nora_otp_checks_total", outcome="ok")
                return VerifiedAccountCode(challenge_id, receipt.person_id, proof.account,
                                           binding, self._clock())
        except Exception as error:
            self._metrics.inc("nora_otp_checks_total", outcome="unavailable")
            raise OtpUnavailableError("OTP identity verification unavailable") from error
        self._metrics.inc("nora_otp_checks_total", outcome="refused")
        return None
