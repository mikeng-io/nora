"""A time that Nora reads is written by `local_time`, which asks for her zone. A place that formats
its own keeps its own zone as well, and that is how UTC stayed in her tools."""

from __future__ import annotations

import ast

from tests.architecture.source_scan import trees

#: What still writes a time by itself, and why it may. It only shrinks.
_STANDING = {
    "nora/agent/clock.py": 1,  # the clock line names the weekday and the zone
    "nora/agent/runtime_tools.py": 1,  # a metric
    "nora/agent/whereis.py": 1,  # positions tell the second
    "nora/app/computer_registry.py": 1,  # a name
    "nora/app/date_plans_cli.py": 1,  # the operator's, in her zone
    "nora/app/end_situations_cli.py": 1,  # the operator's, in her zone
    "nora/app/passkeys_cli.py": 1,  # the operator's, and it names the zone
    "nora/app/report.py": 1,  # the operator's
    "nora/app/set_up_cli.py": 1,  # the operator's, and it names the zone
    "nora/calls/app/host_call.py": 1,  # a cursor
    "nora/domain/framing.py": 1,  # a plan's day and hour, short
    "nora/domain/rollup.py": 1,  # an episode's key
    "nora/domain/social_stream.py": 1,  # kept with a stored picture, in the given zone
    "nora/domain/time_text.py": 1,  # the writer
    "nora/infra/computer/manager.py": 1,  # a file's name
    "nora/infra/social/session_probe/probe.py": 1,  # a file's name
    "nora/infra/work_queue.py": 2,  # what AWS reads
    "nora/language/subagent_render.py": 1,  # when a helper was launched, in its zone
    "nora/location/adapters/tools/own_chat.py": 1,  # positions tell the second
    "nora/location/adapters/tools/presence.py": 1,  # positions tell the second
    "nora/location/adapters/tools/routine.py": 2,  # hours of the day alone
    "nora/location/adapters/tools/routine_read.py": 1,  # hours of the day alone
    "nora/memory/adapters/tools/intentions.py": 1,  # a weekday and hour, in the plan's zone
    "nora/memory/app/plan_days.py": 1,  # a day alone, with its weekday
    "nora/memory/app/situation_ends.py": 1,  # a day alone, with its weekday
    "nora/memory/domain/comes_back.py": 1,  # an hour after its day, in her zone
    "nora/memory/domain/put_right.py": 1,  # a weekday and hour, in her zone
    "nora/obs/logging.py": 1,  # the log
    "nora/people/adapters/tools/__init__.py": 1,  # an activity tells the second
    "nora/people/app/link_notices.py": 1,  # a notice to people, and it says UTC
    "nora/subject/run_id.py": 1,  # a name
}


def _own(tree: ast.AST) -> int:
    """How often a module formats a time by a call, or by an hour in an f-string."""
    found = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.FormattedValue) and node.format_spec is not None:
            found += "%H" in ast.unparse(node.format_spec)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            found += node.func.attr in ("strftime", "gmtime") or (
                node.func.attr == "isoformat" and bool(node.args or node.keywords))
    return found


def test_each_way_to_format_a_time_is_found() -> None:
    assert _own(ast.parse(
        'a.strftime("%H")\ntime.gmtime(b)\nc.isoformat(timespec="minutes")\nd.isoformat()\n'
        'f"{e:%H:%M} {f:.2f} {h:%a}"\ng.isoformat("T", "minutes")')) == 5


def test_no_new_place_writes_a_time_by_itself() -> None:
    found = {path: count for path, tree in trees("strftime", "gmtime", "isoformat", "%H")
             if not path.startswith(("nora/testing/", "nora/host_cli/")) and (count := _own(tree))}
    assert found == _STANDING, (
        "write a time that she reads with `local_time` or `local_ms` of nora/domain/time_text.py; "
        "where one went, take it out of _STANDING")
