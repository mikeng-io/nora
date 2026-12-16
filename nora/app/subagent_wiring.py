"""Build no worker resources when subagents are disabled."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Set
from datetime import datetime
from pathlib import Path
from typing import Any

from nora.agent import factory, tool_choice
from nora.agent.registry import ToolRegistry
from nora.agent.subagent_tools import SubagentToolSource
from nora.domain.subagent import SUBAGENT_KIND
from nora.skills.loader import skill_variants_for

SUBAGENT_DOCTRINE = Path("subagent") / "doctrine" / "subagent.md"
CONSTRAINTS = Path("core") / "constraints.md"


def subagent_budget(b: Any) -> Any:
    """`[dreamer.budgets.subagent]` (a `DreamBudgetConfig`) as the worker's own bound: rounds,
    tokens, output tokens and the wall clock, and nothing else. The config refuses a block that
    sets a call ceiling, so no field is dropped here in silence."""
    from nora.agent.dreamer import AdaptorBudget

    return AdaptorBudget(
        turns=b.turns, total_tokens=b.total_tokens, output_tokens=b.output_tokens,
        timeout_seconds=b.timeout_seconds,
    )


def build_subagent_backend(
    *, cfg: Any, client: Any, tier: Any, registry: ToolRegistry, store: Any, persons: Any,
    metrics: Any, rosters: Mapping[str, Any], self_ids: Set[str],
    clock: Callable[[], datetime], result_caps: Mapping[str, int],
    reasoning_effort: str, jobs: Any = None,
    admission: Any = None,
    scope_for: Callable[[str, str, str], str] | None = None,
    access: Any = None,
    acts: Any = None, room_unit: Any = None,
) -> Any:
    """The `SubagentBackend` for `[subagent] enabled = true`."""
    from nora.app.subagent_backend import SubagentBackend
    from nora.app.subagent_runner import SubagentRunner, load_system_prompt

    nora_dir: Path = cfg.doctrine.dir.parent
    doctrine_root: Path = cfg.doctrine.dir
    models = factory.ModelSource(
        client=client,
        spec=factory.ModelSpec(
            model=cfg.endpoint("subagent", cfg.dreamer_model())[2],
            max_tokens=cfg.dreamer_max_tokens(),
            temperature=tier.temperature, reasoning_effort=reasoning_effort,
            tool_choice=tool_choice.AFTER_SPEAKING,
        ),
    )
    runner = SubagentRunner(
        models=models,
        retry=factory.build_retry_policy(timeout_seconds=tier.timeout_seconds),
        metrics=metrics,
        tools=SubagentToolSource(
            registry=registry, store=store, persons=persons,
            metrics=metrics, rosters=rosters, self_ids=self_ids, access=access,
        ),
        system_prompt=load_system_prompt(
            nora_dir / SUBAGENT_DOCTRINE, doctrine_root / CONSTRAINTS,
        ),
        skills_dir=nora_dir / "skills",
        skill_variants=skill_variants_for(image_gen_provider=cfg.image_gen.provider),
        budget=subagent_budget(cfg.dreamer.budget_for(SUBAGENT_KIND)),
        clock=clock, tz=cfg.analytics.tz_name, result_caps=result_caps,
    )

    def requester_name(person_id: str) -> str:
        if access is not None and not access.is_file_backend:
            # A sync label callback; managed names are an async read, so the
            # launch record names the canonical id rather than a stale file one.
            return person_id
        ref = persons.by_person.get(person_id)
        return ref.name if ref is not None else person_id

    return SubagentBackend(
        runner=runner, metrics=metrics, clock=clock, requester_name=requester_name,
        jobs=jobs, admission=admission, scope_for=scope_for,
        worker_seconds=960.0,
        acts=acts, room_unit=room_unit,
    )
