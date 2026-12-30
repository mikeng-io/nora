"""An invented story played into Nora: what she reads of it, and what is kept for the arms."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
import yaml
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from evals.approvals import append_approval
from evals.arm import _WAKE, REFLECTION
from evals.case import load_corpus
from evals.checkpoint import checkpoint_database, checkpoint_start
from evals.outcome import ERROR, PASS
from evals.plan import plan_main
from evals.runner import Runner
from evals.runner_cli import OfflineRun, _offline_reflection_stub, run_main
from evals.stories import corpora, story_main
from evals.story_stimulus import outside_bytes
from nora.domain.run_budget import RunBudget
from nora.subject import story_play
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.obtain import SubjectSpec
from nora.subject.sandbox import _maintenance, sandbox_database
from nora.subject.sandbox_restore import REVOCATION_AUTHORITY_ENV
from nora.subject.story import load_story
from nora.subject.story_unit import identity_toml, policy_toml
from tests.fixtures.story_pair import MARK, write_pair
from tests.integration.subject.eval_runner_support import (
    JUDGE,
    GeneratedModel,
    evidence_run,
    rubrics,
)
from tests.integration.subject.eval_runner_support import inputs_for as inputs_for

REPO = Path(__file__).resolve().parents[3]
TOLD = ("lunch at the pier?", "yes, one o'clock", "got a table", "ten minutes late")
IN_PRIVATE = "I am bringing a cake"


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    monkeypatch.setenv("TAVILY_API_KEY", "generated-token")


@pytest.fixture
async def empty(clean_pg_url, pg_template):
    """The name of an empty migrated database; the states kept beside it go with it."""
    admin = create_async_engine(_maintenance(clean_pg_url), isolation_level="AUTOCOMMIT")
    names = sa.text("SELECT datname FROM pg_database WHERE datname LIKE :kept")
    kept = {"kept": checkpoint_database("story_").replace("_", r"\_") + "%"}
    try:
        async with admin.connect() as conn:
            before = set((await conn.execute(names, kept)).scalars())
        async with sandbox_database(clean_pg_url, template=pg_template) as url:
            yield make_url(url).database
        async with admin.connect() as conn:
            for name in set((await conn.execute(names, kept)).scalars()) - before:
                await conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
    finally:
        await admin.dispose()


def _cases(tmp_path, *, k=1):
    """The sample's cases as `evals story` writes them: the part that lives, and the one tried."""
    story = load_story(write_pair(tmp_path / "told"), outside=outside_bytes)
    (tmp_path / "identity.toml").write_text(identity_toml(story))
    cases = []
    for name, corpus in corpora(story, build=tmp_path.name, k=k).items():
        path = tmp_path / f"{name}.yaml"
        path.write_text(yaml.safe_dump(corpus, allow_unicode=True))
        cases += load_corpus(path, trigger="nora", identity_path=tmp_path / "identity.toml").cases
    return story, cases


def _runner(tmp_path, story, source, saved, model, config):
    return Runner(
        revocation_authority_url=source, source_url=source, template_cut=datetime.now(UTC),
        subject=SubjectSpec(
            config=config, database_url="", workdir=tmp_path / "unused",
            policy=policy_toml(story), identity=identity_toml(story),
            overrides={"heartbeat.enabled": True, "memory.index.embed": False,
                       "search.enabled": True, "search.provider": "tavily"}),
        model=model, judge_model=JUDGE, rubrics=rubrics(tmp_path),
        budget=RunBudget(max_requests=99, max_output_tokens=40_000_000),
        saved_database=saved, build_sha="0" * 40)


def _commit(root):
    git = ["git", "-C", str(root), "-c", "user.name=Generated",
           "-c", "user.email=generated@example.test", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "add", "-A"], check=True)  # noqa: S603
    subprocess.run([*git, "commit", "-qm", "generated prompts"], check=True)  # noqa: S603


def _shown(request):
    """Everything one request shows the model."""
    return json.dumps(request["messages"], ensure_ascii=False)


