"""Authenticate internal requests, including Instagram health checks because they reveal the
account. An unset token produces no header. A compromised co-networked sidecar must not read
private events or send as the account.
"""

from __future__ import annotations

import hmac
from pathlib import Path

from nora.secret import resolve


def service_auth_headers() -> dict[str, str]:
    """`Authorization: Bearer <token>` for a call to one of Nora's bridges."""
    token = resolve(Path("secret.toml")).get("NORA_BRIDGE_TOKEN", "")
    return {"Authorization": f"Bearer {token}"} if token else {}


def service_auth_ok(authorization: str | None) -> bool:
    """True only for the exact shared bearer. An unset token admits nothing,
    so a deployment that forgot it refuses rather than serving open."""
    token = resolve(Path("secret.toml")).get("NORA_BRIDGE_TOKEN", "")
    if not token or not authorization:
        return False
    # Byte compare: compare_digest is constant-time and returns False, rather
    # than raising, on a length mismatch.
    return hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode())
