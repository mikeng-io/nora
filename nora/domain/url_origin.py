"""Shared exact-origin validation for allowlisted public URL parsers."""

from __future__ import annotations

from collections.abc import Collection
from urllib.parse import SplitResult


def origin_ok(parts: SplitResult, allowed_hosts: Collection[str]) -> bool:
    try:
        return (
            parts.scheme in ("https", "http")
            and parts.hostname in allowed_hosts
            and parts.port is None
            and parts.username is None
            and parts.password is None
        )
    except ValueError:
        return False
