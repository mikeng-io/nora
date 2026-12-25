"""Typed context-body boundary; registration belongs beside assembly, not at callers."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

COMPOSERS = frozenset(
    {
        "nora.memory.adapters.presentation_blocks:_graph_block",
        "nora.language.context_render:render_clock",
        "nora.language.context_render:render_reads",
        "nora.language.catalogue_render:render_tool_catalogue",
        "nora.agent.prefill:_tag_block",
        "nora.agent.prefill:engagement_floor",
        "nora.engagement.graph_context:_unavailable",
        "nora.agent.prefill:_asked_about_block",
        "nora.agent.prefill:_portal_quote_block",
        "nora.agent.prefill:_spoken_turn_block",
        "nora.agent.prefill:_transcript_block",
        "nora.agent.reaction:ReactionPicker._pick",
        "nora.domain.blocks:wrap_outside_text",
        "nora.domain.blocks_declared:assemble_declared",
        "nora.domain.decision_log:render_decisions",
        "nora.app.wake_floor:_unavailable",
        "nora.app.wake_floor:WakeRoomFloor._unit_floor",
        "nora.app.wake_floor:WakeRoomFloor._digital",
        "nora.app.wake_floor:WakeRoomFloor._cited",
        "nora.memory.adapters.wake_blocks:wake_blocks",
        "nora.memory.adapters.presentation_blocks:GraphPresentationBlocks.matters_block",
        "nora.memory.adapters.review_blocks:review_block",
        "nora.memory.app.reviser:render_claims_to_revise",
        "nora.memory.app.situation_ends:render_situations_to_end",
        "nora.memory.app.plan_days:render_plans_to_date",
        "nora.memory.app.matters:render_matters_to_join",
        "nora.domain.summons:_social_post",
        "nora.language.web_browse_render:render_retrieval",
        "nora.language.checkpoint_render:render_checkpoint",
        "nora.language.comprehend_render:memory_result_text",
        "nora.language.comprehend_render:render_session_system",
        "nora.language.computer_render:render_computer",
        "nora.language.doctrine_check:render_check_input",
        "nora.language.documents_render:render_documents",
        "nora.language.lesson_render:render_lessons",
        "nora.language.note_render:render_notes",
        "nora.language.context_render:render_rosters",
        "nora.language.context_render:render_rooms",
        "nora.language.context_render:render_transcript",
        "nora.language.note_render:today_block",
        "nora.language.presence_render:render_presence",
        "nora.language.presence_render:render_unit_presence",
        "nora.language.subagent_render:render_brief",
        "nora.language.subagents_render:render_subagents",
        "nora.language.topic_render:render_topics",
        "nora.skills.catalogue:SkillCatalogue.render",
        "nora.testing.context_blocks:compose_fixture",
        "scripts.memory_graph_spike:prompt",
        "evals.judge:render_judge_blocks",
    }
)

LEGACY_COMPOSERS = frozenset(
    {
        "nora.agent.prefill:_context_header",
        "nora.agent.prefill:_replying_to_block",
        "nora.agent.speech_format:render_input",
    }
)

_CONSTRUCTION_KEY = object()


@dataclass(frozen=True, init=False)
class Composed:
    """Body bytes with their registered composer; raw strings cannot impersonate one."""

    text: str
    composer: str

    def __init__(self, text: str, composer: str, *, _key: object) -> None:
        if _key is not _CONSTRUCTION_KEY:
            raise TypeError("Composed is constructed only by registered composers")
        if not isinstance(text, str):
            raise TypeError("composed text must be str")
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "composer", composer)

    def __bool__(self) -> bool:
        return bool(self.text)

    def __str__(self) -> str:
        return self.text


def _caller(frame: FrameType) -> str:
    qualname = frame.f_code.co_qualname.replace(".<locals>", "")
    for suffix in (".<genexpr>", ".<listcomp>", ".<dictcomp>", ".<setcomp>"):
        qualname = qualname.removesuffix(suffix)
    module = str(frame.f_globals["__name__"])
    if module == "__main__":
        try:
            script = Path(frame.f_code.co_filename).resolve().relative_to(
                Path(__file__).resolve().parents[2]
            )
        except ValueError:
            pass
        else:
            module = ".".join(script.with_suffix("").parts)
    return module + ":" + qualname


def compose_body(text: str) -> Composed:
    """Finish a body in its registered owner; callers cannot choose a composer name."""
    owner = _caller(sys._getframe(1))
    if owner not in COMPOSERS:
        raise TypeError(f"unregistered context composer: {owner}")
    return Composed(text, owner, _key=_CONSTRUCTION_KEY)


def legacy_composed(text: str) -> Composed:
    """Temporary raw-body escape, restricted to the frozen cleanup backlog."""
    owner = _caller(sys._getframe(1))
    if owner not in LEGACY_COMPOSERS:
        raise TypeError(f"unlisted legacy context composer: {owner}")
    return Composed(text, "legacy:" + owner, _key=_CONSTRUCTION_KEY)
