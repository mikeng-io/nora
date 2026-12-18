import ast
import re

import pytest

from nora.infra.social.results import NOTHING_FOUND
from nora.memory.adapters.tools.wake import WAKE_VERB_NAMES
from nora.testing import FakeSocialProvider
from tests.test_tool_surface_policy import (
    _DASHES,
    _NON_LATIN_RUN,
    LEVEL_CEILINGS,
    _model_facing_docstrings,
    test_the_opening_paragraph_is_an_l1,
)
from tests.tool_view import (
    _helper_closure_params,
    _tool_view,
    _tuple_bound_helper,
    _wake_specs,
)
from tests.unit.test_instagram_read_tool import _tools as _instagram_tools
from tests.unit.test_instagram_read_tool import persons as persons
from tests.unit.test_linkedin_tools import _tools as _live_tools

# ---- "a Level 3 status has a result `note`" -----------------

# Every `ast.Return` of a Level 3 `three_state` tool's OWN closure is classified: (a) a dict literal
# with a `note` (a dynamic `status` rejects a missing or empty one); (b) `dict(NAME)`/`NAME` of a
# constant dict, module or builder-local; (c) `_with_note(out, NOTES)`, `out` verified.

# (d) a bare `NAME` given its `note` by a DIRECT SIBLING assignment before the `return`; (e) a
# name, or a dict spreading one, bound only to awaited `*.read(...)` or note-bearing values,
# failing closed otherwise; (f) `_link_redirect(...)`, trusted by CONTRACT (`nothing_found` + note).

# For (a)/(b)/(d)/(f) the `note` must be PROVABLY non-empty on EVERY return. For (c)/(e) the
# REACHABLE statuses are a per-tool declaration (`_DELEGATE_REACHABLE_STATUSES`), not what an
# unrelated return proves. A return fitting no shape fails.

# A no-argument module-level helper is followed ONE level (a refactored literal return).
# `message_send` is Level 2 and falls outside this Level 3 check.

# NOT caught: whether `SocialBridgeClient._read` or `render._search` actually RETURN the note this
# test trusts, a different module's flow (guarded by their own bridge-client and search-tool tests),
# which this static pass over `nora/agent/tools.py` deliberately does not read.


#: Reachable delegate statuses for the static check. The live social pair uses
#: its actual dispatch below because its delegates depend on the resolved network.
_DELEGATE_REACHABLE_STATUSES: dict[str, frozenset[str]] = {
    "graph_read": frozenset({"ok", "partial", "nothing_found", "unavailable"}),
}


def _level3_three_state_tools() -> list[str]:
    from nora.agent.catalog.entries import NATIVE_TOOLS

    return sorted(
        n for n, spec in NATIVE_TOOLS.items()
        if spec.level == 3 and spec.output_contract == "three_state"
    )


#: A tool's own hedge on its note contract: "Anything but `X` carries a
#: note" narrows the universal claim to every listed status except `X`.
_EXCEPTION_RE = re.compile(r"Anything but `(\w+)` carries a")


def _required_statuses(doc: str) -> set[str]:
    """List statuses that the tool description promises to annotate."""
    from nora.agent.ports import OUTPUT_STATUSES

    idx = doc.find("`status`")
    assert idx != -1, f"no `status` contract sentence in: {doc[:200]!r}"
    window = doc[idx:]
    end = window.find("\n\n")
    if end != -1:
        window = window[:end]
    bare_anchor = re.match(r"`status`:\s*", window)
    if bare_anchor:
        # The "Returns `status`: ok, refused or unavailable, with a `note`" shape (`remind`) is BARE
        # words, so a backtick scan would miss it. Scoped to the clause before ", with a `note`" so
        # it cannot swallow prose such as "the prompt was `refused`".
        clause = window[bare_anchor.end():]
        clause = clause.split(", with a")[0].split(".")[0]
        listed = {w for w in re.findall(r"[a-z_]+", clause) if w in OUTPUT_STATUSES}
    else:
        # The backtick-quoted shapes ("`status` is `ok`, `nothing_found`... or `refused`.",
        # image_create's bulleted list): only a BACKTICKED word counts as a listed status, so
        # ordinary prose ("the prompt was refused") is not read as a fourth status.
        listed = {
            w for w in re.findall(r"`([a-z_]+)`", window) if w in OUTPUT_STATUSES
        }
    assert listed, f"no status words (of {sorted(OUTPUT_STATUSES)}) found in {window!r}"
    excepted = set(_EXCEPTION_RE.findall(doc))
    return listed - excepted


