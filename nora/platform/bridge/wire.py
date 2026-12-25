"""The keys files are held under in a bridge's custody."""

from __future__ import annotations

import re

__all__ = ["attachment_key_ok"]

# Keep custody key characters aligned with WhatsApp and Instagram bridges. The charset excludes `/`
# and `attachment_key_ok` refuses `..`, so no key can name a path outside the custody dir.
ATTACHMENT_KEY_RE = re.compile(r"[A-Za-z0-9._~:-]{1,128}\Z")


def attachment_key_ok(key: str) -> bool:
    return bool(key) and bool(ATTACHMENT_KEY_RE.fullmatch(key)) \
        and ".." not in key
