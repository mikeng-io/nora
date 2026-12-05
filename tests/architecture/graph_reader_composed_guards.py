"""Exact shared-guard compositions outside the single-statement SQL scan."""

import ast
from collections.abc import Callable
from functools import cache

from tests.architecture.graph_reader_scan import Site, _fingerprint, _scoped_nodes, _symbols


def _sites(module: str, *pins: tuple[str, str]) -> set[Site]:
    return {Site(module, symbol, digest) for symbol, digest in pins}


def _nodes(module: str, **pins: str) -> dict[str, str]:
    return {f"{module}:{symbol}": digest for symbol, digest in pins.items()}


_REVOCATIONS = "nora.infra.sql.graph_revocations"
_REPLAY = "evals.replay_stimulus"
_REACTIONS = "nora.infra.sql.observations"
_SEARCH = "nora.memory.adapters.graph_search"
_EFFECTS = "nora.subject.effects"
_INDEX = "nora.subject.sandbox_index"
_DEBRIEF = "nora.memory.adapters.debrief_store"

# Each section pins the projection, its shared guard and the intervening
# routing. A SQL guard on one branch cannot establish the rest of a union.
_COMPOSITIONS = (
    (
        _sites(_REPLAY, ("_quote_author", "ba677422012adbc6e84f"),
               ("read_replay", "a21126f2876137e2297d")),
        _nodes(_REPLAY, read_replay="4d4d5bf784fab4e45070",
               _quote_author="03b9019570d65d5ecde3", _require_visible="9b8a2d2afd09b986af66",
               _stored_message="ae06329edf88319bd69b")
        | _nodes("nora.subject.sandbox_restore", acquire_replay_revocations="568a3df5fa570ae6257b")
        | {f"{_REVOCATIONS}:RestoreRevocations.revokes_native": "c6a3efe63a3afae20183"},
    ),
    (
        _sites(_REACTIONS, ("SqlObservationStore._union_reactions", "112f697138059154831a"),
               ("SqlObservationStore.as_of", "82e746d3f07c89a86513")),
        _nodes(_REACTIONS, _rx_union_stmt="58b8d24e6d78e9d2d361")
        | _nodes(_REVOCATIONS, graph_visible="928e959c484654e4b244",
                 visible_message_parent="86853a31fc059ed9c5d1"),
    ),
    (
        _sites(_SEARCH, ("projected_graph_search_rows", "12759efaa3653604d486")),
        _nodes(_SEARCH, _projection="da700170263e1413bb95", _projection_sql="2e4ac2629f643170d1e9",
               projected_graph_search_rows="1f56612bcdd1bee14b17")
        | _nodes("nora.infra.sql.migrations.versions.0188_graph_search_scope",
                 _projection="a56819cb25a8b64c8317"),
    ),
    (
        _sites(_EFFECTS, ("journey_receipts", "4bf04d400d25bf6a4a1c"),
               ("read_effects.read", "5140a0b440742c46ee5a"),
               ("read_effects.read", "7dfe53f02b4e229099a2")),
        _nodes(_EFFECTS, _history_scope="f1db468eb85d1668fffc",
               _visible_effect_source="cede1a4b4e66d6201adb",
               journey_receipts="8c3de4faab59b44d1b06", _JOURNEY_RECEIPTS="3282d70b27f22719f972",
               HISTORY_KINDS="b4ddda5750dba9879d9a", SOURCES="1cf1d86fd30283aa7e9a")
        | {f"{_EFFECTS}:read_effects.read": "1ae8fa0983b42c7b0ade"},
    ),
    (
        _sites(_INDEX, ("_adoptable_state", "193c8f61343f3634e0a6")),
        _nodes(_INDEX, _source_visibility="87123d96dff4ce267134",
               _adoptable_state="3b4434e248c195ac900f", _source_adoption="aa2f0b6b1c321d07a110"),
    ),
)


def debrief_media_is_guarded(load: Callable[[str], str | None]) -> bool:
    return all(node_fingerprint(module, name, load) == digest for module, name, digest in (
        (_DEBRIEF, "SqlDebriefStore.room_messages", "2e17e4a31d68b0de1990"),
        (_REVOCATIONS, "revoked_media_in", "d6a3914edb10b3d38601"),
        (_REVOCATIONS, "_media_revoked", "f00ed5f8e4eff35cbe28"),
        ("nora.domain.media", "without_media_markers", "3a6bbf2fa8537604f83a"),
    ))


@cache
def _symbols_at(module: str, load: Callable[[str], str | None]) -> dict[str, ast.AST]:
    tree = ast.parse(load(module) or "")
    symbols = {"<module>": tree, **{name: node for node, name in _symbols(tree)}}
    for node in _scoped_nodes(tree):
        if isinstance(node, ast.Assign):
            symbols.update({target.id: node.value for target in node.targets
                            if isinstance(target, ast.Name) and target.id not in symbols})
    return symbols


def node_fingerprint(module: str, symbol: str, load: Callable[[str], str | None]) -> str:
    node = _symbols_at(module, load).get(symbol)
    return _fingerprint(node) if node is not None else ""


def composed_guard_sites(load: Callable[[str], str | None]) -> set[Site]:
    proven = set()
    for sites, proof in _COMPOSITIONS:
        if all(node_fingerprint(*name.split(":"), load) == expected
               for name, expected in proof.items()):
            proven.update(sites)
    return proven
