"""The zone Nora lives in is handed in by whoever builds or calls a part. A zone written into the
code, the process's own or a default in its place answers silently where a wire was forgotten."""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Iterator

from tests.architecture.source_scan import trees

ZONE = "Asia/Hong_Kong"
_NAMES = frozenset({"zone", "timezone", "tz", "tz_name"})
_ENDINGS = ("_zone", "_tz", "_tz_name")
#: The constants that hold a zone for what does not take one yet.
_CONSTANTS = frozenset({"HER_ZONE", "HKT", "_HKT", "LOCAL_TZ"})

#: What each file still has of each kind. It only shrinks, and nothing of memory comes in.
_STANDING = {
    "nora/agent/clock.py": {"process zone": 1},
    "nora/agent/runtime_tools.py": {"process zone": 1},
    "nora/agent/tool_deps.py": {"default": 1},
    "nora/agent/toolkit/files.py": {"named zone": 1},
    "nora/agent/toolkit/interval.py": {"fixed offset": 1},
    "nora/agent/whereis.py": {"named zone": 1},
    "nora/analytics/rollup.py": {"named zone": 1, "default": 1},
    "nora/analytics/units.py": {"named zone": 1, "default": 1},
    "nora/app/fire.py": {"process zone": 1},
    "nora/app/proactive_fire.py": {"process zone": 1},
    "nora/app/report.py": {"fixed offset": 1},
    "nora/app/social_poller.py": {"named zone": 1, "default": 1},
    "nora/config/cognition.py": {"named zone": 1, "default": 1},  # the setting itself
    "nora/config/obs.py": {"named zone": 1, "default": 1},
    "nora/domain/blocks.py": {"process zone": 1},
    "nora/domain/framing.py": {"process zone": 1},
    "nora/domain/prompt.py": {"fixed offset": 1},
    "nora/domain/rollup.py": {"named zone": 1, "fixed offset": 1, "default": 5},
    "nora/domain/rollup_unit.py": {"default": 2},
    "nora/domain/time_text.py": {"named zone": 1},  # what composition hands on for now
    "nora/engagement/live.py": {"process zone": 1},
    "nora/engagement/pipeline.py": {"process zone": 1},
    "nora/infra/sql/mobility.py": {"default": 1},
    "nora/social/app/actions.py": {"named zone": 1},
    "nora/subject/story.py": {"named zone": 1},
}


def _called(node: ast.AST) -> str:
    func = node.func if isinstance(node, ast.Call) else None
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _is_a_zone(default: ast.expr) -> bool:
    """Whether a field's default stands for a zone: not for none, nor for one that is required."""
    if isinstance(default, ast.Constant):
        return bool(default.value)
    return _called(default) not in ("field", "Field") or any(
        given.arg in ("default", "default_factory") for given in default.keywords
    ) or bool(default.args)


def _defaults(node: ast.AST) -> Iterator[str]:
    """The names that a function's parameters or a class's fields give a value of their own."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        args = node.args
        placed = [*args.posonlyargs, *args.args]
        yield from (one.arg for one in placed[len(placed) - len(args.defaults):])
        yield from (one.arg for one, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
                    if default is not None)
    elif isinstance(node, ast.ClassDef):
        yield from (one.target.id for one in node.body
                    if isinstance(one, ast.AnnAssign) and isinstance(one.target, ast.Name)
                    and one.value is not None and _is_a_zone(one.value))


def _found(tree: ast.AST) -> dict[str, int]:
    found: Counter[str] = Counter()
    for node in ast.walk(tree):
        found["named zone"] += (isinstance(node, ast.Constant) and node.value == ZONE) or (
            _called(node) == "ZoneInfo" and any(
                isinstance(one, ast.Constant) and one.value != ZONE for one in node.args))
        if isinstance(node, ast.Call):
            given = [*node.args, *(one.value for one in node.keywords)]
            found["process zone"] += _called(node) == "astimezone" and not given
            found["fixed offset"] += _called(node) == "timezone" and any(
                _called(one) == "timedelta" for one in given)
        found["default"] += sum(
            name in _NAMES or name.endswith(_ENDINGS) for name in _defaults(node))
    return {kind: count for kind, count in found.items() if count}


def test_every_shape_is_found_and_what_is_handed_in_is_not() -> None:
    assert _found(ast.parse(
        'A = ZoneInfo("Asia/Hong_Kong")\n'
        'B = timezone(timedelta(hours=8), "HKT")\n'
        "c = now.astimezone()\n"
        "def d(at, zone=A, *, tz_name=None): ...\n"
        "async def e(*, timezone=A): ...\n"
        "f = lambda tz=A: tz\n"
        "class G:\n    zone: tzinfo = UTC\n    tz: tzinfo = field(default=UTC)\n"
        'def h(*, her_zone=A, zone: ZoneInfo): return zone or ZoneInfo("Europe/London")\n',
    )) == {"named zone": 2, "fixed offset": 1, "process zone": 1, "default": 7}
    assert _found(ast.parse(
        "def d(at=None, *, zone: ZoneInfo): return at.astimezone(zone)\n"
        'c = datetime.now(timezone.utc)\nD = sa.DateTime(timezone=True)\n'
        "class G:\n    zone: tzinfo = field(kw_only=True)\n    tz: str | None = None\n",
    )) == {}


def test_no_part_has_a_zone_of_its_own_but_those_still_to_be_changed() -> None:
    found = {path: kinds for path, tree in trees(*_NAMES, ZONE) if (kinds := _found(tree))}
    assert not [path for path in _STANDING if path.startswith("nora/memory/")]
    assert found == _STANDING, (
        "take the zone from whoever builds or calls it, with no default; where one went, "
        "take it out of _STANDING")


def _constants(tree: ast.AST) -> set[str]:
    """The constants that hold a zone which a module imports or reads off another."""
    return {name for node in ast.walk(tree) for name in (
        [alias.name for alias in node.names] if isinstance(node, ast.ImportFrom)
        else [node.attr] if isinstance(node, ast.Attribute) else [])} & _CONSTANTS


def test_memory_reads_no_constant_that_holds_a_zone() -> None:
    assert _constants(ast.parse("from nora.domain import time_text\ntime_text.HER_ZONE"))
    named = {path: names for path, tree in trees(*_CONSTANTS) if (names := _constants(tree))}
    assert "nora/app/operator_plan.py" in named
    assert not {path: names for path, names in named.items() if path.startswith("nora/memory/")}
