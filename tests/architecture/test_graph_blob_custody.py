"""Blob reference reads return supplied keys to physical deletion only."""

import ast
from collections import Counter
from functools import cache

import pytest

from tests.architecture.graph_reader_scan import (
    Site,
    _fingerprint,
    _scoped_nodes,
    _symbols,
    owner_fingerprint,
)
from tests.architecture.test_graph_restore_copy_boundary import _references, production_modules

_MODULE = "nora.infra.sql.blob_refs"
_READER = f"{_MODULE}.held_elsewhere"
BLOB_CUSTODY_SITES = frozenset(Site(_MODULE, "held_elsewhere", digest) for digest in (
    "5edddf2884a657881c3a", "8b81b7e70233cf0ef2ed", "8f22dcf20da5d03cc186",
    "d543c8c71e7376e242cd", "be446c5769493f400173", "ea67585ca902a0be5bff",
))

_PHYSICAL_SINKS = {
    _READER: "9c589d8ff7d8d12f697e",
    "nora.infra.sql.social_stream.SqlSocialStreamStore.held_elsewhere": "3be1ac3b05d32f73b84e",
    "nora.infra.sql.fetched_pages.SqlFetchedPageStore.purge_expired": "cd3f6b6f8d9ccd5c362d",
    "nora.app.social_expiry.StoryMediaExpiry._delete": "bca4de298cfdcd79caa9",
    "nora.social.adapters.tools.web._web_fetch__guards": "19823540f236ad5cb57a",
    "nora.music.adapters.store.SqlMusicStore.key_in_use": "c88a6d3d0b5507f9f557",
    "nora.music.app.fetching.Fetching._drop": "ae797638c96f1826f41d",
    "nora.media.adapters.file_uploads.SqlFileUploads.held_elsewhere": "acfcad60962b901a2dad",
    "nora.media.app.file_uploads.LapsedFiles._let_go": "8a829719e5fe0ef42324",
    "nora.media.adapters.small_copy_store.SqlSmallCopies.leaving": "8a47d3af6af0e61088b0",
}
_DIRECT = Counter({
    (_READER, "nora.infra.sql.social_stream.SqlSocialStreamStore.held_elsewhere"): 1,
    (_READER, "nora.infra.sql.fetched_pages.SqlFetchedPageStore.purge_expired"): 1,
    (_READER, "nora.music.adapters.store.SqlMusicStore.key_in_use"): 1,
    (_READER, "nora.media.adapters.file_uploads.SqlFileUploads.held_elsewhere"): 1,
    (_READER, "nora.media.adapters.small_copy_store.SqlSmallCopies.leaving"): 1,
    (_READER, "nora.infra.sql.unit_erasure._alone"): 1,
})
_PORTS = Counter({
    ("held_elsewhere", "nora.app.social_expiry.StoryMediaExpiry._delete"): 1,
    ("held_elsewhere", "nora.media.app.file_uploads.LapsedFiles._let_go"): 1,
    ("key_in_use", "nora.music.app.fetching.Fetching._drop"): 1,
    ("purge_expired", "nora.social.adapters.tools.web._web_fetch__guards"): 1,
})


#: The names a store offers that read under, wherever it is called from.
_PORT_NAMES = ("held_elsewhere", "purge_expired", "key_in_use")


def _port_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Attribute):
        return node.attr
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "getattr" and len(node.args) > 1
            and isinstance(node.args[1], ast.Constant)):
        return node.args[1].value
    return None


def _require_supplied_key(reader: ast.AST) -> None:
    nodes = _scoped_nodes(reader)
    assignments = {target.id: node.value for node in nodes if isinstance(node, ast.Assign)
                   for target in node.targets if isinstance(target, ast.Name)}
    expected = {
        "wanted": "sorted(set(shas))",
        "keys": 'sa.func.unnest(sa.literal(wanted, type_=pg.ARRAY(sa.Text)))'
                '.table_valued("k").render_derived()',
        "k": "keys.c.k",
        "rows": "await conn.execute(sa.select(k).select_from(keys).where(held))",
    }
    for name, shape in expected.items():
        assert _fingerprint(assignments[name]) == _fingerprint(ast.parse(shape, mode="eval").body)
    calls = Counter(_fingerprint(node) for node in nodes if isinstance(node, ast.Call))
    assert all(calls[site.fingerprint] == 1 for site in BLOB_CUSTODY_SITES)


def _require_boundary(modules: list[tuple[str, str, ast.Module]]) -> None:
    direct: Counter[tuple[str, str]] = Counter()
    ports: Counter[tuple[str, str]] = Counter()
    bodies = {}
    for module, package, tree in modules:
        direct.update(_references(module, package, tree, {_READER}))
        for owner, symbol in [(tree, "<module>"), *_symbols(tree)]:
            name = f"{module}.{symbol}"
            if name in _PHYSICAL_SINKS:
                bodies[name] = owner_fingerprint(owner)
            if name == _READER:
                _require_supplied_key(owner)
            for node in _scoped_nodes(owner):
                if (port := _port_name(node)) in _PORT_NAMES:
                    ports[port, name] += 1
    assert direct == _DIRECT
    assert ports == _PORTS
    assert bodies == _PHYSICAL_SINKS


@cache
def require_blob_custody_boundary() -> None:
    _require_boundary(production_modules((*_PORT_NAMES, "getattr")))


def test_blob_custody_returns_supplied_keys_to_deletion_only():
    require_blob_custody_boundary()


def test_blob_custody_refuses_extra_payload_or_caller():
    modules = production_modules((*_PORT_NAMES, "getattr"))
    modified = []
    for module, package, tree in modules:
        if module == _MODULE:
            source = ast.unparse(tree)
            changed = source.replace("sa.select(k)", "sa.select(k, MESSAGES.c.body)")
            assert changed != source
            tree = ast.parse(changed)
        modified.append((module, package, tree))
    with pytest.raises(AssertionError):
        _require_boundary(modified)
    caller = ast.parse("from nora.infra.sql.blob_refs import held_elsewhere\n"
                       "read_keys = held_elsewhere")
    with pytest.raises(AssertionError):
        _require_boundary([*modules, ("nora.synthetic", "nora", caller)])