def _local_closures(fn: ast.AST) -> dict[str, ast.AST]:
    """Nested `def`s in `fn`'s own body, followed only to prove a `note` value non-empty."""
    return {
        node.name: node for node in ast.iter_child_nodes(fn)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _dict_has_note(node: ast.Dict) -> bool:
    return any(isinstance(k, ast.Constant) and k.value == "note" for k in node.keys)


def _dict_has_status_key(node: ast.Dict) -> bool:
    return any(isinstance(k, ast.Constant) and k.value == "status" for k in node.keys)


def _dict_status_literal(node: ast.Dict) -> str | None:
    for key, value in zip(node.keys, node.values, strict=True):
        if (isinstance(key, ast.Constant) and key.value == "status"
                and isinstance(value, ast.Constant) and isinstance(value.value, str)):
            return value.value
    return None


def _dict_is_passthrough(node: ast.Dict) -> bool:
    """Whether a dict spreads a source whose status cannot be read statically."""
    return any(k is None for k in node.keys)


def _spread_source(node: ast.Dict) -> ast.expr | None:
    """Read the first unpacked value from a passthrough dictionary."""
    for k, v in zip(node.keys, node.values, strict=True):
        if k is None:
            return v
    return None


def _notes_mapping_keys(node: ast.Dict) -> frozenset[str] | None:
    """Read the status keys of a mapping whose notes are verifiably nonempty."""
    from nora.agent.ports import OUTPUT_STATUSES

    if _dict_has_status_key(node):
        return None
    return frozenset(
        k.value for k in node.keys
        if isinstance(k, ast.Constant) and isinstance(k.value, str) and k.value in OUTPUT_STATUSES
    )


def _resolve_nonempty_str(
    expr: ast.expr, assigns: dict[str, ast.expr], depth: int = 0,
    local_funcs: dict[str, ast.AST] | None = None,
) -> bool | None:
    """`True`: provably non-empty string. `False`: provably not. `None`: unproven, never a pass."""
    # `local_funcs` (nested closures of the SAME tool) lets a note built by calling one be followed.
    if depth > 5:
        return None
    if isinstance(expr, ast.Constant):
        if isinstance(expr.value, str):
            return expr.value != ""
        return False
    if isinstance(expr, ast.JoinedStr):  # an f-string
        return True
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        # String concatenation only ever ADDS length, so one side provably
        # non-empty is enough -- needed for `remind`'s note, "Say back the
        # moment..." + (" Say the limit too..." if rule is not None else

        # ""), whose right side is a conditional this does not evaluate.
        left = _resolve_nonempty_str(expr.left, assigns, depth + 1, local_funcs)
        right = _resolve_nonempty_str(expr.right, assigns, depth + 1, local_funcs)
        if left is True or right is True:
            return True
        if left is False and right is False:
            return False
        return None
    if isinstance(expr, ast.IfExp):
        body = _resolve_nonempty_str(expr.body, assigns, depth + 1, local_funcs)
        orelse = _resolve_nonempty_str(expr.orelse, assigns, depth + 1, local_funcs)
        if body is True and orelse is True:
            return True
        if body is False and orelse is False:
            return False
        return None
    if isinstance(expr, ast.Name):
        rhs = assigns.get(expr.id)
        if rhs is None:
            return None
        return _resolve_nonempty_str(rhs, assigns, depth + 1, local_funcs)
    if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)
            and expr.func.attr == "get" and len(expr.args) == 2):
        # `{...}.get(key, default)` -- image_create's `note = {"quota":
        # "...", ...}.get(reason, "I can't make images right now...")`.
        mapping = expr.func.value
        if isinstance(mapping, ast.Name):
            mapping = assigns.get(mapping.id)
        if isinstance(mapping, ast.Dict) and not _dict_is_passthrough(mapping):
            values = [
                _resolve_nonempty_str(v, assigns, depth + 1, local_funcs) for v in mapping.values
            ]
            default = _resolve_nonempty_str(expr.args[1], assigns, depth + 1, local_funcs)
            if all(v is True for v in values) and default is True:
                return True
            if default is False:
                return False
        return None
    if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
            and local_funcs and expr.func.id in local_funcs and not expr.keywords):
        # A call to a NESTED closure of the same tool (`image_create`'s `_made_note(...)`) is
        # followed with parameters substituted: `True` only if EVERY return path is provably
        # non-empty (we cannot know which branch runs), `False` only if every one is empty.
        target = expr.func.id
        fn = local_funcs[target]
        params = [a.arg for a in fn.args.args]
        if len(params) == len(expr.args) and not fn.args.kwonlyargs:
            subst = {**assigns, **dict(zip(params, expr.args, strict=True))}
            returns = [r for r in _own_returns(fn) if r.value is not None]
            if returns:
                results = [
                    _resolve_nonempty_str(r.value, subst, depth + 1, local_funcs)
                    for r in returns
                ]
                if all(r is True for r in results):
                    return True
                if all(r is False for r in results):
                    return False
        return None
    return None


