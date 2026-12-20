"""Operator bearer authentication for Nora's private API door."""

from __future__ import annotations

import hmac
from pathlib import Path

from nora.domain.api import Caller, CallerKind
from nora.secret import resolve

OPERATOR_TOKEN_ENV = "NORA_OPERATOR_TOKEN"  # noqa: S105 — env var name, not a secret


def operator_token(secret_path: Path) -> str:
    """Resolve the operator API bearer token from secret.toml and process environment."""
    return resolve(secret_path).get(OPERATOR_TOKEN_ENV, "")


def identify_operator(authorization: str | None, *, token: str) -> Caller | None:
    """Return an operator Caller only for the exact bearer; an unset token admits nothing."""
    if not token or not authorization:
        return None
    if hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        return Caller(kind=CallerKind.OPERATOR)
    return None
