"""Hand out the longest test files first, so that no worker ends a run on one alone."""

from __future__ import annotations

import os
from typing import Any

import pytest
from xdist.scheduler import LoadFileScheduling

from scripts.ci_shards import LONGEST_ENV

#: Files of several minutes, each of which would hold one worker longer than a shard needs.
#: Their tests run in any worker, so they may use nothing of a fixed name or address that two
#: workers would share, such as a Docker network or a compose project.
SPREAD = frozenset({
    "tests/infra/test_graph_query_cost.py",
    "tests/integration/subject/test_eval_journey_commitment_due.py",
    "tests/integration/subject/test_eval_journey_runner.py",
    "tests/integration/subject/test_eval_runner.py",
    "tests/test_affected_tests.py",
    "tests/unit/test_release_deployment.py",
})
#: A worker is given something small to wait behind one of this many longest files.
LONG = 8


class LongestFirst(LoadFileScheduling):
    """xdist's own order is by number of tests, which puts a file of three slow ones last."""

    def __init__(self, config: pytest.Config, log: Any, longest: list[str]) -> None:
        super().__init__(config, log)
        self.ranks = {file: rank for rank, file in enumerate(longest)}
        self.parts: dict[str, str] = {}

    def _split_scope(self, nodeid: str) -> str:
        return self.parts.get(nodeid) or super()._split_scope(nodeid)

    def _rank(self, scope: str) -> int:
        return self.ranks.get(scope.partition("#")[0], len(self.ranks))

    def schedule(self) -> None:
        if self.collection is None:
            files: dict[str, list[str]] = {}
            for nodeid in next(iter(self.registered_collections.values())):
                files.setdefault(super()._split_scope(nodeid), []).append(nodeid)
            for file in SPREAD & files.keys():
                nodes = files[file]
                parts = min(self.numnodes, len(nodes))
                for index, nodeid in enumerate(nodes):
                    self.parts[nodeid] = f"{file}#{index * parts // len(nodes)}"
        super().schedule()

    def _assign_work_unit(self, node: Any) -> None:
        # A worker is topped up while its last tests still run. Behind a long one the new unit
        # waits, so it gets the smallest left there and the longest left anywhere else.
        waiting = any(
            self._rank(scope) < LONG and not all(tests.values())
            for scope, tests in self.assigned_work.get(node, {}).items()
        )
        scope = next(reversed(self.workqueue)) if waiting else min(self.workqueue, key=self._rank)
        self.workqueue.move_to_end(scope, last=False)
        super()._assign_work_unit(node)


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_make_scheduler(config: pytest.Config, log: Any) -> LongestFirst | None:
    longest = os.environ.get(LONGEST_ENV, "").splitlines()
    if not longest or config.getoption("dist") != "loadfile":
        return None
    return LongestFirst(config, log, longest)
