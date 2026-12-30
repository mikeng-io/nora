"""Prepare what a case owns: its services, its seed rows, and their evidence in each clone."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from aiohttp import web

from evals import situation
from evals.case import Case, Message
from evals.projection import SEED_WRITTEN
from evals.story_stimulus import IN_A_STORY, story_applications, story_of, world_of
from nora.subject.bridge_stubs import BridgeStubs, stub_services
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.obtain import Subject
from nora.subject.seed import seed_compute_job, seed_document


@dataclass(frozen=True)
class PreparedCase:
    start: datetime
    clock_start: datetime
    handles: dict[str, str]
    records: tuple[dict[str, Any], ...]
    clone_seconds: float = 0.0

    def replay(self) -> tuple[int, int] | None:
        """Cite the rows inherited from preparation in this trial's own stream."""
        evidence = current()
        assert evidence is not None
        seed = None
        for row in self.records:
            if row["kind"] == SEED_WRITTEN and seed is None:
                seed = evidence.cursor()
            evidence.record(**row, inherited_from_preparation=True)
        return seed


async def write_seed(case: Case, subject: Subject, cut: datetime) -> tuple[int, int] | None:
    """Record successful seed writes before the first stimulus's evidence window closes."""
    if case.seed is None:
        return None
    evidence = current()
    assert evidence is not None
    cursor = evidence.cursor()
    for document in case.seed.documents:
        stored = await seed_document(subject, document_id=document.id, title=document.title,
                                     body=document.body)
        evidence.record(SEED_WRITTEN, store="documents", row_id=str(stored.summary.id),
                        created_by=stored.summary.created_by, written_by=stored.written_by,
                        at_ms=case.anchor.before_ms)
    first = case.stimuli[0].message if case.stimuli else None
    for job in case.seed.compute_jobs:
        stored_job = await seed_compute_job(
            subject, delivered=job.state == "delivered", report=job.report,
            document_ids=job.document_ids,
            requester=first.sender.person_id if isinstance(first, Message) else "eval",
            cut=cut,
        )
        evidence.record(SEED_WRITTEN, store="compute_jobs", row_id=str(stored_job.id),
                        created_by=stored_job.payload.get("created_by"),
                        state=stored_job.state.value,
                        completed_at=(stored_job.completed_at.isoformat()
                                      if stored_job.completed_at else None),
                        at_ms=case.anchor.before_ms)
    return cursor


def applications(
    case: Case, cfg: Any, bridge: BridgeStubs,
    model: Callable[..., Awaitable[web.StreamResponse]] | None,
) -> tuple[dict[str, web.Application], Any]:
    """Every service binding of one trial: the world, the bridge stubs and the model."""
    platforms = {f"platforms.{name}.base_url": name for name in type(cfg.platforms).model_fields
                 if getattr(cfg.platforms, name).enabled}
    world = world_of(case).http
    playback = world.playback()
    world.request_log = playback.request_log
    served: dict[str, str] = {}
    for path, service in playback.bindings.items():
        if path in platforms:
            if service in served:
                raise ValueError("a world service serves one platform")
            served[service] = platforms[path]

    def recorded(platform: str, app: web.Application) -> None:
        direct = getattr(cfg.platforms, platform).mode == "direct"
        bridge.add_routes(platform, app, direct=direct, recorded=True)

    apps = playback.applications(
        before=lambda service, app: (recorded(served[service], app)
                                     if service in served else None))
    stub_services(cfg, bridge, apps, situation.LIVE_HANDLE_STANDINS)
    apps.update(story_applications(story_of(case)))
    model_paths = ("llm.base_url", *(f"providers.{name}.base_url" for name in cfg.providers))
    if model is not None:
        llm = web.Application()
        llm[IN_A_STORY] = story_of(case) is not None
        llm.router.add_post("/v1/chat/completions", model)
        apps.update(dict.fromkeys(model_paths, llm))
    elif set(model_paths).intersection(apps):
        raise EvidenceError("live model routes cannot bind to a recorded service")
    return apps, playback