def _dict_note_status(
    node: ast.Dict, assigns: dict[str, ast.expr], local_funcs: dict[str, ast.AST] | None = None,
) -> bool | None:
    """Check for a note and distinguish a proven empty value from an opaque value."""
    if not _dict_has_note(node):
        return False
    note_expr = next(
        v for k, v in zip(node.keys, node.values, strict=True)
        if isinstance(k, ast.Constant) and k.value == "note"
    )
    return _resolve_nonempty_str(note_expr, assigns, 0, local_funcs)


def _resolve_dict_note_ok(
    node: ast.Dict, assigns: dict[str, ast.expr], local_funcs: dict[str, ast.AST] | None = None,
) -> bool:
    return _dict_note_status(node, assigns, local_funcs) is True


def _own_returns(fn: ast.AST) -> list[ast.Return]:
    """Every `ast.Return` belonging to `fn` ITSELF, never a nested closure's."""
    out: list[ast.Return] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Return):
                out.append(child)
                continue
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            visit(child)

    visit(fn)
    return out


def _local_assigns(fn: ast.AST) -> dict[str, ast.expr]:
    """name -> its latest own-body RHS (an `Assign`/`AnnAssign`), to resolve a `note` variable."""
    out: dict[str, ast.expr] = {}

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if (isinstance(child, ast.Assign) and len(child.targets) == 1
                    and isinstance(child.targets[0], ast.Name)):
                out[child.targets[0].id] = child.value
            elif (isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name)
                    and child.value is not None):
                out[child.target.id] = child.value
            visit(child)

    visit(fn)
    return out


def _all_assigns(fn: ast.AST) -> dict[str, list[ast.expr]]:
    """Collect every assignment to each name in the current function."""
    out: dict[str, list[ast.expr]] = {}

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if (isinstance(child, ast.Assign) and len(child.targets) == 1
                    and isinstance(child.targets[0], ast.Name)):
                out.setdefault(child.targets[0].id, []).append(child.value)
            elif (isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name)
                    and child.value is not None):
                out.setdefault(child.target.id, []).append(child.value)
            visit(child)

    visit(fn)
    return out


