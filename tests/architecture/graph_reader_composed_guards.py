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
    _scoped_nodes,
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
_WAKE = "nora.subject.wake_census"
_AUDIT = "nora.infra.sql.record_store"
_SOURCE_CUT = "nora.subject.source_cut"
_SUBJECT = "nora.memory.adapters.subject_claims"
SOURCE_WATERMARK = Site(_SOURCE_CUT, "source_snapshot", "7b37c2a1b745035135a9")
WAKE_CENSUS = Site(_WAKE, "wake_census_read", "14e3124c0d575b4ee154")
_JOURNEY = "evals.journey_graph"
_WINDOW = "evals.window_stimulus"
JOURNEY_ROWS = Site(_JOURNEY, "_rows", "e765741aa7d881625538")
#: The old memory's tables a reader let go of; what is planned for a day comes from the graph.
DROPPED_TABLES = {Site(
    "nora.infra.sql.social_stream", "SqlSocialStreamStore.social_activity", "2b9d886aec32cdd1f735",
): {"events"},
    # `IS DISTINCT FROM intention.trigger`, a column, was read as a table.
    Site(_JOURNEY, "JourneyGraph._intention", "3df6f122369d2230a2b9"): {"trigger"},
    JOURNEY_ROWS: {"trigger"}}
CHECKPOINT_COMMENT = Site("evals.checkpoint", "save_checkpoint", "0f702bddc444ce6e51db")
CHECKPOINT_COMMENT_PREDECESSOR = "db157d71c27aa98eef55"
_PINS = Path(__file__).with_name("graph_query_reader_allowlist.json")

# Each section pins the projection, its shared guard and the intervening
# routing. A SQL guard on one branch cannot establish the rest of a union.
_COMPOSITIONS = (
    (
        # A room's kind counts only where one of its messages is visible.
        _sites(_SUBJECT, *(("_is_dm_origin", pin) for pin in (
            "026bdfec7bd0d9661b48", "262b41266a5b6c952505", "d54afa8098271d7c2fa8"))),
        _nodes(_SUBJECT, _is_dm_origin="c739953611b7f4ff90d0")
        | _nodes(_REVOCATIONS, graph_visible="e6f382340a39542751ab",
                 visible_message_parent="2d963ded769efa9dac03"),
    ),
    (
        {SOURCE_WATERMARK},
        _nodes(_SOURCE_CUT, source_snapshot="0b52fb6b55b885db0e03",
               _VISIBLE="d3e9c00acef47f2c5c61",
               _BEFORE_GRAPH_FORGET="423466ec52c3cff351b8"),
    ),
    (
        _sites(_REPLAY, ("_quote_author", "030811bf845904517f69"),
               ("read_replay", "92d640c329b072e4c946")),
        _nodes(_REPLAY, read_replay="2cd766c5e554ad64bc0d",
               _quote_author="64a30a070ac2b105c30b", _require_visible="9b8a2d2afd09b986af66",
               _stored_message="74026358ee65e66a1928")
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
        _nodes(_SEARCH, _projection="4d140544eb829105a1b9", _projection_sql="2e4ac2629f643170d1e9",
               _media_projection="a3afd6a24cd592fa955c",
               projected_graph_search_rows="e0e9025e9cf5ffc49093")
        | _nodes("nora.memory.adapters.query_engine_rows", media_reading="ed810a3fdb5d400e33b5",
                 _held_media="836295e15c7e8e527840"),
    ),
    (
        _sites(_EFFECTS, ("journey_receipts", "4bf04d400d25bf6a4a1c"),
               ("read_effects.read", "5140a0b440742c46ee5a"),
               ("read_effects.read", "7dfe53f02b4e229099a2")),
        _nodes(_EFFECTS, _history_scope="bbd72ba896a1106d2e25",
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
    if pass_through_is_closed(direct, guarded, load, production_modules(("_rows",)),
                              _structural_pins()):
        guarded[JOURNEY_ROWS] = 1


def room_kinds_split(
    pinned: Counter[Site], prior: Counter[Site], guarded: Counter[Site],
) -> Counter[Site]:
    """One read of a unit's room kinds became one statement in parts: a step to each room, then
    whether it has a visible message. Every part stays guarded and the old read is gone."""
    earlier = {site for site in prior if site[:2] == (_SUBJECT, "_is_dm_origin")}
    parts = _sites(_SUBJECT, *(("_is_dm_origin", pin) for pin in (
        "026bdfec7bd0d9661b48", "10019175ee2e650dd56e", "262b41266a5b6c952505",
        "66208e4c46a78706dfb6", "d54afa8098271d7c2fa8")))
    if not earlier or parts <= prior.keys() or not parts <= pinned.keys():
        return Counter()
    assert not earlier & pinned.keys(), "the read that was split is still there"
    assert all(pinned[part] == guarded[part] == 1 for part in parts), "a part lost its guard"
    return Counter(parts)
