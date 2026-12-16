"""Exact shared-guard compositions outside the single-statement SQL scan."""

import ast
import hashlib
import json
from collections import Counter
from collections.abc import Callable
from functools import cache
from importlib.util import resolve_name
from pathlib import Path

from tests.architecture.graph_preparation_reads import CUTOVER_SQL
from tests.architecture.graph_reader_scan import (
    Site,
    _fingerprint,
    _guarded_builders,
    _scoped_nodes,
    _summaries,
    _symbols,
    owner_fingerprint,
)
from tests.architecture.test_graph_restore_copy_boundary import production_modules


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
_WAKE = "nora.subject.wake_census"
_AUDIT = "nora.infra.sql.audit"
_SOURCE_CUT = "nora.subject.source_cut"
SOURCE_WATERMARK = Site(_SOURCE_CUT, "source_snapshot", "7b37c2a1b745035135a9")
WAKE_CENSUS = Site(_WAKE, "wake_census_read", "14e3124c0d575b4ee154")
_JOURNEY = "evals.journey_graph"
_WINDOW = "evals.window_stimulus"
JOURNEY_ROWS = Site(_JOURNEY, "_rows", "b6212987074d78b844b0")
_PINS = Path(__file__).with_name("graph_query_reader_allowlist.json")

# Each section pins the projection, its shared guard and the intervening
# routing. A SQL guard on one branch cannot establish the rest of a union.
_COMPOSITIONS = (
    (
        {SOURCE_WATERMARK},
        _nodes(_SOURCE_CUT, source_snapshot="0b52fb6b55b885db0e03",
               _VISIBLE="d3e9c00acef47f2c5c61",
               _BEFORE_GRAPH_FORGET="423466ec52c3cff351b8"),
    ),
    (
        _sites(_REPLAY, ("_quote_author", "030811bf845904517f69"),
               ("read_replay", "92d640c329b072e4c946")),
        _nodes(_REPLAY, read_replay="cfa60bc9b8eb255e7f45",
               _quote_author="64a30a070ac2b105c30b", _require_visible="9b8a2d2afd09b986af66",
               _stored_message="2ba38a0f8aa818fffcfe")
        | _nodes("nora.subject.sandbox_restore", acquire_replay_revocations="7950adb41a7f0efceaa2")
        | {f"{_REVOCATIONS}:RestoreRevocations.revokes_native": "71a82df92d4ff41b15d0"},
    ),
    (
        _sites(_REACTIONS, ("SqlObservationStore._union_reactions", "112f697138059154831a"),
               ("SqlObservationStore.as_of", "3136fd7125c340bae5dc")),
        _nodes(_REACTIONS, _rx_union_stmt="ce1c6b21adee608ac148")
        | _nodes(_REVOCATIONS, graph_visible="e6f382340a39542751ab",
                 visible_message_parent="2d963ded769efa9dac03"),
    ),
    (
        _sites(_SEARCH, ("projected_graph_search_rows", "12759efaa3653604d486"),
               ("projected_graph_search_rows", "f4268ff104f0cdc71c65")),
        # The media branch reads its reading through the engine's one join, so
        # the join is part of the routing this proof pins.
        _nodes(_SEARCH, _projection="663f9454f319845de1ac", _projection_sql="2e4ac2629f643170d1e9",
               _media_projection="a3afd6a24cd592fa955c",
               projected_graph_search_rows="e0e9025e9cf5ffc49093")
        | _nodes("nora.memory.adapters.query_engine_rows", media_reading="ed810a3fdb5d400e33b5",
                 _held_media="836295e15c7e8e527840"),
    ),
    (
        _sites(_EFFECTS, ("journey_receipts", "4bf04d400d25bf6a4a1c"),
               ("read_effects.read", "5140a0b440742c46ee5a"),
               ("read_effects.read", "7dfe53f02b4e229099a2")),
        _nodes(_EFFECTS, _history_scope="f1db468eb85d1668fffc",
               _visible_effect_source="cede1a4b4e66d6201adb",
               journey_receipts="b0d5b154c569015425d8", _JOURNEY_RECEIPTS="3282d70b27f22719f972",
               HISTORY_KINDS="b4ddda5750dba9879d9a", SOURCES="1cf1d86fd30283aa7e9a")
        | {f"{_EFFECTS}:read_effects.read": "1ae8fa0983b42c7b0ade"},
    ),
    (
        _sites(_INDEX, ("_adoptable_state", "b570268cbd6d2fca8504"),
               ("_adoptable_state", "9c80e760abac53da05f0"), ("_coverage", "e8a5a4c6ca373f68d349")),
        _nodes(_INDEX, _source_visibility="87123d96dff4ce267134",
               _adoptable_state="6cf123e87fc882e46fe9", _source_adoption="e8b2aad5675263a9e01e",
               _media_keys="ff52143e714f7234b355", _input_key="391d926d66521af3a7cb",
               _coverage="3de625f011e84410245c", _counts="13d6b651af85ee1e5db9")
        | _nodes("nora.infra.sql.graph_search_embed", not_revoked="1338b2fd138c41c3c732"),
    ),
    (
        {WAKE_CENSUS},
        _nodes(_WAKE, wake_census_read="e7fcd13fdd184b91907c",
               _wait_diagnostic="716e5a5a4d78185c4f7b")
        | _nodes(_REVOCATIONS, graph_visible="e6f382340a39542751ab",
                 visible_message_parent="2d963ded769efa9dac03"),
    ),
    (
        # The window judge source reads visible rows, then drops revoked media.
        _sites(_WINDOW, ("window_room_messages", "99b3be808990c008faf0"),
               ("window_room_messages", "ad16d0aa489909ca6a0c")),
        _nodes(_WINDOW, window_room_messages="d01d150e6634a46b02c9",
               format_room_messages="80b1f3dc39dd931c7052",
               _WINDOW_MESSAGES_SQL="eef1ced8762219d024ce",
               _REVOKED_MEDIA_SQL="379ea393dcb0d0d37b43")
        | _nodes("nora.domain.media", without_media_markers="cc64f3d2ffa7cb7c9222"),
    ),
    (
        _sites(_AUDIT, ("SqlRecordStore.quoted_ts_of", "325272930469fbbfcb1e")),
        {f"{_AUDIT}:SqlRecordStore.quoted_ts_of": "76db7725cf78e140625a"}
        | _nodes(_REVOCATIONS, graph_visible="e6f382340a39542751ab",
                 visible_message_parent="2d963ded769efa9dac03"),
    ),
)


