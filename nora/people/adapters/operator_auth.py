"""Operator bearer authentication for Nora's private API door."""

from __future__ import annotations

import hmac
from collections.abc import Mapping
from pathlib import Path

from nora.domain.api import Caller, CallerKind
from nora.secret import resolve

OPERATOR_TOKEN_ENV = "NORA_OPERATOR_TOKEN"  # noqa: S105 — env var name, not a secret


def operator_token(
    secret_path: Path = Path("secret.toml"),
    environ: Mapping[str, str] | None = None,
) -> str:
    """Resolve the operator API bearer token from secret.toml and process environment."""
    return resolve(secret_path, environ).get(OPERATOR_TOKEN_ENV, "")


def identify_operator(
    authorization: str | None,
    *,
    secret_path: Path = Path("secret.toml"),
    environ: Mapping[str, str] | None = None,
) -> Caller | None:
    """Return an operator Caller only for the exact configured bearer; unset admits nothing."""
    token = operator_token(secret_path, environ)
    if not token or not authorization:
        return None
    if hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        return Caller(kind=CallerKind.OPERATOR)
    return None
