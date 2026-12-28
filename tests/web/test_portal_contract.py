"""The committed contract documents of Nora's two doors and of the bridges, from which the
portal's types and the whole description are made (`scripts/api_contract.py`).

A door builds its document from declared routes alone, so stand-ins for the stores suffice: no
route is called. With NORA_WRITE_PORTAL_CONTRACT=1 the tests rewrite the copies first."""

from __future__ import annotations

import inspect
import os
from pathlib import Path
from typing import Any

from nora.app.api import (
    private_operations,
    private_routes,
    public_operations,
    public_routes,
)
from nora.app.blobs_api import public_blobs
from nora.app.page_faults_api import page_faults_route
from nora.app.page_visits_api import page_visits_route
from nora.calls.adapters.door import DoorCalls
from nora.calls.adapters.pass_line import PassLines
from nora.domain.api import SESSION_COOKIE_NAME
from nora.people import app_sign_in_steps, proof_steps, set_up_steps
from nora.people.adapters.provider_sign_in_api import provider_sign_in_steps
from nora.people.adapters.sign_in_api import sign_in_steps
from nora.platform.bridge import contract as platform
from nora.voice.adapters import contract as voice
from nora.voice.adapters.utterances import woken_utterance_operations
from nora.web.v1 import ChangesRoute, build_contract_document, measured_health_route
from scripts.api_contract import PARTS, ROOT, read_part, rendered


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
                               *proof_steps(_StandIn()), *set_up_steps(_StandIn()),
                               *app_sign_in_steps(_StandIn())),
        operations=operations, blobs=blobs, changes=changes,
        reports=(page_faults_route(None), page_visits_route(enabled=False)),
        session_cookie=SESSION_COOKIE_NAME,
        line=DoorCalls(None, (), _StandIn(), _StandIn()).route(),
    )
    return rendered(document)


class _AllOfVoice(_StandIn):
    """A Nora who hears Discord herself, and so takes all there is of voice."""

    def __init__(self) -> None:
        s = _StandIn()
        self.voice_events = voice.event_operations(s, s)
        self.woken_utterances = woken_utterance_operations(
            record=s, find=s, room_of=s, account_key="")


def _private_contract() -> str:
    s = _AllOfVoice()
    return rendered(build_contract_document(
        private_routes(s), operations=private_operations(s),
        line=PassLines(s, s, model="").route()))


def _controller_contract() -> str:
    """The voice controller is written in Node: these types are what it is held to."""
    s = _StandIn()
    return rendered(build_contract_document(
        (measured_health_route(s, source="voice-controller"),
         voice.connections_route(s, source="voice-controller")),
        operations=(voice.connection_operations(s, s),), about=voice.ABOUT_CONTROLLER))


def _player_contract() -> str:
    """What the process with the player serves of voice, beside its own contract."""
    s = _StandIn()
    document = build_contract_document(
        (voice.lists_route(s, source="player"),), operations=(voice.player_operations(s, s),))
    of_voice = {path: entry for path, entry in document["paths"].items()
                if path.startswith("/v1/voice/")}
    return rendered({"components": {"schemas": document["components"]["schemas"]},
                     "paths": of_voice,
                     "tags": [tag for tag in document["tags"] if tag["name"] == "voice"]})


def _platform_contract() -> str:
    """As a bridge that offers everything would serve it."""
    s = _StandIn()
    return rendered(build_contract_document(
        (measured_health_route(s, source="bridge"),
         *platform.platform_collections(s, source="bridge")),
        operations=(platform.platform_operations(s, s, offers=platform.KIND_NAMES),),
        blobs=(platform.platform_files(platform.BridgeFiles(s, s)),)))


def _assert_committed(server: str | Path, current: str) -> None:
    copy = server if isinstance(server, Path) else PARTS[server]
    if os.environ.get("NORA_WRITE_PORTAL_CONTRACT") == "1":
        copy.write_text(current)
    assert copy.read_text() == current, "rewrite it: make api-contract"


def test_portal_contract_copy_matches_the_public_door() -> None:
    _assert_committed("public-door", _public_contract())


def test_the_private_doors_committed_document_is_what_it_serves() -> None:
    _assert_committed("private-door", _private_contract())


def test_the_bridges_committed_document_is_what_the_shared_types_make() -> None:
    _assert_committed("signal-bridge", _platform_contract())


def test_the_voice_controllers_committed_document_is_what_the_shared_types_make() -> None:
    _assert_committed("voice-controller", _controller_contract())


def test_the_players_committed_document_is_what_the_shared_types_make() -> None:
    _assert_committed(PARTS["private-door"].with_name("voice-player.json"), _player_contract())


def test_the_whatsapp_bridge_carries_the_document_it_serves() -> None:
    """Its image is built from its own folder alone, so the document lies there too."""
    copy, current = ROOT / "deploy/whatsapp-bridge/contract.json", rendered(
        read_part("whatsapp-bridge"))
    if os.environ.get("NORA_WRITE_PORTAL_CONTRACT") == "1":
        copy.write_text(current)
    assert copy.read_text() == current, "rewrite it: make api-contract"
