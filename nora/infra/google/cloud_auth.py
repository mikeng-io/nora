"""GCP Service Account OAuth2 bearer token minter and Vertex endpoint helpers.

Mints short-lived RS256 JWT bearer tokens via `pyjwt` + `cryptography`, caches
them per scope in memory, pins token exchange to Google's OAuth2 URL, and caps
response buffering; private keys and tokens are never logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

import httpx
import jwt

log = logging.getLogger("nora.google.cloud")

__all__ = [
    "CLOUD_PLATFORM_SCOPE",
    "TOKEN_URL",
    "GoogleCloudAuthError",
    "GoogleCloudCredentials",
    "VertexTokenProvider",
    "load_google_cloud_credentials",
    "read_bounded_response",
    "vertex_generate_content_url",
    "vertex_live_address",
]

TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 — endpoint URL, not a secret
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
_JWT_BEARER_GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
_EXPIRY_MARGIN = 60.0
_MAX_TOKEN_BODY = 64 * 1024

_LOCATION_RE = re.compile(r"^(?:global|us|eu|[a-z]{2,16}-[a-z0-9]{2,16}\d+)$")
_PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{1,127}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class VertexTokenProvider(Protocol):
    """Minimal credential contract shared with `GoogleCloudCredentials`."""

    @property
    def project_id(self) -> str: ...

    async def access_token(self, *, scope: str = CLOUD_PLATFORM_SCOPE) -> str: ...


class GoogleCloudAuthError(Exception):
    """Failed to load service-account credentials or mint an access token.

    `reason` is `"invalid_credentials"`, `"auth_rejected"`, or `"token_failed"`;
    callers translate it to `unavailable` and never expose credential details.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def vertex_generate_content_url(
    project_id: str,
    location: str,
    model: str,
    *,
    base_url: str = "",
) -> str:
    """Build a validated Vertex AI `:generateContent` URL.

    Rejects malformed location, project, or model segments so operator config
    cannot alter the request host or escape the path.
    """
    host, path = _vertex_place(project_id, location, model)
    return f"{base_url.rstrip('/') or f'https://{host}'}/v1/{path}:generateContent"


def vertex_live_address(project_id: str, location: str, model: str) -> tuple[str, str]:
    """The WebSocket address of Gemini Live on Vertex AI, and the name its model has there. Checked
    as `vertex_generate_content_url` is."""
    host, path = _vertex_place(project_id, location, model)
    return (f"wss://{host}/ws/google.cloud.aiplatform.v1beta1.LlmBidiService/BidiGenerateContent",
            path)


def _vertex_place(project_id: str, location: str, model: str) -> tuple[str, str]:
    loc = location.strip()
    proj = project_id.strip()
    mdl = model.strip()
    if not _LOCATION_RE.fullmatch(loc):
        raise ValueError("invalid vertex location")
    if not _PROJECT_RE.fullmatch(proj) or ".." in proj:
        raise ValueError("invalid google_cloud project_id")
    if not _MODEL_RE.fullmatch(mdl) or ".." in mdl:
        raise ValueError("invalid vertex model")
    if loc == "global":
        host = "aiplatform.googleapis.com"
    elif loc in ("us", "eu"):
        host = f"aiplatform.{loc}.rep.googleapis.com"
    else:
        host = f"{loc}-aiplatform.googleapis.com"
    return host, f"projects/{proj}/locations/{loc}/publishers/google/models/{mdl}"


async def read_bounded_response(resp: httpx.Response, max_bytes: int) -> bytes | None:
    """Read an `httpx.Response` stream up to `max_bytes`; return None if exceeded."""
    buf = bytearray()
    async for chunk in resp.aiter_bytes():
        buf.extend(chunk)
        if len(buf) > max_bytes:
            return None
    return bytes(buf)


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
        """Parse a GCP Service Account JSON payload into credentials.

        Always pins OAuth2 token exchange to Google's `TOKEN_URL`, ignoring any
        `token_uri` field in the JSON document.
        """
        try:
            raw: Any = json.loads(text)
        except ValueError as exc:
            raise GoogleCloudAuthError("invalid_credentials") from exc
        if not isinstance(raw, dict):
            raise GoogleCloudAuthError("invalid_credentials")
        client_email = str(raw.get("client_email") or "").strip()
        private_key = str(raw.get("private_key") or "")
        resolved_project = project_id.strip() or str(raw.get("project_id") or "").strip()
        return cls(
            client_email=client_email,
            private_key=private_key,
            project_id=resolved_project,
            token_uri=TOKEN_URL,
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
        try:
            path = Path(trimmed).expanduser()
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, RuntimeError, ValueError) as exc:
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
            async with (
                httpx.AsyncClient(
                    timeout=self._timeout,
                    transport=self._transport,
                ) as client,
                client.stream(
                    "POST",
                    self._token_uri,
                    data={"grant_type": _JWT_BEARER_GRANT, "assertion": assertion},
                ) as resp,
            ):
                status = resp.status_code
                body = await read_bounded_response(resp, _MAX_TOKEN_BODY)
        except asyncio.CancelledError:
            raise
        except (TimeoutError, httpx.HTTPError) as exc:
            log.warning("google_cloud token exchange unreachable (%s)", type(exc).__name__)
            raise GoogleCloudAuthError("token_failed") from exc

        if body is None:
            log.warning("google_cloud token response exceeded size cap (%d bytes)", _MAX_TOKEN_BODY)
            raise GoogleCloudAuthError("token_failed")
        if status in (400, 401, 403):
            log.warning("google_cloud token exchange rejected (http %d)", status)
            raise GoogleCloudAuthError("auth_rejected")
        if status != 200:
            log.warning("google_cloud token exchange failed (http %d)", status)
            raise GoogleCloudAuthError("token_failed")

        try:
            payload: Any = json.loads(body)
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


def load_google_cloud_credentials(
    gcp_cfg: Any,
    environ: Mapping[str, str],
    *,
    feature: str,
) -> GoogleCloudCredentials | None:
    """Build `GoogleCloudCredentials` from `[google_cloud]` config, or return None."""
    raw = environ.get(gcp_cfg.credentials_env, "")
    if not raw:
        return None
    try:
        return GoogleCloudCredentials.from_env_value(
            raw,
            project_id=gcp_cfg.project_id,
            timeout_seconds=gcp_cfg.timeout_seconds,
        )
    except GoogleCloudAuthError:
        log.warning(
            "%s vertex enabled but %s is invalid — lane stays unavailable",
            feature,
            gcp_cfg.credentials_env,
        )
        return None


def shared_google_cloud_credentials(cfg: Any) -> GoogleCloudCredentials | None:
    """Build one process-wide `GoogleCloudCredentials` when any Vertex lane is enabled."""
    needs_gcp = (
        (cfg.image_gen.enabled and cfg.image_gen.provider == "vertex")
        or (cfg.speech.tts.enabled and cfg.speech.tts.provider == "vertex")
    )
    if not needs_gcp:
        return None
    return load_google_cloud_credentials(cfg.google_cloud, cfg.credentials, feature="google_cloud")
