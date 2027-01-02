"""Build the same transcript injection for production and offline callers."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Set
from datetime import datetime

from nora.agent.lineage import LineagePolicy
from nora.agent.whereis import circles_from_persons
from nora.config import Config
from nora.domain.asked_about import AboutReads
from nora.domain.live import LiveSequence
from nora.domain.media_join import MediaJoin
from nora.domain.ports import (
    RecordStore,
    RosterSource,
)
from nora.domain.quote_window import QuoteWindow
from nora.engagement.computer_context import ComputerContextReader
from nora.engagement.context import (
    TranscriptInjection,
)
from nora.engagement.documents_context import DocumentsContextReader
from nora.engagement.self_presence import PresenceReader
from nora.engagement.subagents_context import SubagentsContextReader
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Policy


def lineage_policy(
    cfg: Config, *, policy: Policy, persons: Persons, access: object = None,
) -> LineagePolicy:
    """Shared lineage policy with file topology and selected current identity facts."""
    return LineagePolicy.from_policy(
        policy, circles=LiveSequence(lambda: circles_from_persons(persons)), mode=cfg.lineage.mode,
        content_checks=cfg.content_checks.enabled, access=access,
    )


def build_assembler(
    cfg: Config,
    *,
    record_store: RecordStore,
    persons: Persons,
    metrics: Metrics,
    policy: Policy,

    media_join: MediaJoin | None = None,
    quote_window: QuoteWindow | None = None,
    presence: PresenceReader | None = None,
    computer: ComputerContextReader | None = None,
    documents: DocumentsContextReader | None = None,
    subagents: SubagentsContextReader | None = None,
    clock: Callable[[], datetime] | None = None,
    as_of: Callable[[], datetime] | None = None,
    rosters: Mapping[str, RosterSource] | None = None,
    self_ids: Set[str] = frozenset(),
    observations: object = None,
    access: object = None,
    portal_lines: object = None,
    asked_about: AboutReads | None = None,
) -> TranscriptInjection:
    return TranscriptInjection(
        record_store=record_store, persons=persons,
        context_window=cfg.store.context_window, metrics=metrics,
        prompt_window=cfg.store.effective_prompt_window,
        # Share quote window settings with fire turns. None uses the plain context window without
        # growth.
        quote_window=quote_window,
        ai_peer=cfg.agent.name, display_name=cfg.doctrine.display_name,
        policy=policy,
        # Join media descriptions during assembly. None leaves stored handles bare.
        media_join=media_join,
        # `<presence>`. The SAME reader the fire path and the proactive act
        # turn hold, built once at the composition root over `policy.toml` and
        # the live adapter map. `None` renders the network alone.
        presence=presence,
        # Lineage. Built here, from the
        # same policy and identity every harness already passes, so an eval
        # turn is filtered exactly as a live one in every `[lineage] mode`.
        lineage=lineage_policy(cfg, policy=policy, persons=persons, access=access),
        # `<computer>`. The SAME reader the
        # fire path holds; `None` while `[computer]` is off, and in every
        # harness, which renders no block.
        computer=computer,
        # `<documents>`. The SAME reader the fire path holds;
        # `None` while `[documents]` is off, which renders no block.
        documents=documents,
        # `<subagents>`. TAG PATH ONLY: the fire path is given no such reader.
        # `None` while `[subagent]` is off, which renders no block.
        subagents=subagents,
        # The graph's one clock, so the pre-fetch dates and ranks its items
        # at the instant every other component reads.
        clock=clock, zone=cfg.cognition.zone,
        # A past-time subject's clock bounds the history read; `None` in production.
        as_of=as_of,
        rosters=rosters, self_ids=self_ids,
        # The typed platform-observation Record: the room's source events
        # (transcript) and folded object heads (standing slot). `None` in
        # a harness renders neither — never a guessed source line.
        observations=observations,
        # A portal room's own lines, read by their person's ids (`SqlTranscriptHistory`). `None`
        # leaves a portal turn an empty window, as any history outage does.
        portal_lines=portal_lines, asked_about=asked_about,
        # The selected backend's identity+access facade (`nora.access`).
        # `None` builds a file-mode facade over `persons`/`policy`.
        access=access,
    )
