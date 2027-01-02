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
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
import yaml
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from evals import runner as runner_module
from evals import story_stimulus
from evals.approvals import append_approval
from evals.arm import _WAKE, REFLECTION
from evals.case import load_corpus
from evals.checkpoint import checkpoint_database, checkpoint_start, read_checkpoint
from evals.outcome import ERROR, PASS, UNMEASURED
from evals.plan import plan_main
from evals.runner import Runner
from evals.runner_cli import OfflineRun, _offline_reflection_stub, run_main
from evals.stories import corpora, story_main
from evals.story_stimulus import outside_bytes
from nora.domain.run_budget import RunBudget
from nora.infra.life360 import CircleRead, ReadStatus
from nora.infra.sql.presence import PresenceStore
from nora.subject import story_play
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.obtain import SubjectSpec
from nora.subject.sandbox import _maintenance, sandbox_database
from nora.subject.sandbox_restore import REVOCATION_AUTHORITY_ENV
from nora.subject.story import ZONE, load_story
from nora.subject.story_places import Phones, Whereabouts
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
async def empty(clean_pg_url, pg_template, tmp_path):
    """The name of an empty migrated database; the states this test keeps beside it go with it."""
    admin = create_async_engine(_maintenance(clean_pg_url), isolation_level="AUTOCOMMIT")
    try:
        async with sandbox_database(clean_pg_url, template=pg_template) as url:
            yield make_url(url).database
        kept = {name for corpus in tmp_path.rglob("*.yaml")
                for name in re.findall(r"story_[0-9a-f]{24}", corpus.read_text())}
        async with admin.connect() as conn:
            for name in kept:
                await conn.execute(sa.text(
                    f'DROP DATABASE IF EXISTS "{checkpoint_database(name)}" WITH (FORCE)'))
    finally:
        await admin.dispose()


def _cases(tmp_path, *, k=1, live_until=None, events=None, replies=None):
    """The sample's cases as `evals story` writes them: the part that lives, and the one tried."""
    told = write_pair(tmp_path / "told")
    if live_until is not None:
        head = told / "story.yaml"
        head.write_text(head.read_text().replace(
            'live_until: "2026-11-20T11:50:00+08:00"', f'live_until: "{live_until}"'))
    if events is not None:
        lines = [json.loads(line) for line in (told / "events.jsonl").read_text().splitlines()]
        (told / "events.jsonl").write_text("".join(
            json.dumps(row) + "\n" for row in events({row["id"]: row for row in lines})))
    if replies is not None:
        (told / "replies.yaml").write_text(yaml.safe_dump(replies))
    story = load_story(told, outside=outside_bytes)
    (tmp_path / "identity.toml").write_text(identity_toml(story))
    cases = []
    for name, corpus in corpora(story, build=tmp_path.name, k=k).items():
        path = tmp_path / f"{name}.yaml"
        path.write_text(yaml.safe_dump(corpus, allow_unicode=True))
        cases += load_corpus(path, trigger="nora", identity_path=tmp_path / "identity.toml").cases
    return story, cases


