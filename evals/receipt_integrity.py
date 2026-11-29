"""Content binding for calibration receipts."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def receipt_content_id(payload: dict[str, Any]) -> str:
    """The receipt id commits to every receipt field except the id itself."""
    content = {key: value for key, value in payload.items() if key != "receipt_id"}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
