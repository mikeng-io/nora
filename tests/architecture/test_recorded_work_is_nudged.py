"""Every statement that records work for Nora's loops, or puts it back, sends a nudge beside it.

The scan finds inserts and updates of the tables her loops read work from, and the graph's own
writers. A place that needs no nudge is listed with its reason, so a new place is either nudged or
explained. A table a function only receives as an argument is seen where its caller names it, not
inside the function."""

import ast
import re
from collections.abc import Iterator
from pathlib import Path

NORA = Path(__file__).resolve().parents[2] / "nora"
TABLES = {
    "BRIDGE_WORK", "CLAIM", "GRAPH_STIMULUS", "GRAPH_STIMULUS_CLAIM", "INTENTION", "COMPUTE_JOBS",
    "OTP_CHALLENGE", "PENDING_PASS_STIMULUS",
}
SENDS = {"nudge_after_commit", "_nudge_room", "_nudge_due", "nudge_first_due", "send_nudge"}
WRITES = {"insert", "pg_insert", "update", "create", "revise"}
#: Offline tools: they write where no loop runs, or before Nora starts.
OFFLINE = ("subject/", "infra/sql/migrations/", "memory/adapters/cutover", "testing/")

NO_NUDGE = {
    "infra/sql/bridge_store.py:retain_obligation": "ends the work it records",
    "infra/sql/bridge_store.py:claim_next": "takes the work",
    "infra/sql/bridge_store.py:record_admission": "notes a verdict on work already taken",
    "infra/sql/bridge_store.py:renew_lease": "keeps work already taken",
    "infra/sql/bridge_store.py:record_step": "notes the step of a turn that runs",
    "infra/sql/bridge_store.py:set_owed_again": "notes what a turn that runs left behind",
    "platform/bridge/telemetry.py:record_attempt_started": "notes an attempt on work taken",
    "infra/sql/compute_jobs.py:set_checkpoint": "a running job's progress",
    "infra/sql/compute_jobs.py:claim": "takes the work",
    "infra/sql/compute_jobs.py:mark": "its caller knows whether the job ended or was put back",
    "infra/sql/compute_jobs.py:_sweep": "ends the work; the recovery tells the person itself",
    "infra/sql/cognitive_graph_store.py:end_intention_in": "ends the intention",
    "infra/sql/cognitive_graph_store.py:end_intention_by_clock_in": "ends the intention",
    "memory/adapters/admission_store.py:_additional_deliveries":
        "the first delivery's nudge names the same unit and the same times",
    "memory/adapters/sightings.py:_hide": "hides the claim, so nothing falls due",
    "memory/adapters/told_sightings.py:tell": "hides the claim; the one in its place is admitted",
    "memory/adapters/proactive_claims.py:claim": "takes the work",
    "memory/adapters/proactive_claims.py:_settle_claims":
        "the poller asks again after each look, for when the rest ends",
    "memory/adapters/memory_intake.py:_forget_in": "hides the claim, so nothing falls due",
    "memory/adapters/memory_intake.py:_dispute_in":
        "hides the claim; what rests on it is weighed again, and that stimulus sends the nudge",
    "memory/adapters/reviser.py:fill": "fills a claim's missing parts; nothing falls due",
    "memory/adapters/plan_places.py:keep": "says where a plan's place is; nothing falls due",
    "memory/adapters/put_back.py:_close": "closes what nobody is told of any more",
    "memory/adapters/wake_claims.py:_insert_claim": "takes the work",
    "memory/adapters/wake_claims.py:_settle": "the poller asks again once it has freed the unit",
    "memory/adapters/wake_claims.py:recover": "the same look claims what it frees",
    "memory/adapters/act_store.py:queue_recovery":
        "recovery at the reflection loop's own pace: a write that keeps failing must not spin",
}


def _name(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def _own(function: ast.AST) -> Iterator[ast.AST]:
    """The function's nodes, without those of functions defined in it."""
    for child in ast.iter_child_nodes(function):
        if not isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            yield child
            yield from _own(child)


def _writes_work(function: ast.AST) -> bool:
    nodes = list(_own(function))
    tables = set(TABLES)
    for node in nodes:  # `c = OTP_CHALLENGE`, or one of a tuple
        if isinstance(node, ast.Assign):
            for target in node.targets:
                pairs = (zip(target.elts, node.value.elts, strict=False)
                         if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple)
                         else [(target, node.value)])
                tables |= {_name(left) for left, right in pairs if _name(right) in TABLES}
    names = "|".join(table.lower() for table in TABLES)
    text = re.compile(rf"\b(insert\s+into|update)\s+({names})\b", re.IGNORECASE)

    def writes(node: ast.AST) -> bool:
        if isinstance(node, ast.Constant):
            return isinstance(node.value, str) and text.search(node.value) is not None
        if not isinstance(node, ast.Call):
            return False
        named = {_name(node.args[0])} if node.args else set()
        if isinstance(node.func, ast.Attribute):
            named.add(_name(node.func.value))  # `TABLE.insert()`
        # `write_admission` takes its table from the proposal's kind.
        return _name(node.func) == "write_admission" or (
            _name(node.func) in WRITES and not named.isdisjoint(tables))

    return any(writes(node) for node in nodes)


def _places() -> dict[str, bool]:
    """Every function that writes work, and whether it sends a nudge."""
    found = {}
    for path in sorted(NORA.rglob("*.py")):
        relative = path.relative_to(NORA).as_posix()
        if relative.startswith(OFFLINE):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and _writes_work(node):
                found[f"{relative}:{node.name}"] = any(
                    isinstance(inner, ast.Call) and _name(inner.func) in SENDS
                    for inner in ast.walk(node))  # also in a hook it hands to the write
    return found


def test_every_write_of_work_sends_a_nudge_or_says_why_not():
    places = _places()
    assert {place for place, nudged in places.items() if not nudged} == set(NO_NUDGE)
    assert sum(places.values()) >= 6  # the scan still sees the places that do


def test_the_scan_sees_a_write_by_name_by_alias_and_in_text():
    seen = {
        "async def f(conn):\n    await conn.execute(sa.update(BRIDGE_WORK))": True,
        "async def f(conn):\n    c = OTP_CHALLENGE\n    await conn.execute(sa.insert(c))": True,
        "async def f(conn):\n    await conn.execute(text(\"UPDATE bridge_work SET x=1\"))": True,
        "async def f(conn):\n    await conn.execute(text(\"update bridge_work set x=1\"))": True,
        "async def f(conn):\n    await conn.execute(CLAIM.insert())": True,
        "async def f(graph):\n    await graph.create(INTENTION, row)": True,
        "async def f(graph):\n    await graph.revise(CLAIM, row)": True,
        "async def f(graph):\n    await graph.write_admission(table, row, edges)": True,
        "async def f(conn):\n    await conn.execute(sa.select(BRIDGE_WORK))": False,
        "async def f(graph):\n    await graph.create(ENTITY, row)": False,
    }
    for source, writes in seen.items():
        assert _writes_work(ast.parse(source).body[0]) is writes, source