def _runner(tmp_path, story, source, saved, model, config, **overrides):
    return Runner(
        revocation_authority_url=source, source_url=source, template_cut=datetime.now(UTC),
        subject=SubjectSpec(
            config=config, database_url="", workdir=tmp_path / "unused",
            policy=policy_toml(story), identity=identity_toml(story),
            overrides={"cognition.timezone": ZONE,
                       "heartbeat.enabled": True, "memory.index.embed": False,
                       "search.enabled": True, "search.provider": "tavily", **overrides}),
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


def _considered(request):
    """The message that asked for the turn."""
    return _shown(request).partition("<message_to_consider")[2]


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
        first_trial = await runner.run(lived)
        assert first_trial.verdict == PASS, first_trial.error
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
    # Lou said it to Nora alone: that turn remembers the shared room, and none there is shown it.
    turns = [request for request in group if "<changes" not in _shown(request)]
    alone = [request for request in turns if IN_PRIVATE in _considered(request)]
    turns = [request for request in turns if request not in alone]
    assert alone
    assert turns and all(IN_PRIVATE not in _shown(request) for request in turns)
    # Kai's stay and way reached her as her own analytics made them of the positions.
    assert any("Trip_began" in _shown(request) for request in requests)


def _said_otherwise(monkeypatch, **change):
    """m2 reaches Nora otherwise than the story has it."""
    told = story_play.envelope
    monkeypatch.setattr(story_play, "envelope", lambda story, event, **known: told(
        story, replace(event, **change) if event.id == "m2" else event, **known))


def _after_her_day(monkeypatch, statement, *, times=99):
    """The database is changed so after the first `times` that Nora was left to herself."""
    real, done = story_play.run_window, []

    async def then(driver, clock, **asked):
        run = await real(driver, clock, **asked)
        if run.wakes and len(done) < times:
            done.append(run)
            async with driver.engine.begin() as conn:
                await conn.execute(sa.text(statement))
        return run

    monkeypatch.setattr(story_play, "run_window", then)


def _she_never_wakes(monkeypatch):
    async def nothing(_driver, clock, *, until, advance, on_the_way, **_asked):
        clock.begin_window(until)
        await on_the_way(until)
        if until > clock():
            advance(until, "window_end")
        return SimpleNamespace(wakes=())

    monkeypatch.setattr(story_play, "run_window", nothing)


async def _loses(self, *, fix):
    return False


def _nobody_is_seen_once(monkeypatch):
    real, looks = Phones.read_circle, []

    async def read(self, *, circle_id, now_ms):
        looks.append(now_ms)
        return (CircleRead(ReadStatus.OK, ()) if len(looks) == 3
                else await real(self, circle_id=circle_id, now_ms=now_ms))

    monkeypatch.setattr(Phones, "read_circle", read)


async def _folds_nothing(self, at_ms):
    return None


def _skips_the_last_fold(monkeypatch):
    """Kai came to the pier at 11:25; the fold of ten minutes later never runs."""
    real = story_play.StoryPlayer._fold
    last = datetime.fromisoformat("2026-11-20T11:35:00+08:00").timestamp() * 1000

    async def fold(self, *due):
        if self._clock().timestamp() * 1000 < last:
            await real(self, *due)

    monkeypatch.setattr(story_play.StoryPlayer, "_fold", fold)


async def _leaves_the_real_time(_url):
    return None


_PUT_BACK = "UPDATE graph_stimulus_claim SET state = '{}' WHERE claimant = 'wake'"


@pytest.mark.parametrize(("fault", "why"), [
    (lambda m: _said_otherwise(m, text="no"), "m2 is on record with other words"),
    (lambda m: _said_otherwise(m, text="yes, one o'clock. Or two"),
     "m2 is on record with other words"),
    (lambda m: _said_otherwise(m, who="kai"), "m2 is on record as said by somebody else"),
    (lambda m: m.setattr(story_stimulus, "heard", lambda *_: "something else"),
     "the voice of m4 was not heard"),
    (lambda m: _after_her_day(m, _PUT_BACK.format("released")), "left undone: wake released"),
    (lambda m: _after_her_day(m, _PUT_BACK.format("parked")), "wake parked"),
    (_she_never_wakes, "left undone: wake advance"),
    (lambda m: m.setattr(PresenceStore, "record_fix", _loses), "positions on record are not"),
    (_nobody_is_seen_once, "positions on record are not"),
    (lambda m: m.setattr(Whereabouts, "fold", _folds_nothing), "were not folded"),
    (_skips_the_last_fold, "were not folded"),
    (lambda m: m.setattr(runner_module, "prepare_story_database", _leaves_the_real_time),
     "of a time after the part's end"),
], ids=["other words", "more words", "another speaker", "voice not heard", "put back", "given up",
        "never woke", "position lost", "nobody seen", "not folded", "last fold skipped",
        "real time"])
async def test_a_part_that_was_not_lived_whole_is_an_error_and_keeps_no_state(
    empty, clean_pg_url, tmp_path, example_config_path, monkeypatch, fault, why,
):
    story, (lived, _) = _cases(tmp_path)
    fault(monkeypatch)
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path, story, clean_pg_url, empty, _offline_reflection_stub,
                              example_config_path).run(lived)
    assert trial.verdict == ERROR and why in (trial.error or ""), trial.error
    with pytest.raises(EvidenceError, match="not found"):
        await read_checkpoint(clean_pg_url, lived.stimuli[0].checkpoint)


