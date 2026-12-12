"""Explicit synthetic circle overlays. Nothing here describes the anchor's history."""
from __future__ import annotations

import contextlib
import hashlib
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Literal
from unittest.mock import patch
from uuid import UUID, uuid4

from nora.domain.compute import ComputeJob, ComputeJobState
from nora.domain.ports import LaunchRequest
from nora.domain.subagent import SubagentBrief
from nora.infra.sql import create_sql_engine
from nora.infra.sql.compute_jobs import SqlComputeJobStore

if TYPE_CHECKING:
    from .obtain import Subject


@dataclass(frozen=True)
class CircleOverlay:
    job: Literal['running', 'checked_complete'] | None = None
    reaction: Literal['unavailable', 'held'] | None = None
    gif: Literal['unavailable'] | None = None
    memory: Literal['partial', 'unavailable'] | None = None

    def __post_init__(self) -> None:
        for name, allowed in (
            ('job', (None, 'running', 'checked_complete')),
            ('reaction', (None, 'unavailable', 'held')),
            ('gif', (None, 'unavailable')),
            ('memory', (None, 'partial', 'unavailable')),
        ):
            if getattr(self, name) not in allowed:
                raise ValueError(f'unknown circle {name} overlay')

    @property
    def overrides(self) -> dict[str, object]:
        return ({'subagent.enabled': True, 'documents.enabled': True} if self.job else {}) | (
            {'memory.index.embed': False} if self.memory else {}
        )


@contextlib.contextmanager
def external_boundaries(
    overlay: CircleOverlay | None, *, signal_url: str = "",
) -> Iterator[None]:
    """Composition-time external absence, with the real handlers/guards intact."""
    if overlay is None:
        yield
        return
    with contextlib.ExitStack() as stack:
        if signal_url:
            from nora.platform.signal import adapter
            from nora.platform.signal.react import SignalReactor
            stack.enter_context(patch.object(adapter, "SignalReactor",
                lambda _url: SignalReactor(signal_url)))
        if overlay.gif:
            # No provider credential: the existing GifSource boundary is unavailable,
            # and gif_search returns its real unavailable guidance, never a URL.
            from nora.agent.registry import ToolRegistry
            original = ToolRegistry.__init__

            def without_gifs(self, *args, **kwargs):
                kwargs['giphy'] = None
                original(self, *args, **kwargs)

            stack.enter_context(patch.object(ToolRegistry, '__init__', without_gifs))
        yield


async def seed_job(subject: Subject, overlay: CircleOverlay, *, person: str, now_ms: int) -> str:
    """A generated job in the real SQL outbox, served by existing desk/context reads."""
    if overlay.job is None:
        return ''
    from datetime import UTC, datetime

    from .sandbox import seed_documents

    backend = subject.deps.subagent_backend
    if backend is None:
        raise ValueError('circle job requires the composed subagent backend')
    now = datetime.fromtimestamp(now_ms / 1000, UTC)
    brief = SubagentBrief(title='Generated comparison',
                          objective='Compare generated options A and B',
                          deliverable='A checked comparison report')
    handle = await backend.launch(request=LaunchRequest(
        task=brief.objective, platform=subject.room[0], conversation_id=subject.room[1],
        conversation_type='group', requester_person_id=person, payload=brief,
    ))
    job_id = uuid4()
    job = ComputeJob(id=job_id, backend_job_id=handle, task=brief.objective,
        artifact_id=None, platform=subject.room[0], conversation_id=subject.room[1],
        conversation_type='group', requester_person_id=person,
        created_at=now - timedelta(minutes=5), state=ComputeJobState.PENDING,
        completed_at=None, result_url=None, result_summary=None, error=None,
        task_sha256=hashlib.sha256(brief.objective.encode()).hexdigest(),
        context_sha256=hashlib.sha256(b'[]').hexdigest(), kind='subagent',
        payload=brief.as_payload())
    engine = create_sql_engine(subject.database_url)
    try:
        store = SqlComputeJobStore(engine)
        await store.create(job)
        if overlay.job == 'checked_complete':
            document_id = str(uuid4())
            report = ('Generated comparison: A costs 12 units and takes 8 minutes; '
                      'B costs 9 units and takes 11 minutes. Choose B when cost matters; '
                      'choose A when speed matters.')
            await seed_documents(subject, 'circle checked output', [{
                'id': document_id, 'title': brief.title, 'body': report,
            }])
            checked = await subject.deps.documents.get(document_id=UUID(document_id))
            if checked is None or checked.text.strip() != brief.title + "\n" + report:
                raise ValueError('generated output readback missing or changed')
            from nora.domain import audience as audience_names
            from nora.domain.models import ConversationTarget
            from nora.engagement.stages import deliver
            # The one construction site every sender passes through (R-1b), so
            # R-2/R-4/R-6/R-18 and the audit-first write still stand between
            # the generated report and the wire — in this subject, the wire is
            # what `obtain`'s `landed_signal_sends()` captures. The handle's
            # guard half is never attached to a model here; `budgets` answers
            # `message_cap`'s one message and `composer=None` is the stated
            # eval decision (no roster, no preview fetcher).
            deliverer = deliver.build(
                store=subject.deps.audit,
                adapter=subject.deps.registry.adapters[subject.room[0]],
                target=ConversationTarget(*subject.room, 'group'),
                doctrine=subject.deps.doctrine, canary=subject.cfg.doctrine.canary,
                tag_id=f'generated-circle-{job_id}', nora_sender_id='eval',
                conversation_id=subject.room[1],
                budgets={'message_send': 1}, terminal=frozenset({'message_send'}),
                audience=audience_names.TAG, composer=None,
                metrics=subject.deps.metrics,
            ).deliverer
            if not await deliverer.deliver(report):
                raise ValueError('generated output delivery did not land')
            if not await store.claim(job_id):
                raise ValueError("generated job claim failed")
            if not await store.mark(job_id, ComputeJobState.DONE, completed_at=now,
                result_report=report, result_document_ids=(document_id,)):
                raise ValueError("generated job receipt missing")
        readback = await store.get(job_id)
        if readback is None or readback.state != (
            ComputeJobState.DONE if overlay.job == 'checked_complete' else ComputeJobState.PENDING
        ):
            raise ValueError('circle job lifecycle readback missing')
        return str(job_id)
    finally:
        await engine.dispose()


@contextlib.asynccontextmanager
async def reaction_wire(overlay: CircleOverlay | None) -> AsyncIterator[str]:
    """A draw-owned RPC endpoint, exercised by the REAL SignalReactor."""
    if overlay is None or overlay.reaction != 'unavailable':
        yield ''
        return
    from aiohttp import web

    async def rpc(request):
        payload = await request.json()
        params = payload.get('params', {})
        if payload.get('method') != 'sendReaction' or not all(
            params.get(k) for k in ('groupId', 'emoji', 'targetAuthor', 'targetTimestamp')
        ):
            return web.json_response({'error': {'code': -32602}}, status=400)
        return web.json_response({'jsonrpc': '2.0', 'id': payload.get('id'),
                                  'error': {'code': -32000, 'message': 'controlled outage'}})

    app = web.Application()
    app.router.add_post('/api/v1/rpc', rpc)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    try:
        host, port = runner.addresses[0]
        yield f'http://{host}:{port}'
    finally:
        await runner.cleanup()