def _offered(request):
    return {tool["function"]["name"] for tool in request.get("tools", ())}


def _transcript(request):
    """The messages of the rooms in one request, in their order."""
    return re.findall(r'<m n=[^>]* s=\\"(\w+)\\"[^>]*>(.*?)</m>', _shown(request))


async def test_nora_reads_the_story_as_it_was_told_and_none_of_our_marks(
    empty, clean_pg_url, tmp_path, example_config_path,
):
    """Told in order with its quote, picture and voice; a private word stays private; the part that
    is tried knows what was lived before it, and the outside answers on the story's clock."""
    story, (lived, tried) = _cases(tmp_path)
    requests, page = [], story.by_id["m5"].link[0]
    looks_it_up = GeneratedModel(first_tool=("web_fetch", {"url": page}))

    async def model(request):
        requests.append(await request.json())
        asked = "is it going to rain?" in _shown(requests[-1]) and "web_fetch" in _offered(
            requests[-1]) and "<changes" not in _shown(requests[-1])
        return await (looks_it_up if asked else _offline_reflection_stub)(request)

    runner = _runner(tmp_path, story, clean_pg_url, empty, model, example_config_path)
    with evidence_run(tmp_path) as evidence:
        assert (await runner.run(lived)).verdict == PASS
        first = len(requests)
        trial = await runner.run(tried)
        assert (trial.verdict, trial.error) == (PASS, None)
        played = [row for row in read_events(evidence.path) if row["kind"] == "story.lived"]

    assert [row["said"] for row in played] == [5, 1]
    for part in played:  # what she wrote carries the story's time, in the private room too
        since, until = (datetime.fromisoformat(part[key]).timestamp() * 1000
                        for key in ("since", "until"))
        assert part["sent"] and all(since <= row["at_ms"] <= until for row in part["sent"])
    assert any("Rain from three." in json.dumps(request["messages"]) for request in requests)
    assert len(played[0]["private_turns"]) == 1
    assert {row["room"] for row in played[0]["sent"]} == {"table", "dm_lou"}
    assert all(row["state"] == "closed" for part in played for row in part["wakes"])
    assert trial.phases is not None and {"copy", "start", "places", "said"} <= trial.phases.keys()

    group = [request for request in requests if TOLD[0] in _shown(request)]
    asked = next(request for request in requests[first:] if "message_send" in _offered(request)
                 and "is it going to rain?" in _shown(request))
    said = [text for who, text in _transcript(asked) if who in story.people]
    assert [next(told for told in TOLD if told in text) for text in said[:4]] == list(TOLD)
    assert 'to=\\"1\\"' in _shown(asked)
    assert story.by_id["m3"].description in said[2]
    for request in requests:
        assert MARK not in json.dumps(request, ensure_ascii=False)
    # Lou said it to Nora alone: no turn in the shared room is shown it.
    turns = [request for request in group if "<changes" not in _shown(request)]
    assert turns and all(IN_PRIVATE not in _shown(request) for request in turns)
    # Kai's stay and way reached her as her own analytics made them of the positions.
    assert any("Trip_began" in _shown(request) for request in requests)


async def test_a_story_that_is_not_on_record_as_played_measures_nothing(
    empty, clean_pg_url, tmp_path, example_config_path, monkeypatch,
):
    story, (lived, _) = _cases(tmp_path)
    told = story_play.envelope

    def other_words(story, event, **known):
        one = told(story, event, **known)
        return one if event.id != "m2" else told(
            story, replace(event, text="no"), **known)

    monkeypatch.setattr(story_play, "envelope", other_words)
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path, story, clean_pg_url, empty, _offline_reflection_stub,
                              example_config_path).run(lived)
    assert trial.verdict == ERROR
    assert "on record with other words" in (trial.error or "")


