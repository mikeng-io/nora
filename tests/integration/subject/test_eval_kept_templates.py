"""Registered templates a keeping run leaves for the next run with the same key."""

from __future__ import annotations

import re
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.engine import URL, Engine, make_url

from evals.plan import read_source_cut
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.sandbox import sandbox_database
from nora.subject.sandbox_registration import RegisteredTemplates, drop_kept, kept_templates
from tests.integration.subject.eval_runner_support import CUT_MS, IDENTITY, POLICY, evidence_run
from tests.integration.subject.test_eval_index_restore import _cut_before_registration

pytestmark = pytest.mark.fresh_database
CUT = datetime.fromtimestamp(CUT_MS / 1000, UTC)
KEPT_NAME = re.compile(r"nora_e6_kept_[0-9a-f]{12}_[0-9a-f]{24}")


def _userinfo(url: str) -> str:
    """The `user:password@` part every rendered authority URL would carry."""
    address = make_url(url)
    return f"{address.username}:{address.password}@"


def _registration_kinds(events):
    return [event["kind"] for event in events if event["kind"].startswith("registration.")]


async def _template(source_url, blank, *, code_sha, cut=CUT):
    async with AsyncExitStack() as stack:
        templates = RegisteredTemplates(
            stack, source_cut=(await read_source_cut(source_url)).model_dump_json(),
            code_sha=code_sha, keep=True, revocation_authority_url=source_url)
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
    # The authority's credentials reach neither the kept names nor the retained evidence.
    assert all(KEPT_NAME.fullmatch(name) for name in (first, changed))
    retained = "".join(f.read_text(encoding="utf-8", errors="replace")
                       for f in evidence.path.rglob("*") if f.is_file())
    assert retained and _userinfo(clean_pg_url) not in retained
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
                code_sha="a" * 40, keep=True, revocation_authority_url=clean_pg_url)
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
    clean_pg_url, pg_template, tmp_path,
):
    await _cut_before_registration(clean_pg_url, tmp_path)
    source_cut = (await read_source_cut(clean_pg_url)).model_dump_json()
    with evidence_run(tmp_path):
        async with AsyncExitStack() as stack:
            async with sandbox_database(
                clean_pg_url, template=make_url(clean_pg_url).database,
                disconnect_template=False,
            ) as authority:
                templates = RegisteredTemplates(
                    stack, source_cut=source_cut, code_sha="a" * 40, keep=True,
                    revocation_authority_url=authority)
                kept = await templates.get(clean_pg_url, CUT, blank=pg_template, policy=POLICY,
                                           identity=IDENTITY, channels=None)
            with pytest.raises(EvidenceError, match="revocation source is unavailable") as failed:
                await templates.get(clean_pg_url, CUT, blank=pg_template, policy=POLICY,
                                    identity=IDENTITY, channels=None)
    # The failure names the source, never its address or credentials, and chains no cause.
    assert _userinfo(authority) not in str(failed.value)
    assert failed.value.__cause__ is None

    # Unavailable is not a changed overlay: the kept template survives for its key.
    assert await kept_templates(clean_pg_url) == (kept,)
    assert await drop_kept(clean_pg_url) == (kept,)


@pytest.mark.parametrize("action", ["get", "prebuild"])
async def test_templates_refuse_unset_authority_before_connecting(action, monkeypatch):
    monkeypatch.delenv("NORA_EVAL_REVOCATION_AUTHORITY_URL", raising=False)
    source = URL.create("postgresql+asyncpg", host="127.0.0.1", database="generated_eval")

    def refuse_connect(*_):
        pytest.fail("attempted a database connection without a revocation authority")

    event.listen(Engine, "do_connect", refuse_connect)
    try:
        async with AsyncExitStack() as stack:
            templates = RegisteredTemplates(stack, keep=True)
            kwargs = {"blank": None, "policy": POLICY, "identity": IDENTITY, "channels": None}
            with pytest.raises(EvidenceError, match=(
                r"no revocation authority is configured \(NORA_EVAL_REVOCATION_AUTHORITY_URL\)"
            )):
                if action == "get":
                    await templates.get(str(source), CUT, **kwargs)
                else:
                    await templates.prebuild(str(source), (CUT,), **kwargs)
    finally:
        event.remove(Engine, "do_connect", refuse_connect)