def debrief_media_is_guarded(load: Callable[[str], str | None]) -> bool:
    # The guard on the lateral payload is independent of the two bounds.
    floor = _symbols_at(_DEBRIEF, load).get("_room_transcript")
    if floor is None or not any(
        isinstance(node, ast.Assign) and _fingerprint(node.value) == "a735f6a5b8c1342d4962"
        for node in _scoped_nodes(floor)
    ):
        return False
    audit = "nora.infra.sql.audit"
    source = ast.parse(load(audit) or "")
    readers = _summaries(audit, source, set())
    if not {f"{audit}.transcript_select", f"{audit}._latest_edit"} <= _guarded_builders(
        audit, source, readers,
    ):
        return False
    return all(node_fingerprint(module, name, load) == digest for module, name, digest in (
        (_DEBRIEF, "SqlDebriefStore.room_messages", "2e17e4a31d68b0de1990"),
        (_REVOCATIONS, "revoked_media_in", "f635232f4579f3f3597b"),
        (_REVOCATIONS, "_media_revoked", "f00ed5f8e4eff35cbe28"),
        ("nora.domain.media", "without_media_markers", "cc64f3d2ffa7cb7c9222"),
    ))


def debrief_bounds_stay_internal(load: Callable[[str], str | None]) -> bool:
    floor = _symbols_at(_DEBRIEF, load).get("_room_transcript")
    if floor is None or not debrief_media_is_guarded(load):
        return False
    returned = [node.value for node in _scoped_nodes(floor) if isinstance(node, ast.Return)]
    if len(returned) != 1 or returned[0] is None:
        return False
    projections = [node for node in ast.walk(returned[0]) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Attribute) and node.func.attr == "select"]
    expected = ast.parse("sa.select(missing, *floor.c, revoked)", mode="eval").body
    return len(projections) == 1 and _fingerprint(projections[0]) == _fingerprint(expected)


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
    return owner_fingerprint(node) if node is not None else ""