async def test_what_was_put_back_once_and_taken_up_again_is_no_fault(
    empty, clean_pg_url, tmp_path, example_config_path, monkeypatch,
):
    story, (lived, _) = _cases(tmp_path)
    _after_her_day(monkeypatch, _PUT_BACK.format("released"), times=1)
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path, story, clean_pg_url, empty, _offline_reflection_stub,
                              example_config_path).run(lived)
    assert trial.verdict == PASS, trial.error


async def test_a_state_ends_at_its_cut_and_what_begins_there_opens_the_next(
    empty, clean_pg_url, tmp_path, example_config_path,
):
    """Kai is at the pier from the very second of the cut, while Nora still answers the message of
    the second before."""
    cut = "2026-11-20T11:40:01+08:00"

    def moved(events):
        events["p2"]["until"] = events["p3"]["at"] = cut
        events["m3"] |= {"text": "@Nora got a table", "mentions": ["nora"]}
        order = ("p1", "m1", "m2", "d1", "p2", "m3", "p3", "m4", "m5")
        return [events[key] for key in order]

    story, (lived, tried) = _cases(tmp_path, live_until=cut, events=moved)
    cut_ms = int(datetime.fromisoformat(cut).timestamp() * 1000)
    asked = []

    async def slow(request):
        shown = _shown(await request.json())
        if story.by_id["m3"].description in shown and "<changes" not in shown and not asked:
            asked.append(shown)
            await asyncio.sleep(2)
        return await _offline_reflection_stub(request)

    runner = _runner(tmp_path, story, clean_pg_url, empty, slow, example_config_path)
    seen = sa.text("SELECT max(ts), count(*) FILTER (WHERE ts = :cut) FROM presence_fixes")
    with evidence_run(tmp_path) as evidence:
        trial = await runner.run(lived)
        assert trial.verdict == PASS, trial.error
        assert asked
        kept = make_url(clean_pg_url).set(
            database=checkpoint_database(lived.stimuli[0].checkpoint))
        engine = create_async_engine(kept)
        try:
            async with engine.connect() as conn:
                assert (await conn.execute(seen, {"cut": cut_ms})).one()[0] < cut_ms
        finally:
            await engine.dispose()
        trial = await runner.run(tried)
        assert trial.verdict == PASS, trial.error
        parts = [row for row in read_events(evidence.path) if row["kind"] == "story.lived"]
    assert (await read_checkpoint(clean_pg_url, tried.from_checkpoint)).instant_ms == cut_ms
    assert datetime.fromisoformat(parts[0]["until"]) == datetime.fromisoformat(cut)
    assert parts[1]["looks"] > 0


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
    assert {(row["execution"], row["validity"], row["behavior"], row["validity_reason"])
            for row in trials} == {(PASS, PASS, UNMEASURED, "played, not judged")}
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


_OPEN_STAYS = sa.text(
    "SELECT f.open_stay->>'person_id', (f.open_stay->>'ended_ts')::bigint "
    "FROM rollup_fold_state f JOIN rollup_build b ON f.build_id = b.id "
    "WHERE b.status = 'current' AND f.open_stay IS NOT NULL")


async def test_a_stay_is_there_at_once_after_its_fold_though_nobody_writes(
    empty, clean_pg_url, tmp_path, example_config_path, monkeypatch,
):
    def the_room_goes_quiet(events):
        events["m2"]["at"] = "2026-11-20T11:29:00+08:00"
        return [events[key] for key in ("p1", "m1", "d1", "p2", "p3", "m2", "m3", "m4", "m5")]

    story, (lived, _) = _cases(tmp_path, events=the_room_goes_quiet)
    due = int(datetime.fromisoformat("2026-11-20T11:35:00+08:00").timestamp() * 1000)
    fold, seen = story_play.StoryPlayer._fold, []

    async def stays(player):
        async with player._engine.connect() as conn:
            return {tuple(row) for row in await conn.execute(_OPEN_STAYS)}

    async def looked_at(player, at_ms):
        before = await stays(player) if at_ms == due else None
        await fold(player, at_ms)
        if at_ms == due:
            seen.append((before, await stays(player)))

    monkeypatch.setattr(story_play.StoryPlayer, "_fold", looked_at)
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path, story, clean_pg_url, empty, _offline_reflection_stub,
                              example_config_path).run(lived)

    assert trial.verdict == PASS, trial.error
    [(before, after)] = seen
    assert ("kai", due) not in before
    assert ("kai", due) in after
