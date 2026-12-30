"""Raw historical images stay inside the reviewed restore transaction."""

import ast
from collections import Counter
from collections.abc import Callable
from functools import cache
from importlib.util import resolve_name
from pathlib import Path

import pytest

from tests.architecture.graph_reader_scan import (
    Site,
    _fingerprint,
    _scoped_nodes,
    _symbols,
    owner_fingerprint,
)
from tests.architecture.graph_reader_sources import reader_source_modules

_ROOT = Path(__file__).resolve().parents[2]
_HISTORY = "nora.infra.sql.history"
_COPY = "nora.infra.sql.snapshot_at"
_SEED = f"{_COPY}.seed"
_AS_OF = f"{_HISTORY}.as_of"
_APPEND_ONLY = f"{_HISTORY}.append_only_as_of"
_BUILDER = f"{_HISTORY}._history_as_of"
_IDENTITIES = f"{_HISTORY}.message_ids_as_of"
_COPY_HISTORY = f"{_COPY}._copy_history"
_TRIM = "nora.subject.sandbox_trial.trim_trial"
_SAVED = "nora.subject.saved_state.rewind_saved_state"
_HEADS = "nora.subject.saved_state._head_keys"
_NOT_HELD = "nora.subject.saved_state.drop_what_no_restore_holds"
_PREPARE_SAVED = "evals.window_stimulus.prepare_saved_state"
_VERIFY = "nora.subject.sandbox_trial.verify_trial_cut"
_GATE = "nora.subject.sandbox_trial._gate"
_REGISTRATION = "nora.subject.sandbox_registration"
_TEMPLATES = f"{_REGISTRATION}.RegisteredTemplates"
_REWIND = f"{_TEMPLATES}._rewind_one"
_SURVEY = "nora.subject.sandbox_registration.RegisteredTemplates.survey_moments"
_PREPARE = "nora.subject.sandbox_registration.RegisteredTemplates._prepare_indexes"
_SURVEY_GATE = "nora.subject.sandbox_trial._survey_gate"
_FK_ROWS = "nora.subject.trial_foreign_keys.foreign_key_orphans"
_INDEXES = "nora.subject.trial_time_gate.prepare_rewind_indexes"
_CUT_GATE = "nora.subject.trial_time_gate.future_rows"
_FK_GATE = "nora.subject.trial_foreign_keys.require_no_orphans"
_DELETE_ACTIONS = "nora.subject.trial_foreign_keys.apply_delete_actions"
_MOBILITY_PRUNE = "nora.subject.sandbox_trial._prune_mobility"
_MOMENT_SEAL = Site(_REGISTRATION, "_seal_moment.seal", "2cb9e6b30096e584701e")
_STAGED_KEY_PROBE = Site(
    "nora.subject.sandbox_trial", "_stage_clock_updates", "e932074220c9e0ecedfe",
)

TRUSTED_COPY_SITES = frozenset({
    Site(_HISTORY, "as_of", "e868e59758541bc1a232"),
    Site(_HISTORY, "_history_as_of", "61ad2f32b3719afac4cb"),
    Site(_HISTORY, "append_only_as_of", "3bec9617efc3826fa849"),
    Site(_COPY, "_copy_history", "ee9c01ec8c5ffb001eb3"),
})
IDENTITY_SITE = Site(_HISTORY, "message_ids_as_of", "e5b8b185f174866c6f78")
HISTORY_SPLIT_SOURCE = Site(_HISTORY, "as_of", "e868e59758541bc1a232")

_REFERENCES = Counter({
    (_AS_OF, _SEED): 1,
    (_APPEND_ONLY, _SEED): 1,
    (_COPY_HISTORY, _SEED): 1,
    (_BUILDER, _AS_OF): 1,
    (_BUILDER, _IDENTITIES): 1,
    (_BUILDER, "nora.subject.sandbox_trial._stage"): 1,
    (_BUILDER, "nora.subject.sandbox_trial._stage_clock_updates"): 1,
    (_TRIM, _REWIND): 1,
    (_TRIM, _PREPARE_SAVED): 1,
    (_SAVED, _PREPARE_SAVED): 1,
    (_HEADS, _SAVED): 2,
    (_DELETE_ACTIONS, _SAVED): 1,
    (_FK_GATE, _SAVED): 1,
    (_INDEXES, _PREPARE): 1,
    (_VERIFY, "evals.runner.Runner.setup"): 1,
    (_VERIFY, f"{_TEMPLATES}._measure_and_seal"): 1,
    (_CUT_GATE, _GATE): 1,
    (_SURVEY_GATE, _TRIM): 1,
    (_CUT_GATE, _SURVEY_GATE): 1,
    (_FK_ROWS, _SURVEY_GATE): 1,
    (_FK_ROWS, _FK_GATE): 1,
    (_FK_GATE, _GATE): 1,
    (_DELETE_ACTIONS, "nora.subject.sandbox_trial._trim"): 1,
    (_MOBILITY_PRUNE, "nora.subject.sandbox_trial._trim"): 1,
    (_SEED, "nora.app.cli.cmd_snapshot"): 1,
    (_SEED, "nora.subject.sandbox_restore.sandbox_as_of"): 1,
})
_TRUSTED_REFERENCES = {target for target, _ in _REFERENCES}

