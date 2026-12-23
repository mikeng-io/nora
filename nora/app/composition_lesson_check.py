"""Build the independent doctrine check used by graph reflection."""

from collections.abc import Callable

from nora.agent import factory, tool_choice
from nora.app.composition_helpers import _reasoning_effort
from nora.app.raw_clients import _SourceCompletionClient, _StructuredCompletionClient
from nora.app.startup import StartupError
from nora.config import Config
from nora.doctrine.loader import DoctrineStore
from nora.instructions.dreamer import DreamerInstructions
from nora.instructions.frontmatter import InstructionError
from nora.language.doctrine_check import CHECK_OBJECTIVE, DoctrineCheck
from nora.obs.metrics import Metrics


def independent_judge_model(cfg: Config) -> str:
    model = cfg.endpoint("lesson_check", cfg.judge.model)[2]
    if model == cfg.endpoint("dreamer", cfg.dreamer_model())[2]:
        raise StartupError("Graph lesson check requires an independent model from the wake")
    return model


def build_graph_lesson_check(
    cfg: Config, doctrine: DoctrineStore, instructions: DreamerInstructions,
    model_client_for: Callable[[str], factory.ModelConnection], metrics: Metrics,
) -> DoctrineCheck | None:
    model = independent_judge_model(cfg)
    try:
        objective = instructions.objective_body(CHECK_OBJECTIVE)
    except InstructionError as exc:
        raise StartupError(f"Dreamer instruction error: {exc}") from exc
    if not objective.strip():
        raise StartupError(f"the {CHECK_OBJECTIVE} objective is empty")
    connection = model_client_for("lesson_check")
    effort = _reasoning_effort(
        cfg.lessons.check_reasoning_effort or "low", source="[lessons] check_reasoning_effort")
    timeout_seconds = cfg.lessons.check_timeout_seconds + 1.0
    client: _SourceCompletionClient | _StructuredCompletionClient
    if isinstance(connection, factory.BedrockConnection):
        client = _SourceCompletionClient(
            models=factory.ModelSource(client=connection, spec=factory.ModelSpec(
                model=model, max_tokens=cfg.lessons.check_max_tokens, temperature=0.0,
                reasoning_effort=str(effort), tool_choice=tool_choice.AFTER_SPEAKING)),
            timeout_seconds=timeout_seconds, agent_name="lesson-check")
    else:
        client = _StructuredCompletionClient(
            client=connection, model=model, max_tokens=cfg.lessons.check_max_tokens,
            temperature=0.0, timeout_seconds=timeout_seconds, reasoning_effort=effort)
    return DoctrineCheck(
        client=client,
        law=doctrine.law_rules,
        instruction=lambda: instructions.objective_body(CHECK_OBJECTIVE),
        timeout_seconds=cfg.lessons.check_timeout_seconds,
        metrics=metrics,
    )
