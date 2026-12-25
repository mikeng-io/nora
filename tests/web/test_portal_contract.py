"""The portal's copy of the public door's contract document, which its types are generated from.

The door builds its document from declared routes alone, so stand-ins for the stores suffice:
no route is called. The change stream is declared as the public door serves it. With
NORA_WRITE_PORTAL_CONTRACT=1 the test rewrites the copy first.
"""

from __future__ import annotations

import inspect
import json
import os
from pathlib import Path
from typing import Any

from nora.app.api import public_operations, public_routes
from nora.app.blobs_api import public_blobs
from nora.app.page_faults_api import page_faults_route
from nora.app.page_visits_api import page_visits_route
from nora.domain.api import SESSION_COOKIE_NAME
from nora.people import proof_steps
from nora.people.adapters.provider_sign_in_api import provider_sign_in_steps
from nora.people.adapters.sign_in_api import sign_in_steps
from nora.web.v1 import ChangesRoute, build_contract_document

COPY = Path(__file__).resolve().parents[2] / "portal" / "contract" / "v1.json"


class _StandIn:
    """Accepts any attribute or call, because building a route reads no store."""

    def __getattr__(self, _name: str) -> _StandIn:
        return self

    def __call__(self, *_args: Any, **_kwargs: Any) -> _StandIn:
        return self


def _every_route(build: Any) -> Any:
    """Every route a builder offers: a stand-in for each of its dependencies turns all on."""
    s = _StandIn()
    chosen: dict[str, Any] = dict.fromkeys(inspect.signature(build).parameters, s)
    if "fresh_proof_seconds" in chosen:  # a route is built with this number, so it must be one
        chosen["fresh_proof_seconds"] = 300
    return build(**chosen)


def _public_contract() -> str:
    routes = _every_route(public_routes)
    operations = _every_route(public_operations)
    blobs = _every_route(public_blobs)
    changes = ChangesRoute(hub=_StandIn(), start=_StandIn(), stop=_StandIn())
    document = build_contract_document(
        routes, sign_in_steps=(*sign_in_steps(_StandIn()), *provider_sign_in_steps(_StandIn()),
                               *proof_steps(_StandIn())),
        operations=operations, blobs=blobs, changes=changes,
        reports=(page_faults_route(None), page_visits_route(enabled=False)),
        session_cookie=SESSION_COOKIE_NAME,
    )
    return json.dumps(document, indent=1, sort_keys=True) + "\n"


def test_portal_contract_copy_matches_the_public_door() -> None:
    current = _public_contract()
    if os.environ.get("NORA_WRITE_PORTAL_CONTRACT") == "1":
        COPY.write_text(current)
    assert COPY.read_text() == current, (
        "rewrite it: NORA_WRITE_PORTAL_CONTRACT=1 uv run pytest tests/web/test_portal_contract.py"
    )