def _enclosing_blocks(fn: ast.AST) -> dict[int, list[ast.stmt]]:
    """Map each statement to the block that contains it."""
    out: dict[int, list[ast.stmt]] = {}

    def walk(body: list[ast.stmt]) -> None:
        for stmt in body:
            out[id(stmt)] = body
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            for field in ("body", "orelse", "finalbody"):
                child = getattr(stmt, field, None)
                if isinstance(child, list) and child:
                    walk(child)
            for h in getattr(stmt, "handlers", None) or []:
                walk(h.body)

    body = getattr(fn, "body", None)
    if isinstance(body, list):
        walk(body)
    return out


def _note_assigned_before(
    var: str, ret: ast.Return, blocks: dict[int, list[ast.stmt]],
) -> list[ast.expr]:
    """Find earlier note assignments in the return statement's own block."""
    block = blocks.get(id(ret))
    if block is None:
        return []
    idx = block.index(ret)
    out: list[ast.expr] = []
    for stmt in block[:idx]:
        if isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                if (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name)
                        and t.value.id == var and isinstance(t.slice, ast.Constant)
                        and t.slice.value == "note"):
                    out.append(stmt.value)
    return out


def _is_backend_read_call(expr: ast.expr) -> bool:
    """Recognize an awaited read or relay call."""
    if isinstance(expr, ast.Await):
        expr = expr.value
    return (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)
            and (expr.func.attr == "read" or (
                expr.func.attr == "send" and isinstance(expr.func.value, ast.Name)
                and expr.func.value.id == "relay"
            )))


def _verify_passthrough_binding(
    var: str, *, all_assigns: dict[str, list[ast.expr]], constants: dict[str, ast.Dict],
    assigns: dict[str, ast.expr], local_funcs: dict[str, ast.AST] | None,
) -> str | None:
    """Check that every assignment to the value preserves the note contract."""
    bindings = all_assigns.get(var)
    if not bindings:
        return f"{var!r} has no local assignment this test can verify (a parameter?)"
    for b in bindings:
        if _is_backend_read_call(b):
            continue
        if (isinstance(b, ast.Dict) and not _dict_is_passthrough(b)
                and _dict_status_literal(b) is not None):
            if _resolve_dict_note_ok(b, assigns, local_funcs):
                continue
            return f"bound to a dict literal with no non-empty note: {ast.unparse(b)[:60]}"
        if (isinstance(b, ast.Call) and isinstance(b.func, ast.Name) and b.func.id == "dict"
                and len(b.args) == 1 and isinstance(b.args[0], ast.Name)):
            const = constants.get(b.args[0].id)
            if (const is not None and _dict_status_literal(const) is not None
                    and _resolve_dict_note_ok(const, assigns, local_funcs)):
                continue
            return f"bound to dict(...) of an unresolved name: {ast.unparse(b)[:60]}"
        return f"bound to an unverified expression: {ast.unparse(b)[:60]}"
    return None