async def test_she_lives_on_after_a_reflection_gave_something_up(
    empty, clean_pg_url, tmp_path, example_config_path, monkeypatch,
):
    """A claim given up after its tries ends a recorded window; a running Nora sets it aside."""
    story, (lived, _) = _cases(tmp_path)
    real = story_play.run_window

    async def gives_up(driver, clock, *, on_the_way, **asked):
        async def then(at):
            await on_the_way(at)
            async with driver.engine.begin() as conn:
                await conn.execute(sa.text(
                    "UPDATE graph_stimulus_claim SET state = 'parked' "
                    "WHERE claimant = 'wake' AND state = 'closed'"))
        return await real(driver, clock, on_the_way=then, **asked)

    monkeypatch.setattr(story_play, "run_window", gives_up)
    with evidence_run(tmp_path) as evidence:
        trial = await _runner(tmp_path, story, clean_pg_url, empty, _offline_reflection_stub,
                              example_config_path).run(lived)
        [played] = [row for row in read_events(evidence.path) if row["kind"] == "story.lived"]
    assert (trial.verdict, trial.error) == (PASS, None)
    assert {row["state"] for row in played["undone"]} == {"parked"}


async def test_two_arms_and_their_repeats_go_on_from_one_kept_state(
    empty, clean_pg_url, tmp_path, inputs_for, capsys, monkeypatch,
):
    """Through `story`, `plan`, `approve` and `run`: the state is lived once and never again."""
    monkeypatch.setenv(REVOCATION_AUTHORITY_ENV, clean_pg_url)
    inputs, out = inputs_for(), tmp_path / "story"
    shutil.copytree(REPO / REFLECTION, inputs.root / REFLECTION)
    changed = tmp_path / "changed.md"
    changed.write_text((REPO / REFLECTION / _WAKE).read_text() + "\nWrite less.\n")
    _commit(inputs.root)
    told = write_pair(tmp_path / "told")
    assert story_main([str(told), "--k", "2", "--out", str(out)], root=inputs.root) == 0
    source = ["--source-url", clean_pg_url, "--saved-database", empty, "--config",
              str(inputs.config), "--identity", str(out / "identity.toml"), "--policy",
              str(out / "policy.toml"), "--corpora", str(out / "corpora")]

    async def go(selector, *arm):
        code = await asyncio.to_thread(
            plan_main, [selector, "--out", str(inputs.plan), "--max-requests", "50",
                        "--max-output-tokens", "4000000", *source, *arm],
            root=inputs.root, lock_path=inputs.lock_path)
        if code:
            return code, []
        append_approval("plan", hashlib.sha256(inputs.plan.read_bytes()).hexdigest(),
                        path=inputs.approvals)
        before = set(inputs.evidence.glob("run-*"))
        code = await asyncio.to_thread(run_main, [
            "--plan", str(inputs.plan), "--offline-stub", "--evidence-root", str(inputs.evidence),
            *source, *arm], offline=OfflineRun(
                model=_offline_reflection_stub, root=inputs.root, corpora=out / "corpora",
                rubrics=inputs.rubrics, lock_path=inputs.lock_path,
                calibration_path=inputs.calibration, approvals_path=inputs.approvals))
        [made] = set(inputs.evidence.glob("run-*")) - before
        return code, json.loads((made / "receipt.json").read_bytes())["trials"]

    code, trials = await go("story")
    assert code == 0, capsys.readouterr()
    lived, *tried = trials
    assert (lived["corpus"], len(tried)) == ("pair-live", 2)
    code, other = await go("pair", "--reflection-instruction", str(changed))
    assert code == 0, capsys.readouterr()
    assert len({row["checkpoint"]["generation"] for row in (*tried, *other)}) == 1
    assert all(row["seconds"]["copy"] < 5 for row in (*tried, *other))
    assert "seconds copy" in capsys.readouterr().out
    assert (await go("pair-live"))[0] == 2
    assert "is kept already" in capsys.readouterr().err
    # Lived without a model, the state is no start for a trial that asks one.
    [tried_case] = load_corpus(out / "corpora" / "pair.yaml", trigger="nora",
                               identity_path=out / "identity.toml").cases
    with pytest.raises(EvidenceError, match="was lived without a model"):
        async with checkpoint_start(clean_pg_url, tried_case, live=True):
            pass
