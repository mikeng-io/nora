"""Record a request without its code; the process holding the platform makes the code and sends
it, so the code exists only in that send. Send only to the selected account, checked again before
the claim and at redemption. Blank the audited code and store only its HMAC. Return a challenge ID
even for unknown and rate-limited accounts to prevent enumeration through the response."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from nora.app.loop_nudges import LoopNudges
from nora.app.otp_identity import OtpIdentities
from nora.domain.actions import ActionOwner
from nora.domain.audience import ONE_TIME_CODE
from nora.domain.managed_ports import BindingStore, IdentityRegistry
from nora.domain.otp import PURPOSES, OtpUnavailableError
from nora.domain.otp_account import VerifiedAccountCode, WaitingCode
from nora.domain.work_nudges import WorkKind
from nora.infra.sql.otp import SqlOtpStore
from nora.obs.tracing import annotate, failed, poll_span
from nora.persons import DIRECT_PLATFORMS, Persons, direct_account_target

log = logging.getLogger("nora.app.otp")

_CODE = re.compile(r"[0-9]{6}")
# One tick claims at most this many; the rest wait for the next tick.
_SEND_BATCH = 16
# A code with less than this left is not sent: there would be no time to type it in.
_SEND_FLOOR = timedelta(seconds=30)
_SEND_AGAIN = timedelta(seconds=1)

_MESSAGES = {
    "sign_in": "{code} is your Nora sign-in code. It expires in {lifetime}. "
               "Nobody will ever ask you for it, not even Nora.",
    "adopt": "{code} is your Nora confirmation code. It expires in {lifetime}. "
             "Nobody will ever ask you for it, not even Nora.",
}


def _in_words(left: timedelta) -> str:
    """What is left, rounded down, in words: whole minutes, or seconds below two."""
    seconds = int(left.total_seconds())
    return f"{seconds // 60} minutes" if seconds >= 120 else f"{seconds} seconds"


class OtpService:
    def __init__(
        self, *, store: SqlOtpStore, persons: Persons, adapters: Mapping[str, Any],
        records: Any, doctrine_store: Any, canary: str, metrics: Any, secret: bytes,
        ttl: timedelta, max_attempts: int, max_per_hour: int, max_per_day: int,
        clock: Callable[[], datetime],
        bindings: BindingStore | None = None, registry: IdentityRegistry | None = None,
        nudges: LoopNudges | None = None,
    ) -> None:
        self._pause = (nudges or LoopNudges(clock)).pause(WorkKind.SIGN_IN_CODE)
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
        self._floor = min(_SEND_FLOOR, ttl / 2)
        # Requests this process could not check, counted once each; and whether the sender is
        # failing, so an outage logs once and its end once, not every tick.
        self._unchecked: set[uuid.UUID] = set()
        self._failing = False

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
        await self.record_request(
            challenge_id=challenge_id,
            identifier=identifier,
            platform=platform,
            purpose=purpose,
        )
        return str(challenge_id)

    async def record_request(
        self, *, challenge_id: uuid.UUID, identifier: str, platform: str, purpose: str,
    ) -> None:
        """Resolve, rate-limit and record one request for a pre-minted `challenge_id`, without its
        code: `send_waiting`, where the platform is held, makes the code and sends it."""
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
        if direct_account_target(recipient.account) is None:
            return "no_account"
        now = self._clock()
        # A recorded request counts toward the caps and supersedes the person's earlier code
        # before its own exists, so requests make nobody's phone buzz past the caps.
        recorded = await self._store.issue(
            challenge_id=challenge_id, person_id=recipient.account.person_id, purpose=purpose,
            platform=platform, issued_at=now, expires_at=now + self._ttl,
            account=recipient.proof,
            limits=((now - timedelta(hours=1), self._max_per_hour),
                    (now - timedelta(days=1), self._max_per_day)),
        )
        return "recorded" if recorded else "rate_limited"

    async def send_forever(
        self, *, interval_seconds: float,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        """Send waiting codes every `interval_seconds`, or once nudged, until cancelled."""
        sleep = sleep or self._pause.sleep
        if not self._held():
            log.warning("one-time code sender holds no platform; nothing is sent from here")
            return
        while True:
            try:
                await self.send_waiting()
            except Exception as error:  # noqa: BLE001 — the next tick tries again
                self._trouble(error)
            await sleep(interval_seconds)

    def _held(self) -> list[str]:
        return [platform for platform in DIRECT_PLATFORMS if platform in self._adapters]

    def _trouble(self, error: BaseException) -> None:
        if not self._failing:
            log.error("one-time code sending unavailable: %s", type(error).__name__)
        self._failing = True

    async def send_waiting(self) -> None:
        """Check, claim and send each waiting request on a platform this process holds."""
        held = self._held()
        if not held:
            return
        unchecked: set[uuid.UUID] = set()
        for request in await self._store.unclaimed(
                now=self._clock(), floor=self._floor, platforms=held, limit=_SEND_BATCH):
            with poll_span("otp.send", **{"nora.platform": request.platform}):
                outcome = await self._send(request)
                annotate(**{"nora.outcome": outcome or "taken"})
                if outcome not in (None, "sent", "changed"):
                    failed(outcome)
            if outcome == "unavailable":
                unchecked.add(request.challenge_id)
                if request.challenge_id in self._unchecked:
                    continue
            if outcome is not None:
                self._metrics.inc("nora_otp_sends_total", platform=request.platform,
                                  outcome=outcome)
        self._unchecked = unchecked
        if self._failing and not unchecked:
            log.info("one-time code sending available again")
            self._failing = False

    async def left(self, challenge_id: str) -> datetime | None:
        """When this code, or any when none is named, is tried again; None once none waits."""
        now = self._clock()
        waiting = await self._store.unclaimed(
            now=now, floor=self._floor, platforms=self._held(), limit=_SEND_BATCH)
        mine = any(challenge_id in ("", str(request.challenge_id)) for request in waiting)
        return now + _SEND_AGAIN if mine else None

    async def _send(self, request: WaitingCode) -> str | None:
        """Check the account, then claim, then send: None when another sender took it first."""
        proof = request.account
        try:
            recipient = (None if proof is None else
                         await self._identities.resolve(request.platform, proof.account.value))
        except Exception as error:  # noqa: BLE001 — never log challenge, account or code
            # Nothing is claimed: the request waits for the next tick.
            self._trouble(error)
            return "unavailable"
        target = None if recipient is None else direct_account_target(recipient.account)
        if (recipient is None or target is None or recipient.proof != proof
                or recipient.account.person_id != request.person_id):
            # Closed without a code: never sent, never valid, and not looked at again.
            closed = await self._store.claim(challenge_id=request.challenge_id, code_hash=None,
                                             now=self._clock())
            return "changed" if closed else None
        left = request.expires_at - self._clock()
        if left < self._floor:
            return None
        # Here, because the public door records and checks codes and never sends one.
        from nora.engagement.stages import deliver

        code = f"{secrets.randbelow(10**6):06d}"
        # The claim spends the request: a send that fails or dies after it is never retried.
        if not await self._store.claim(challenge_id=request.challenge_id,
                                       code_hash=self._hash(request.challenge_id, code),
                                       now=self._clock()):
            return None
        lifetime = _in_words(left)
        adapter = self._adapters[request.platform]
        challenge_id = request.challenge_id
        text = _MESSAGES[request.purpose].format(code=code, lifetime=lifetime)
        try:
            identity = await adapter.resolve_identity()
            # The claim is committed before sending because the bridge revalidates that durable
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
                record_text=_MESSAGES[request.purpose].format(code="······", lifetime=lifetime),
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