# These bodies establish custody, including the empty and different target,
# source read-only transaction, insert-only sink, and pre-exposure reacquisition.
_COPY_BODIES = {
    _TRIM: "15fc1b07a9ceb0a160d8",
    _SAVED: "90bc34f6fea5de32e1f2",
    _HEADS: "c3e048f8a5a97f58c614",
    _NOT_HELD: "c3122bf3914c8f65d83d",
    _PREPARE_SAVED: "488a6214e22c692bf339",
    _VERIFY: "a3d840050ee2b1fbb5d1",
    _GATE: "dada280ba5bb4d8e392d",
    _REWIND: "2e40344388fb5a62934b",
    f"{_REGISTRATION}._seal_moment": "3b1a5597c72a0dd239a4",
    f"{_REGISTRATION}._vacuum_moment": "6bffd68e579d10aac200",
    f"{_TEMPLATES}._measure_and_seal": "6ff21227a78acb3076a3",
    f"{_TEMPLATES}._ready_kept_moment": "d6ecbd62b0cac6bb3d93",
    f"{_TEMPLATES}.moment_verified_at_build": "816b6da6e7f61fe90607",
    f"{_TEMPLATES}._remember_gate": "24b320f83c6e12193593",
    f"{_TEMPLATES}._kept_moment_chain": "be978a42db3799cb6f87",
    _SURVEY: "f4c8f9be57fd0014949c",
    _PREPARE: "66f8f613668c0e777057",
    _SURVEY_GATE: "4a6086f4e7c161e32b9e",
    "nora.subject.sandbox_trial._trim": "0c0f721162d482ab197a",
    "evals.runner.Runner.prepare_moments": "cdd46fe332f9dd15089b",
    "evals.runner.Runner._moment_templates": "3a11bad7907acf2f8814",
    # Shared setup owns rewind and cut verification. Restore still gates composition on setup.
    "evals.runner.Runner._restore": "5f38e95596bf3f7e6f42",
    "evals.runner.Runner.setup": "ed5e1974aac6452dd169",
    _AS_OF: "04e4cf33f9945aea1ded",
    _APPEND_ONLY: "b8c9489274fe981f2964",
    _BUILDER: "55b7635e8c9ed562012b",
    _COPY_HISTORY: "2bfda08cbcb5c0ec7944",
    _SEED: "27b8100901e211582bf5",
    f"{_COPY}._refuse_a_target_that_holds_rows": "6be197e48a8a8de9bfa0",
    "nora.app.cli.cmd_snapshot": "d4ccb7d76a2cfbc0f559",
    "nora.subject.sandbox_restore.sandbox_as_of": "5af174219884454173b5",
}


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (parent := _dotted(node.value)):
        return f"{parent}.{node.attr}"
    return ""


