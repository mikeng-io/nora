"""The portal's copy of the public door's contract document, which its types are generated from.

The door builds its document from declared routes alone, so stand-ins for the stores suffice:
no route is called. Rewrite the copy with
`NORA_WRITE_PORTAL_CONTRACT=1 uv run pytest tests/web/test_portal_contract.py`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from nora.app.api import public_blobs, public_operations, public_routes
from nora.people.adapters.sign_in_api import sign_in_steps
from nora.web.v1 import build_contract_document

COPY = Path(__file__).resolve().parents[2] / "portal" / "contract" / "v1.json"


class _StandIn:
    """Accepts any attribute or call, because building a route reads no store."""

    def __getattr__(self, _name: str) -> _StandIn:
        return self

    def __call__(self, *_args: Any, **_kwargs: Any) -> _StandIn:
        return self


def _public_contract() -> str:
    s: Any = _StandIn()
    routes = public_routes(
        bindings=s, sessions=s, documents=s, topology=s, authority=s,
        room_label=s, presence=s, presence_circles=s, location_unit=s,
        subject_claims=s, screen=s,
    )
    operations = public_operations(documents=s, topology=s, authority=s, bindings=s, sessions=s)
    blobs = public_blobs(bindings=s, documents=s, topology=s, authority=s, blobs=s)
    document = build_contract_document(
        routes, sign_in_steps=sign_in_steps(s), operations=operations, blobs=blobs,
    )
    return json.dumps(document, indent=1, sort_keys=True) + "\n"


def test_portal_contract_copy_matches_the_public_door() -> None:
    current = _public_contract()
    if os.environ.get("NORA_WRITE_PORTAL_CONTRACT") == "1":
        COPY.write_text(current)
    assert COPY.read_text() == current, (
        "rewrite it: NORA_WRITE_PORTAL_CONTRACT=1 uv run pytest tests/web/test_portal_contract.py"
    )
