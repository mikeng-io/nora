"""Write case-owned seed state through the subject's production stores."""

from __future__ import annotations

import json
from datetime import datetime
from hashlib import sha256
from uuid import UUID, uuid4

from nora.documents.check import check_document
from nora.domain.compute import ComputeJob, ComputeJobState
from nora.domain.documents import RevisionIn, StoredDocument
from nora.domain.subagent import SUBAGENT_KIND
from nora.infra.sql.compute_jobs import SqlComputeJobStore
from nora.infra.sql.engine import bind_sql_clock, create_sql_engine
from nora.subject.eval_evidence import EvidenceError
from nora.subject.obtain import Subject


async def seed_document(
    subject: Subject, *, document_id: UUID, title: str, body: str,
) -> StoredDocument:
    if not subject.cfg.documents.enabled:
        raise EvidenceError("case seeds documents but the subject has documents disabled")
    checked = check_document({
        "version": 1,
        "root": {
            "type": "Page", "props": {"title": title},
            "children": [{"type": "Markdown", "props": {"text": body}}],
        },
    })
    if not checked.ok or checked.document is None:
        raise EvidenceError("case seed document did not pass the document checker")
    platform, room = subject.room
    return await subject.deps.documents.create(
        document_id=document_id, platform=platform, conversation_id=room, created_by="eval",
        revision=RevisionIn(title=checked.title, spec=checked.document, text=checked.text,
                            sha256=checked.sha256, media=(), written_by="eval"),
    )


async def seed_compute_job(
    subject: Subject, *, delivered: bool, report: str | None, document_ids: tuple[str, ...],
    requester: str, cut: datetime,
) -> ComputeJob:
    job_id = uuid4()
    platform, room = subject.room
    task = "Seeded eval subagent job"
    payload = {"created_by": "eval"}
    job = ComputeJob(
        id=job_id, backend_job_id=str(job_id), task=task, artifact_id=None,
        platform=platform, conversation_id=room, conversation_type="group",
        requester_person_id=requester, created_at=cut, state=ComputeJobState.FIRING,
        completed_at=None, result_url=None, result_summary=None, error=None,
        task_sha256=sha256(task.encode()).hexdigest(),
        context_sha256=sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(),
        kind=SUBAGENT_KIND, payload=payload,
    )
    # The store is stateless SQL. This instance sees the same database as the subject's reader.
    engine = create_sql_engine(subject.database_url)
    bind_sql_clock(engine, subject.deps.clock)
    store = SqlComputeJobStore(engine)
    try:
        await store.create(job)
        if delivered and not await store.mark(
            job_id, ComputeJobState.DONE, completed_at=cut,
            result_report=report, result_document_ids=document_ids,
        ):
            raise EvidenceError("case seed compute delivery receipt was not written")
        stored = await store.get(job_id)
        if stored is None:
            raise EvidenceError("case seed compute job did not read back")
        return stored
    finally:
        await store.aclose()