def _references(
    module: str, package: str, tree: ast.Module, targets: set[str] | None = None,
) -> Counter[tuple[str, str]]:
    targets = _TRUSTED_REFERENCES if targets is None else targets
    imports: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            origin = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                imported = imports.setdefault(alias.asname or alias.name, set())
                imported.add(f"{origin}.{alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                imported = imports.setdefault(alias.asname or root, set())
                imported.add(alias.name if alias.asname else root)
    references: Counter[tuple[str, str]] = Counter()
    for owner, symbol in [(tree, "<module>"), *_symbols(tree)]:
        for node in _scoped_nodes(owner):
            ref = _dotted(node)
            if (isinstance(node, ast.Call) and _dotted(node.func) == "getattr"
                    and len(node.args) > 1):
                member = node.args[1]
                if isinstance(member, ast.Constant) and isinstance(member.value, str):
                    ref = f"{_dotted(node.args[0])}.{member.value}"
                elif bound := _dotted(node.args[0]):
                    ref = f"{bound}.*"
            if not ref or not isinstance(getattr(node, "ctx", ast.Load()), ast.Load):
                continue
            root, suffix = ref.split(".", maxsplit=1) if "." in ref else (ref, "")
            candidates = {f"{module}.{ref}"} | {
                f"{origin}.{suffix}" if suffix else origin for origin in imports.get(root, ())
            }
            matched = targets & candidates
            if ref.endswith(".*"):
                matched |= {target for target in targets
                            if f"{target.rpartition('.')[0]}.*" in candidates}
            for target in matched:
                references[target, f"{module}.{symbol}"] += 1
    return references


def _check_identity_projection(node: ast.AST) -> None:
    calls = [part for part in _scoped_nodes(node) if isinstance(part, ast.Call)]
    projection, = [call for call in calls if isinstance(call.func, ast.Attribute)
                   and call.func.attr == "with_only_columns"]
    expected = ast.parse('image["id"].as_integer()', mode="eval").body
    assert len(projection.args) == 1 and not projection.keywords
    assert _fingerprint(projection.args[0]) == _fingerprint(expected)
    # Bind the narrowed statement and its platform/room conditions to the actual executor.
    assert _fingerprint(node) == "a9c5cfe2409e5f06bbdc"


@cache
def production_modules(needles: tuple[str, ...]) -> list[tuple[str, str, ast.Module]]:
    modules = []
    for module, (source, tree) in reader_source_modules(_ROOT).items():
        if module.startswith("nora.testing.") or not any(needle in source for needle in needles):
            continue
        package = module.rpartition(".")[0]
        modules.append((module.removesuffix(".__init__"), package, tree))
    return modules


@cache
def require_trusted_restore_copy_boundary() -> None:
    references: Counter[tuple[str, str]] = Counter()
    bodies = {}
    names = (*_COPY_BODIES, *_TRUSTED_REFERENCES, _IDENTITIES)
    needles = (*sorted({name.rsplit(".", 1)[-1] for name in names}), "getattr")
    for module, package, tree in production_modules(needles):
        references.update(_references(module, package, tree))
        for node, symbol in _symbols(tree):
            name = f"{module}.{symbol}"
            if name in _COPY_BODIES:
                bodies[name] = owner_fingerprint(node)
            if name == _IDENTITIES:
                _check_identity_projection(node)
    assert references == _REFERENCES
    assert bodies == _COPY_BODIES


def require_trial_cut_proof(site: Site, entry: dict, load: Callable[[str], str | None]) -> None:
    symbol = f"{site.module}.{site.symbol}"
    assert site == _MOMENT_SEAL or symbol in {_SAVED, _HEADS, _NOT_HELD} or (
        site.module in {
            "nora.subject.sandbox_trial", "nora.subject.trial_time_gate",
            "nora.subject.trial_foreign_keys",
        }
    ), site
    count = 2 if site == _STAGED_KEY_PROBE else 1
    assert entry["guard"] == "excused" and entry["count"] == count, site
    owners = {
        sym: owner_fingerprint(node) for node, sym in _symbols(ast.parse(load(site.module) or ""))
    }
    assert owners.get(site.symbol) == entry["owner"], site
    require_trusted_restore_copy_boundary()


def trial_cut_discoveries(
    rows: dict[Site, dict], old: dict[Site, dict], load: Callable[[str], str | None],
) -> Counter[Site]:
    found: Counter[Site] = Counter()
    for site, entry in rows.items():
        if entry.get("excuse") == "trusted-trial-cut" and site not in old:
            require_trial_cut_proof(site, entry, load)
            found[site] = entry["count"]
    return found



def test_trusted_restore_copier_has_exact_callers_and_an_isolated_sink():
    require_trusted_restore_copy_boundary()


def test_trusted_restore_copier_detects_an_aliased_new_caller():
    source = """
from nora.infra.sql.history import as_of as hold

def read_for_model():
    return hold
"""
    assert _references("nora.extra", "nora", ast.parse(source)) == {
        (_AS_OF, "nora.extra.read_for_model"): 1,
    }


def test_restore_parity_projection_rejects_content():
    path = _ROOT / "nora/infra/sql/history.py"
    source = path.read_text().replace('with_only_columns(image["id"].as_integer())',
                                      'with_only_columns(image["id"].as_integer(), image["body"])')
    node, = [node for node, name in _symbols(ast.parse(source)) if name == IDENTITY_SITE.symbol]
    with pytest.raises(AssertionError):
        _check_identity_projection(node)