def composed_guard_sites(load: Callable[[str], str | None]) -> set[Site]:
    # The former projection builder now lives in the SQL companion.
    projection = CUTOVER_SQL.read_text().split("-- Synchronize graph search scope", 1)[1]
    projection = projection.split("-- Index search scope", 1)[0]
    assert hashlib.sha256(projection.encode()).hexdigest() == (
        "9775e140bf5e65c7d2d2ee081caa2c0d79d8da3d7485f6cc40c8d99c255c0c46"
    )
    proven = set()
    for sites, proof in _COMPOSITIONS:
        if all(node_fingerprint(*name.split(":"), load) == expected
               for name, expected in proof.items()):
            proven.update(sites)
    return proven


def _structural_pins() -> set[Site]:
    return {Site(row["module"], row["symbol"], row["fingerprint"])
            for row in json.loads(_PINS.read_text())
            if row["guard"] == "excused" and row.get("excuse") == "operational-metadata"
            and (row.get("reclassification") or {}).get("proof_kind") == "structural-statement"}


def _binds_journey_module(package: str, tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            alias.name == _JOURNEY for alias in node.names
        ):
            return True
        if isinstance(node, ast.ImportFrom) and "journey_graph" in {
            alias.name for alias in node.names
        } and resolve_name("." * node.level + (node.module or ""), package) == "evals":
            return True
    return False


def _escapes_module(modules: list[tuple[str, str, ast.Module]]) -> bool:
    for module, package, tree in modules:
        bound = module != _JOURNEY and _binds_journey_module(package, tree)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "getattr" and len(node.args) > 1
                    and isinstance(node.args[1], ast.Constant) and node.args[1].value == "_rows"):
                return True
            if bound and isinstance(node, ast.Attribute) and node.attr == "_rows":
                return True
            if (module != _JOURNEY and isinstance(node, ast.ImportFrom)
                    and resolve_name("." * node.level + (node.module or ""), package) == _JOURNEY
                    and {alias.name for alias in node.names} & {"_rows", "*"}):
                return True
    return False


def pass_through_is_closed(
    direct: Counter[Site], guarded: Counter[Site], load: Callable[[str], str | None],
    modules: list[tuple[str, str, ast.Module]], structural: set[Site],
) -> bool:
    """True when the helper runs only caller SQL and every call is a closed pinned site."""
    if node_fingerprint(_JOURNEY, "_rows", load) != "141eb0c0ee083248900a":
        return False
    if direct[JOURNEY_ROWS] != 1 or _escapes_module(modules):
        return False
    tree = ast.parse(load(_JOURNEY) or "")
    calls = {node.func for node in ast.walk(tree) if isinstance(node, ast.Call)}
    names = [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "_rows"]
    if not names or any(name not in calls for name in names):
        return False
    sites = [Site(_JOURNEY, symbol, _fingerprint(node)) for owner, symbol in _symbols(tree)
             for node in _scoped_nodes(owner) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == "_rows"]
    return len(sites) == len(names) and all(
        direct[site] == 1 and (guarded[site] == 1 or site in structural) for site in sites
    )


def apply_composed_guards(
    direct: Counter[Site], guarded: Counter[Site], load: Callable[[str], str | None],
) -> None:
    # Merely projecting a visibility bit does not prove the wake serializer uses it.
    guarded.pop(WAKE_CENSUS, None)
    # The shared function in the current clause cannot certify the older clauses.
    guarded.pop(SOURCE_WATERMARK, None)
    for site in composed_guard_sites(load):
        assert direct[site] == 1, site
        guarded[site] = 1
    if debrief_media_is_guarded(load):
        for site in _sites(_DEBRIEF, ("SqlDebriefStore.room_messages", "8db0df5405291a54d4e1"),
                           ("_room_transcript", "184e4f82d27a4555e4d5")):
            guarded[site] = direct[site]
    if pass_through_is_closed(direct, guarded, load, production_modules(("_rows",)),
                              _structural_pins()):
        guarded[JOURNEY_ROWS] = 1
