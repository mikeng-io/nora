"""GCP Service Account OAuth2 bearer token minter for `[google_cloud]` APIs.

Mints short-lived RS256 JWT bearer tokens via `pyjwt` + `cryptography` and
caches them per scope in memory; private keys and tokens are never logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import jwt

log = logging.getLogger("nora.google.cloud")

__all__ = [
    "CLOUD_PLATFORM_SCOPE",
    "TOKEN_URL",
    "GoogleCloudAuthError",
    "GoogleCloudCredentials",
]

TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 — endpoint URL, not a secret
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
_JWT_BEARER_GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
_EXPIRY_MARGIN = 60.0
_MAX_TOKEN_BODY = 64 * 1024


class GoogleCloudAuthError(Exception):
    """Failed to load service-account credentials or mint an access token.

    `reason` is `"invalid_credentials"`, `"auth_rejected"`, or `"token_failed"`;
    callers translate it to `unavailable` and never expose credential details.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class GoogleCloudCredentials:
    """One GCP Service Account token minter per process, built from `[google_cloud]`."""

    def __init__(
        self,
        *,
        client_email: str,
        private_key: str,
        project_id: str,
        token_uri: str = TOKEN_URL,
        timeout_seconds: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        if not client_email.strip() or not private_key.strip() or not project_id.strip():
            raise GoogleCloudAuthError("invalid_credentials")
        self._client_email = client_email.strip()
        self.__private_key = private_key
        self._project_id = project_id.strip()
        self._token_uri = token_uri.strip() or TOKEN_URL
        self._timeout = httpx.Timeout(timeout_seconds)
        self._transport = transport
        self._clock = clock
        self._wall_clock = wall_clock
        self._lock = asyncio.Lock()
        self._cache: dict[str, tuple[str, float]] = {}

    @property
    def project_id(self) -> str:
        return self._project_id

    @property
    def client_email(self) -> str:
        return self._client_email

    @classmethod
    def from_json_text(
        cls,
        text: str,
        *,
        project_id: str = "",
        timeout_seconds: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> GoogleCloudCredentials:
        """Parse a GCP Service Account JSON payload into credentials."""
        try:
            raw: Any = json.loads(text)
        except ValueError as exc:
            raise GoogleCloudAuthError("invalid_credentials") from exc
        if not isinstance(raw, dict):
            raise GoogleCloudAuthError("invalid_credentials")
        client_email = str(raw.get("client_email") or "").strip()
        private_key = str(raw.get("private_key") or "")
        resolved_project = project_id.strip() or str(raw.get("project_id") or "").strip()
        token_uri = str(raw.get("token_uri") or TOKEN_URL).strip()
        return cls(
            client_email=client_email,
            private_key=private_key,
            project_id=resolved_project,
            token_uri=token_uri,
            timeout_seconds=timeout_seconds,
            transport=transport,
            clock=clock,
            wall_clock=wall_clock,
        )

    @classmethod
    def from_env_value(
        cls,
        value: str,
        *,
        project_id: str = "",
        timeout_seconds: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> GoogleCloudCredentials:
        """Load credentials from either inline JSON (`{...}`) or a JSON file path."""
        trimmed = value.strip()
        if not trimmed:
            raise GoogleCloudAuthError("invalid_credentials")
        if trimmed.startswith("{"):
            return cls.from_json_text(
                trimmed,
                project_id=project_id,
                timeout_seconds=timeout_seconds,
                transport=transport,
                clock=clock,
                wall_clock=wall_clock,
            )
        path = Path(trimmed).expanduser()
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise GoogleCloudAuthError("invalid_credentials") from exc
        return cls.from_json_text(
            text,
            project_id=project_id,
            timeout_seconds=timeout_seconds,
            transport=transport,
            clock=clock,
            wall_clock=wall_clock,
        )

    async def access_token(self, *, scope: str = CLOUD_PLATFORM_SCOPE) -> str:
        """Return a valid OAuth 2.0 Bearer access token for `scope`."""
        now_mono = self._clock()
        cached = self._cache.get(scope)
        if cached is not None and now_mono < cached[1]:
            return cached[0]
        async with self._lock:
            now_mono = self._clock()
            cached = self._cache.get(scope)
            if cached is not None and now_mono < cached[1]:
                return cached[0]
            token, expires_in = await self._mint(scope)
            ttl = max(0.0, expires_in - _EXPIRY_MARGIN)
            self._cache[scope] = (token, self._clock() + ttl)
            return token

    def _sign_assertion(self, scope: str) -> str:
        now = int(self._wall_clock())
        claims = {
            "iss": self._client_email,
            "scope": scope,
            "aud": self._token_uri,
            "iat": now,
            "exp": now + 3600,
        }
        try:
            encoded = jwt.encode(claims, self.__private_key, algorithm="RS256")
        except Exception as exc:
            log.warning("google_cloud JWT signing failed: %s", type(exc).__name__)
            raise GoogleCloudAuthError("invalid_credentials") from exc
        return encoded if isinstance(encoded, str) else encoded.decode("ascii")

    async def _mint(self, scope: str) -> tuple[str, float]:
        assertion = self._sign_assertion(scope)
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                resp = await client.post(
                    self._token_uri,
                    data={"grant_type": _JWT_BEARER_GRANT, "assertion": assertion},
                )
        except asyncio.CancelledError:
            raise
        except (TimeoutError, httpx.HTTPError) as exc:
            log.warning("google_cloud token exchange unreachable (%s)", type(exc).__name__)
            raise GoogleCloudAuthError("token_failed") from exc

        if len(resp.content) > _MAX_TOKEN_BODY:
            log.warning(
                "google_cloud token response exceeded size cap (%d bytes)",
                len(resp.content),
            )
            raise GoogleCloudAuthError("token_failed")

        if resp.status_code in (400, 401, 403):
            log.warning("google_cloud token exchange rejected (http %d)", resp.status_code)
            raise GoogleCloudAuthError("auth_rejected")
        if resp.status_code != 200:
            log.warning("google_cloud token exchange failed (http %d)", resp.status_code)
            raise GoogleCloudAuthError("token_failed")

        try:
            payload: Any = resp.json()
        except ValueError as exc:
            raise GoogleCloudAuthError("token_failed") from exc
        if not isinstance(payload, dict):
            raise GoogleCloudAuthError("token_failed")

        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise GoogleCloudAuthError("token_failed")

        raw_exp = payload.get("expires_in", 3600)
        try:
            expires_in = float(raw_exp)
        except (TypeError, ValueError):
            expires_in = 3600.0
        return access_token, max(0.0, expires_in)