def _classify_value(
    value: ast.expr, *, constants: dict[str, ast.Dict], functions: dict[str, ast.AST],
    assigns: dict[str, ast.expr], all_assigns: dict[str, list[ast.expr]],
    ret: ast.Return, blocks: dict[int, list[ast.stmt]],
    local_funcs: dict[str, ast.AST] | None = None, allow_helper: bool = True,
) -> list[tuple]:
    """Classify a return expression by its status and note guarantees."""
    # (f) `_link_redirect(owner, claim, link_input)` -- `nora.agent.
    # link_owners.redirect`, recognised by name (see the module comment):
    # its contract is a fixed literal status and a note that is never empty

    # by construction, checked once at `LinkClaim` build time, not per call
    # site here.
    if (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
            and value.func.id == "_link_redirect"):
        return [("literal", "nothing_found", True)]
    # (a) a dict literal carrying a LITERAL `status` key, whether or not it
    # also spreads something alongside it (`social_fetch`'s
    # `{"status": "ambiguous", **_asked_about(spoken), "note": ...}`: the

    # spread adds a field, the status is still the tool's own literal).
    if isinstance(value, ast.Dict):
        status = _dict_status_literal(value)
        if status is not None:
            return [("literal", status, _resolve_dict_note_ok(value, assigns, local_funcs))]
    # (e) a dict literal with NO literal `status`, spreading one in instead
    # (`social_fetch`'s `{**out, "person": name}`) -- a passthrough.
    if isinstance(value, ast.Dict) and _dict_is_passthrough(value):
        source = _spread_source(value)
        if isinstance(source, ast.Name):
            reason = _verify_passthrough_binding(
                source.id, all_assigns=all_assigns, constants=constants,
                assigns=assigns, local_funcs=local_funcs,
            )
            if reason is not None:
                return [("bad", f"passthrough spread of {source.id!r}, {reason}")]
            return [("delegate", frozenset())]
        return [("bad", f"passthrough spread of a non-name expression: {ast.unparse(value)[:80]}")]
    # A dict literal with neither a literal nor a spread `status`: a
    # DYNAMIC status this file cannot match against the listed statuses
    # either way (`remind`'s `{"status": rule.outcome, "note": rule.note}`),

    # still required to carry a `note` key that is not provably empty.
    if isinstance(value, ast.Dict):
        if _dict_has_status_key(value):
            note_status = _dict_note_status(value, assigns, local_funcs)
            if note_status is False:
                return [(
                    "bad",
                    f"dynamic-status dict has no non-empty note: {ast.unparse(value)[:80]}",
                )]
            return [("skip",)]
        return [("bad", f"dict literal with no `status` key: {ast.unparse(value)[:80]}")]
    return _classify_expression(
        value, constants=constants, functions=functions, assigns=assigns,
        all_assigns=all_assigns, ret=ret, blocks=blocks, local_funcs=local_funcs,
        allow_helper=allow_helper,
    )


def _classify_expression(
    value: ast.expr, *, constants: dict[str, ast.Dict], functions: dict[str, ast.AST],
    assigns: dict[str, ast.expr], all_assigns: dict[str, list[ast.expr]],
    ret: ast.Return, blocks: dict[int, list[ast.stmt]],
    local_funcs: dict[str, ast.AST] | None, allow_helper: bool,
) -> list[tuple]:
    """Classify named values and helper calls after handling dictionary returns."""
    # (c) `_with_note(x, MAPPING)`.
    if (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
            and value.func.id == "_with_note" and len(value.args) == 2):
        out_arg = value.args[0]
        if isinstance(out_arg, ast.Name):
            reason = _verify_passthrough_binding(
                out_arg.id, all_assigns=all_assigns, constants=constants,
                assigns=assigns, local_funcs=local_funcs,
            )
            if reason is not None:
                return [("bad", f"_with_note(...)'s first argument {out_arg.id!r}, {reason}")]
        mapping_arg = value.args[1]
        mapping = constants.get(mapping_arg.id) if isinstance(mapping_arg, ast.Name) else None
        keys = _notes_mapping_keys(mapping) if mapping is not None else None
        if keys is not None:
            return [("delegate", keys)]
        return [("bad", f"_with_note(...) with an unresolved mapping: {ast.unparse(value)[:80]}")]
    # (b) `dict(NAME)`.
    if (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
            and value.func.id == "dict" and len(value.args) == 1
            and isinstance(value.args[0], ast.Name)):
        const = constants.get(value.args[0].id)
        if const is not None:
            status = _dict_status_literal(const)
            if status is not None:
                return [("literal", status, _resolve_dict_note_ok(const, assigns, local_funcs))]
        return [("bad", f"dict(...) of an unresolved name: {ast.unparse(value)[:80]}")]
    # (b)/(d)/(e) a bare `Name`.
    if isinstance(value, ast.Name):
        const = constants.get(value.id)
        if const is not None:
            status = _dict_status_literal(const)
            if status is not None:
                return [("literal", status, _resolve_dict_note_ok(const, assigns, local_funcs))]
            return [("bad", f"bare name {value.id!r} is a constant with no literal `status`")]
        rhs = assigns.get(value.id)
        if isinstance(rhs, ast.Dict) and not _dict_is_passthrough(rhs):
            status = _dict_status_literal(rhs)
            if status is not None:
                if _dict_has_note(rhs):
                    return [("literal", status, _resolve_dict_note_ok(rhs, assigns, local_funcs))]
                noted = any(
                    _resolve_nonempty_str(n, assigns, 0, local_funcs) is True
                    for n in _note_assigned_before(value.id, ret, blocks)
                )
                return [("literal", status, noted)]  # shape (d)
            if _dict_has_status_key(rhs):
                note_status = _dict_note_status(rhs, assigns, local_funcs)
                if note_status is False:
                    return [(
                        "bad",
                        f"bare name {value.id!r}: dynamic-status dict has no non-empty note",
                    )]
                return [("skip",)]
        # An opaque local: a function parameter, or the result of an
        # `await ...read(...)` call -- shape (e). Every binding must verify.
        reason = _verify_passthrough_binding(
            value.id, all_assigns=all_assigns, constants=constants,
            assigns=assigns, local_funcs=local_funcs,
        )
        if reason is not None:
            return [("bad", f"bare name {value.id!r}, {reason}")]
        return [("delegate", frozenset())]
    # A module-level helper, followed ONE level; params stay opaque names.
    if (allow_helper and isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
            and value.func.id in functions):
        inner = functions[value.func.id]
        inner_returns = _own_returns(inner)
        if not inner_returns:
            return [("bad", f"helper {value.func.id}() has no return this test can read")]
        inner_blocks = _enclosing_blocks(inner)
        inner_assigns = _local_assigns(inner)
        inner_all_assigns = _all_assigns(inner)
        inner_local_funcs = _local_closures(inner)
        out: list[tuple] = []
        for r in inner_returns:
            if r.value is None:
                return [("bad", f"helper {value.func.id}() has a bare `return`")]
            out.extend(_classify_value(
                r.value, constants=constants, functions=functions,
                assigns=inner_assigns, all_assigns=inner_all_assigns,
                ret=r, blocks=inner_blocks, local_funcs=inner_local_funcs,
                allow_helper=False,
            ))
        return out
    return [("bad", f"unrecognised return shape: {ast.unparse(value)[:80]}")]


