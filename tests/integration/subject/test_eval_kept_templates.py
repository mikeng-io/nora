"""Registered templates a keeping run leaves for the next run with the same key."""

from __future__ import annotations

from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.engine import make_url

from evals.plan import read_source_cut
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.sandbox_registration import RegisteredTemplates, drop_kept, kept_templates
from tests.integration.subject.eval_runner_support import CUT_MS, IDENTITY, POLICY, evidence_run
from tests.integration.subject.test_eval_index_restore import _cut_before_registration

pytestmark = pytest.mark.fresh_database
CUT = datetime.fromtimestamp(CUT_MS / 1000, UTC)


def _registration_kinds(events):
    return [event["kind"] for event in events if event["kind"].startswith("registration.")]


async def _template(source_url, blank, *, code_sha, cut=CUT):
    async with AsyncExitStack() as stack:
        templates = RegisteredTemplates(
            stack, source_cut=(await read_source_cut(source_url)).model_dump_json(),
            code_sha=code_sha, keep=True)
        return await templates.get(
            source_url, cut, blank=blank, policy=POLICY, identity=IDENTITY, channels=None)


async def test_a_kept_template_outlives_its_run_and_only_its_key_reuses_it(
    clean_pg_url, pg_template, tmp_path,
):
    await _cut_before_registration(clean_pg_url, tmp_path)
    with evidence_run(tmp_path) as evidence:
        first = await _template(clean_pg_url, pg_template, code_sha="a" * 40)
        second = await _template(clean_pg_url, pg_template, code_sha="a" * 40)
        changed = await _template(clean_pg_url, pg_template, code_sha="b" * 40)
        async with AsyncExitStack() as stack:
            # The startup sweep drops run-owned leftovers and never a kept template.
            assert await RegisteredTemplates(stack).sweep(clean_pg_url) == ()
        events = read_events(evidence.path)

    assert first == second != changed
    assert await kept_templates(clean_pg_url) == tuple(sorted((first, changed)))
    assert _registration_kinds(events) == [
        "registration.restored", "registration.kept", "registration.reused",
        "registration.restored", "registration.kept",
    ]
    assert await drop_kept(clean_pg_url) == tuple(sorted((first, changed)))
    assert await kept_templates(clean_pg_url) == ()


async def test_prebuild_keeps_every_cut_with_parallel_registration(
    clean_pg_url, pg_template, tmp_path,
):
    await _cut_before_registration(clean_pg_url, tmp_path)
    later = CUT + timedelta(hours=1)
    with evidence_run(tmp_path) as evidence:
        async with AsyncExitStack() as stack:
            templates = RegisteredTemplates(
                stack, source_cut=(await read_source_cut(clean_pg_url)).model_dump_json(),
                code_sha="a" * 40, keep=True)
            built = await templates.prebuild(
                clean_pg_url, (later, CUT, later), blank=pg_template, policy=POLICY,
                identity=IDENTITY, channels=None, parallel=2)
        reused = await _template(clean_pg_url, pg_template, code_sha="a" * 40, cut=later)
        events = read_events(evidence.path)

    assert len(set(built)) == 2 and reused == built[1]
    assert await kept_templates(clean_pg_url) == tuple(sorted(built))
    assert sorted(_registration_kinds(events)) == sorted([
        "registration.restored", "registration.kept", "registration.restored",
        "registration.kept", "registration.reused",
    ])
    assert await drop_kept(clean_pg_url) == tuple(sorted(built))


async def test_an_unavailable_revocation_source_keeps_the_kept_template(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    await _cut_before_registration(clean_pg_url, tmp_path)
    source_cut = (await read_source_cut(clean_pg_url)).model_dump_json()
    with evidence_run(tmp_path):
        async with AsyncExitStack() as stack:
            templates = RegisteredTemplates(
                stack, source_cut=source_cut, code_sha="a" * 40, keep=True)
            kept = await templates.get(clean_pg_url, CUT, blank=pg_template, policy=POLICY,
                                       identity=IDENTITY, channels=None)
            unreadable = make_url(clean_pg_url).set(
                database=f"missing_{uuid4().hex}").render_as_string(hide_password=False)
            monkeypatch.setattr(
                "nora.subject.sandbox_registration.authority_url", lambda _: unreadable)
            with pytest.raises(EvidenceError, match="revocation source is unavailable"):
                await templates.get(clean_pg_url, CUT, blank=pg_template, policy=POLICY,
                                    identity=IDENTITY, channels=None)

    # Unavailable is not a changed overlay: the kept template survives for its key.
    assert await kept_templates(clean_pg_url) == (kept,)
    assert await drop_kept(clean_pg_url) == (kept,)
