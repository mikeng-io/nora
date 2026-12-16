"""Share instruction hashing below agent and language layers so both can reproduce the
provenance of a generated row.
"""

from __future__ import annotations

import hashlib

# Match the storage constraint because version names and truncated digests cannot identify
# instructions reliably.
INSTRUCTION_SHA256_HEX_LEN = 64


def instruction_sha256(*parts: str) -> str:
    """Hash parts in runtime assembly order so one instruction set has one digest. Newlines
    prevent plain concatenation from hiding part boundaries.
    """
    if not parts:
        raise ValueError("instruction_sha256 needs at least one instruction part")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()