#: The write path into her computer's `inbox/`: `computer_import`, for a sent
#: file and a shared file alike, ends in `return await _computer_copy_in(tool,
#: request, take, copied)`, a closure of `build_tool_specs`. Shape (g): such a

#: return is read as the returns it stands for, never trusted: every own
#: return of `_computer_copy_in` except the two that hand back the caller's
#: answers (`<x>.answer`, `copied(...)`); every return of the caller's `take`

#: closure (and of any closure of the tool it hands off to with
#: `return await NAME(...)`), each of which must be `_Stopped(outcome, row,
#: ANSWER)` (ANSWER classified like any return) or `_Inbound(...)` (bytes, no

#: answer); and every return of its `copied` closure. Anything else there is
#: `bad`, fail-closed like the rest.
_COPY_IN = "_computer_copy_in"


def _named_def(root: ast.AST, name: str) -> ast.AST | None:
    return next(
        (n for n in ast.walk(root)
         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name),
        None,
    )


def _copy_in_call(ret: ast.Return) -> ast.Call | None:
    value = ret.value
    if (isinstance(value, ast.Await) and isinstance(value.value, ast.Call)
            and isinstance(value.value.func, ast.Name) and value.value.func.id == _COPY_IN):
        return value.value
    return None


def _expand_copy_in(
    fn: ast.AST, call: ast.Call, functions: dict[str, ast.AST],
) -> tuple[list[tuple[ast.Return, ast.expr, ast.AST]], list[str]]:
    """Follow the result branches of the computer import dispatcher."""
    problems: list[str] = []
    out: list[tuple[ast.Return, ast.expr, ast.AST]] = []
    shared = functions.get(_COPY_IN)
    if shared is None or len(call.args) != 4 or not all(
            isinstance(a, ast.Name) for a in call.args[2:]):
        return [], [f"{_COPY_IN}(...) not readable: {ast.unparse(call)[:80]}"]
    params = [a.arg for a in shared.args.args]  # type: ignore[attr-defined]
    copied_param = params[3] if len(params) == 4 else ""
    for r in _own_returns(shared):
        v = r.value
        if isinstance(v, ast.Attribute) and v.attr == "answer":
            continue  # the caller's `_Stopped` answer, read below
        if (isinstance(v, ast.Call) and isinstance(v.func, ast.Name)
                and v.func.id == copied_param):
            continue  # the caller's `copied`, read below
        if isinstance(v, ast.Name):
            helper = _tuple_bound_helper(shared, v.id, functions)
            if helper is None:
                out.append((r, v, shared))
                continue
            closures = _helper_closure_params(helper[2], helper[0], fn)
            for hr in _own_returns(helper[0]):
                hv = hr.value
                if isinstance(hv, ast.Tuple) and len(hv.elts) > helper[1]:
                    elt = hv.elts[helper[1]]
                    if (isinstance(elt, ast.Call) and isinstance(elt.func, ast.Name)
                            and elt.func.id in closures):
                        continue  # the caller's `copied`, read below
                    out.append((hr, elt, helper[0]))
                else:
                    problems.append(
                        f"{helper[0].name}: a return that is not the "
                        f"{helper[1] + 1}-tuple the call site unpacks"
                    )
            continue
        if v is not None:
            out.append((r, v, shared))
    take_name, copied_name = call.args[2].id, call.args[3].id  # type: ignore[attr-defined]
    take, copied = _named_def(fn, take_name), _named_def(fn, copied_name)
    if take is None or copied is None:
        return [], [f"{_COPY_IN}'s take/copied are not closures of the tool"]
    # `take` may hand off to another closure of the tool (`return await
    # take_shared(ref)`): followed, and held to the same two shapes.
    pending, seen = [take], set()
    while pending:
        step = pending.pop()
        if id(step) in seen:
            continue
        seen.add(id(step))
        for r in _own_returns(step):
            v = r.value
            if (isinstance(v, ast.Await) and isinstance(v.value, ast.Call)
                    and isinstance(v.value.func, ast.Name)):
                inner = _named_def(fn, v.value.func.id)
                if inner is not None:
                    pending.append(inner)
                    continue
            if isinstance(v, ast.Call) and isinstance(v.func, ast.Name):
                if v.func.id == "_Inbound":
                    continue
                if v.func.id == "_Stopped" and len(v.args) == 3:
                    out.append((r, v.args[2], step))
                    continue
            problems.append(f"{take_name}: a return that is neither _Stopped nor _Inbound")
    out += [(r, r.value, copied) for r in _own_returns(copied) if r.value is not None]
    return out, problems


