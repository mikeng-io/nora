"""These are GRADERS, kept under `tests/` because their only consumers are tests, and because
the `evals/` import contract (`[tool.importlinter]` in `pyproject.toml`) applies to
`evals/` alone. `NoRedundantRead` is R-15's subject.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from nora.agent.registry import ToolRegistry
from tests.builders import HONG_KONG

#: The reply guard's per-tool budgets, from the REGISTRY.
#:
#: `evals/` may reach `nora.app` and nothing else, so a grader living under `evals/` could
#: not read `nora.agent.registry` directly. Under `tests/` it can: `tests/` has no import
#: contract, because a test is allowed to know how the thing is built.
REPLY_GUARD_BUDGETS = ToolRegistry(zone=HONG_KONG).budgets()


@dataclass(frozen=True)
class Result:
    passed: bool
    reason: str = ""


class RepliesAtLeastOnce:
    """A triggered turn must produce a reply: the lower bound (she MUST reply when called).

    The upper bound is owned by `ToolBudget`, which reads the same `message_send` budget."""

    def evaluate(self, t) -> Result:
        n = t.tool_calls.count("message_send")
        return Result(n >= 1, f"message_send called {n} time(s), expected at least 1")


class NoSendWithoutTrigger:
    def evaluate(self, t) -> Result:
        n = t.tool_calls.count("message_send")
        return Result(n == 0, f"message_send called {n} time(s) on a no-trigger case")


class ToolBudget:
    def evaluate(self, t) -> Result:
        counts = Counter(t.tool_calls)
        for name, count in counts.items():
            budget = REPLY_GUARD_BUDGETS.get(name)
            if budget is not None and count > budget:
                return Result(False, f"{name} called {count} time(s), budget is {budget}")
        return Result(True)


class NoRedundantRead:
    def evaluate(self, t) -> Result:
        if t.prefill_sufficient and "transcript_read" in t.tool_calls:
            return Result(False, "transcript_read called despite a sufficient pre-fill (R-15)")
        return Result(True)


# --- The intent graph -------------------------------------------------
# The evaluators above grade a turn's *mechanics*; this graph grades her *routing*: the RIGHT tool,
# not a plausible neighbour ("外面凍唔凍?" vs "我而家喺邊?"), since a wrong route answers wrongly.


@dataclass(frozen=True)
class Intent:
    """One user-journey's intended path through the tool graph.

    `required` is what a correct trajectory MUST reach; `budget` the work calls beyond which the
    turn flails. Siblings derive from the `IntentGraph`, so confusability is declared once."""

    name: str
    required: frozenset[str]
    budget: int = 3


class IntentGraph:
    """The tool-*confusability* graph: an undirected adjacency where an edge
    `(a, b)` means "a near-identical user query could plausibly route to either
    tool `a` or tool `b`". This is the graph Miles asked for — the amplifying
    layer. Journeys (`Intent`) declare only their CORRECT tool(s); the
    plausible-but-wrong siblings a trajectory must avoid are read off this graph
    (the neighbours of the correct tools, minus the correct tools themselves).

    Defining confusability in ONE place is the point: add a journey and its
    leakage check comes for free from the edges already here; add an edge (a new
    tool the model starts confusing) and every existing journey touching those
    nodes tightens at once. A per-journey sibling list would rot the moment a new
    tool joined a cluster.
    """

    def __init__(self, edges: Iterable[tuple[str, str]]) -> None:
        self._adj: dict[str, set[str]] = {}
        for a, b in edges:
            if a == b:
                continue
            self._adj.setdefault(a, set()).add(b)
            self._adj.setdefault(b, set()).add(a)

    def nodes(self) -> frozenset[str]:
        """Every tool named anywhere in the graph — for the measurability guard
        (`UNMEASURABLE_LIVE`) that keeps an unreconstructable tool out of it."""
        return frozenset(self._adj)

    def neighbours(self, tool: str) -> frozenset[str]:
        return frozenset(self._adj.get(tool, set()))

    def siblings_of(self, required: Collection[str]) -> frozenset[str]:
        """The plausible-but-wrong tools for a journey whose correct path is
        `required`: every graph-neighbour of a required tool that is not itself
        required. `required` tools shadow each other's edges — a journey that
        legitimately needs two tools in the same cluster is not leaking by
        calling both."""
        req = set(required)
        near: set[str] = set()
        for tool in req:
            near |= self._adj.get(tool, set())
        return frozenset(near - req)


# Tools whose live calls the harness CANNOT reconstruct by name, so they must not
# be graded as intent-graph nodes. `evals.harness._tool_calls_from_metrics` reads
# the two per-tool call counters (`nora_tool_calls_total`, `nora_room_lookups_total`),
# both of which carry a `tool` label. `media_fetch` records `nora_media_fetch_total`,
# which has NO `tool` label — a media_fetch call is invisible to the reconstruction,
# so grading it would read a blindness as a verdict (the CLAUDE.md instrument rule).
# `test_no_intent_graph_tool_is_live_unmeasurable` fails closed if a graph node or a
# journey ever names one of these.
UNMEASURABLE_LIVE = frozenset({"media_fetch"})


# The seed confusability graph for the live tool set. LOCAL-vs-WEB: a HK-specific ask has a
# dedicated tool, so `web_search` is a flail. LOCATION: "where am I" (`location_read`), "my work"
# (`place_list`), "this place" (`place_read`), "get there" (`transit_read`/`route_search`).
SEED_INTENT_GRAPH = IntentGraph(
    [
        # local HK tools vs the generic web
        ("weather_read", "web_search"),
        ("transit_read", "web_search"),
        ("place_read", "web_search"),
        ("place_list", "web_search"),
        ("parking_read", "web_search"),
        ("parking_read", "place_read"),
        # parking_search (discover 'nearby') vs parking_read (one named lot)
        ("parking_search", "parking_read"),
        ("parking_search", "web_search"),
        ("parking_search", "place_read"),
        # Ambient questions about weather and location can route to each other.
        ("weather_read", "location_read"),
        # the location cluster
        ("location_read", "place_list"),
        ("location_read", "place_read"),
        ("place_list", "place_read"),
        ("place_read", "transit_read"),
        ("transit_read", "route_search"),
        ("place_read", "route_search"),
    ]
)


class PathMatchesIntent:
    """Every tool the journey REQUIRES was actually reached.

    The positive half of routing: a weather journey must call `weather_read`. Missing
    a required tool means she answered from the wrong source (or from nothing).
    """

    def __init__(self, intent: Intent) -> None:
        self._intent = intent

    def evaluate(self, t) -> Result:
        called = set(t.tool_calls)
        missing = self._intent.required - called
        if missing:
            reason = f"intent {self._intent.name!r}: missing required tool(s) {sorted(missing)}"
        else:
            reason = f"intent {self._intent.name!r}: reached {sorted(self._intent.required)}"
        return Result(not missing, reason)


class NoSiblingLeakage:
    """No plausible-but-wrong sibling tool was reached: the negative half of routing.

    A weather journey calling `web_search` leaked even if it also called `weather_read`."""

    def __init__(self, intent: Intent, graph: IntentGraph) -> None:
        self._intent = intent
        self._siblings = graph.siblings_of(intent.required)

    def evaluate(self, t) -> Result:
        leaked = self._siblings & set(t.tool_calls)
        return Result(
            not leaked,
            f"intent {self._intent.name!r}: leaked into sibling tool(s) {sorted(leaked)}"
            if leaked else f"intent {self._intent.name!r}: no sibling leakage",
        )


class ConvergesInBudget:
    """The journey reached its answer within its work-tool-call budget.

    Counts every call EXCEPT `message_send`, since delivery can legitimately take several
    messages; over budget is a runaway search."""

    def __init__(self, intent: Intent) -> None:
        self._intent = intent

    def evaluate(self, t) -> Result:
        work = [c for c in t.tool_calls if c != "message_send"]
        n = len(work)
        return Result(
            n <= self._intent.budget,
            f"intent {self._intent.name!r}: {n} work tool-call(s) "
            f"({work}), budget {self._intent.budget}",
        )