def _check_tool(tool: str, doc: str) -> list[str]:
    """Report where a tool fails to supply a promised result note."""
    fn, functions, constants = _tool_view(tool)
    required = _required_statuses(doc)
    reachable = _DELEGATE_REACHABLE_STATUSES.get(tool, frozenset())

    problems: list[str] = []
    delegate_mapping_keys: list[frozenset[str]] = []

    triples: list[tuple[ast.Return, ast.expr, ast.AST]] = []
    for ret in _own_returns(fn):
        if ret.value is None:
            problems.append("a bare `return` with no value")
            continue
        call = _copy_in_call(ret)
        if call is None:
            triples.append((ret, ret.value, fn))
            continue
        expanded, found = _expand_copy_in(fn, call, functions)
        triples += expanded
        problems += found

    for i, (ret, value, owner) in enumerate(triples):
        # Each value is read in its OWN function's scope: a `take` closure's
        # `answer` resolves among `take`'s assignments, not the tool's.
        assigns, all_assigns = _local_assigns(owner), _all_assigns(owner)
        blocks, local_funcs = _enclosing_blocks(owner), _local_closures(owner)
        for item in _classify_value(
            value, constants=constants, functions=functions,
            assigns=assigns, all_assigns=all_assigns, ret=ret, blocks=blocks,
            local_funcs=local_funcs,
        ):
            kind = item[0]
            if kind == "bad":
                problems.append(f"return #{i}: {item[1]}")
            elif kind == "literal":
                _, status, ok = item
                if status in required and not ok:
                    problems.append(f"return #{i}: status {status!r} has no non-empty note")
            elif kind == "delegate":
                _, mapping_keys = item
                delegate_mapping_keys.append(mapping_keys)
            elif kind == "skip":
                continue
            else:  # pragma: no cover - every branch above sets a known kind
                problems.append(f"return #{i}: unhandled classification {item!r}")

    for mapping_keys in delegate_mapping_keys:
        # Checked only against the declared reachable set and the named backend
        # allowlist, never against a status some unrelated, locally-proven return
        # also carries: input-validation returns say nothing about what the

        # backend can send back.
        missing = sorted((required & reachable) - mapping_keys)
        if missing:
            problems.append(
                f"a delegated return can carry {missing} with no covered note "
                f"(not in its own notes mapping)"
            )
    return problems


async def _live_social_results(tool, persons):
    provider = FakeSocialProvider({
        ("x", "profile"): {"status": "ok"},
        ("x", "search"): {"status": "ok", "posts": []},
        ("linkedin", "search"): NOTHING_FOUND,
    })
    live = _live_tools(provider)[tool]
    unasked = _live_tools(provider, fire_turn=True)[tool]
    if tool == "social_fetch":
        instagram = _instagram_tools(persons, None)[tool]
        return {
            "profile": (await live(platform="x", what="profile", handle="example"), "ok"),
            "no room match": (await instagram(what="profile", person="Unknown"), "nothing_found"),
            "unclaimed link": (await live(link="https://t.co/example"), "unavailable"),
            "shared name": (await instagram(what="profile", person="Ace"), "ambiguous"),
            "unasked": (await unasked(link="https://linkedin.com/in/example/"), "refused"),
        }
    return {
        "posts": (await live(platform="x", query="ferry schedules"), "ok"),
        "no account match": (await live(platform="linkedin", query="Sample Name"), "nothing_found"),
        "bad query": (await live(platform="linkedin", query=""), "unavailable"),
        "unasked": (await unasked(platform="linkedin", query="Sample Name"), "refused"),
    }


@pytest.mark.parametrize("tool", _level3_three_state_tools())
async def test_every_listed_status_returns_a_note(tool: str, request) -> None:
    """§6: "a Level 3 status has a result `note`"."""
    doc = dict(_model_facing_docstrings())[tool]
    if tool in {"social_fetch", "social_search"}:
        results = await _live_social_results(tool, request.getfixturevalue("persons"))
        assert {status for _, status in results.values()} == _required_statuses(doc)
        for case, (result, status) in results.items():
            assert result["status"] == status, (case, result)
            assert isinstance(result.get("note"), str) and result["note"].strip(), (case, result)
    else:
        problems = _check_tool(tool, doc)
        assert not problems, f"{tool}: " + "; ".join(problems)


@pytest.mark.parametrize("name", tuple(WAKE_VERB_NAMES))
def test_the_wake_verb_uses_its_own_catalogue_text_and_level(name):
    import json

    import tiktoken

    offered = _wake_specs()
    assert offered.keys() == WAKE_VERB_NAMES.keys()
    spec = offered[name]
    doc = spec["description"]
    test_the_opening_paragraph_is_an_l1(name, doc)
    sent = json.dumps(spec, ensure_ascii=False)
    assert not any(dash in sent for dash in _DASHES)
    assert len(set(_NON_LATIN_RUN.findall(sent))) <= 1
    metadata = WAKE_VERB_NAMES[name]
    assert metadata.level in LEVEL_CEILINGS
    assert len(tiktoken.get_encoding("cl100k_base").encode(doc)) <= LEVEL_CEILINGS[metadata.level]
    assert all(status in doc for status in ("ok", "refused", "unavailable"))
    assert "your reply promises" not in doc
    assert not _check_tool("graph_commit", doc)
