"""The reflection key: two proposers over each day, one union, the operator's confirmation, a seal.

Both proposers are scripted fakes over synthetic rows; no model, host or production row is reached.
"""

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from evals.approvals import ApprovalError, require_approval
from evals.cli import approve_main
from evals.plan import plan_main
from evals.reflection_key import (
    KeyCapError,
    KeyRefusedError,
    Proposer,
    _chat,
    confirm,
    load_days,
    parse_answer,
    propose,
    read_key,
    reflection_key_main,
    seal,
)
from evals.reflection_replay import PrivateRun
from tests.evals.test_reflection_plan import SLICE
from tests.integration.subject.eval_runner_support import declared_case
from tests.integration.subject.eval_runner_support import inputs_for as inputs_for
from tests.unit.test_eval_runner_cli import SOURCE, source_cut
from tests.unit.test_eval_runner_cli import (
    _offline_startup_sweep as _offline_startup_sweep,
)

ROOT = Path(__file__).resolve().parents[2]
HEADER = {"source_cut": "cut", "template_digest": "t" * 64, "unit": "u",
          "room_key_digest": "r" * 64, "since": "2026-10-01T00:00:00+08:00",
          "until": "2026-11-30T23:59:59+08:00"}


def _day(day: str, rows: list[dict]) -> dict:
    return {"day": day, "ends_at": f"{day}T23:59:59+08:00", "rows": rows}


def _row(id_: str, day: str, text: str, *, media: bool = False):
    return {"id": id_, "at": f"{day}T10:00:00+08:00", "text": text, "persons": ["ann", "bob"],
            "media": media}


DAYS = [
    _day("2026-10-01", [
        _row("m1", "2026-10-01", "Ann: I am moving to Tokyo in March"),
        _row("m2", "2026-10-01", "Bob sent a photo", media=True),
        _row("m3", "2026-10-01", "Ann sent a map of Shibuya", media=True),
    ]),
    _day("2026-10-02", [_row("m4", "2026-10-02", "Bob: the ramen place closes at nine")]),
]


def _fact(what: str, evidence: list[str], *, start: str = "2026-10-01T10:00:00+08:00",
          persons: tuple[str, ...] = ("ann",)) -> dict:
    return {"persons": list(persons), "what": what,
            "when": {"from": start, "to": None, "tz": "Asia/Hong_Kong"}, "where": None,
            "part": "fact", "reasoning": "told", "evidence": evidence, "episodes": []}


TOKYO = {"kind": "place", "names": ["Tokyo"], "aliases": [], "evidence": ["m1"]}
ANSWERS = {
    ("nora", "2026-10-01"): {"facts": [_fact("Ann moves to Tokyo", ["m1"])], "identities": [TOKYO]},
    ("nora", "2026-10-02"): {"facts": [_fact("The ramen place closes at nine", ["m4"],
                                             start="2026-10-02T10:00:00+08:00", persons=("bob",))],
                             "identities": []},
    ("judge", "2026-10-01"): {"facts": [
        _fact("Ann will live in Tokyo from March", ["m1", "m3"]),
        _fact("Bob shared a ramen photo", ["m2"], persons=("bob",))],
        "identities": [{**TOKYO, "names": ["tokyo"], "aliases": ["Tōkyō"]}]},
    ("judge", "2026-10-02"): {"facts": [], "identities": []},
}


class Fake:
    """A proposer that answers from `ANSWERS` by the day its prompt shows, and keeps each prompt."""

    def __init__(self, alias: str, answers: dict = ANSWERS) -> None:
        self.alias, self.answers, self.prompts = alias, answers, []

    async def ask(self, system: str, user: str) -> tuple[str, str]:
        self.prompts.append(user)
        day = "2026-10-01" if "m1" in user else "2026-10-02"
        return json.dumps(self.answers[(self.alias, day)]), f"served-{self.alias}"

    def proposer(self) -> Proposer:
        return Proposer(self.alias, self.ask)


@pytest.fixture
def run(tmp_path):
    return PrivateRun(tmp_path / "key")


async def _proposed(run, **kw):
    fakes = [Fake("nora"), Fake("judge")]
    report = await propose(load_days("\n".join(map(json.dumps, DAYS))),
                           [f.proposer() for f in fakes], run, header=HEADER, **kw)
    return report, fakes


@pytest.mark.parametrize("answer", [
    {"facts": [_fact("Ann moves", ["m1"], start="2026-10-01T10:00:00")], "identities": []},
    {"facts": [], "identities": [{**TOKYO, "names": "Tokyo"}]},
    {"facts": [], "identities": [{**TOKYO, "evidence": []}]},
], ids=["naive-when", "bare-name", "no-evidence"])
def test_key_refuses_an_answer_merge_cannot_compare(answer):
    day = load_days("\n".join(map(json.dumps, DAYS)))[0]
    with pytest.raises(KeyRefusedError):
        parse_answer(json.dumps(answer), "nora", day)


def test_key_reads_a_row_id_cited_without_its_prefix():
    day = load_days(json.dumps(_day("2026-10-01", [_row("item:ab12", "2026-10-01", "Ann: hi")])))[0]
    answer = {"facts": [_fact("Ann says hi", ["ab12"])], "identities": []}
    [fact], dropped = parse_answer(json.dumps(answer), "nora", day)
    assert fact["evidence"] == ["item:ab12"] and dropped == 0
    with pytest.raises(KeyRefusedError, match="handle_outside_day"):
        parse_answer(json.dumps({**answer, "facts": [_fact("Ann", ["cd34"])]}), "nora", day)


def test_key_drops_only_the_candidates_it_cannot_read():
    day = load_days("\n".join(map(json.dumps, DAYS)))[0]
    answer = {"facts": [_fact("Ann moves to Tokyo", ["m1"]), _fact("Ann", ["m9"]),
                        {"what": "no other field"}],
              "identities": [TOKYO]}
    kept, dropped = parse_answer(json.dumps(answer), "nora", day)
    assert [c.get("what") or c.get("names") for c in kept] == ["Ann moves to Tokyo", ["Tokyo"]]
    assert dropped == 2


async def test_key_propose_two_proposers(run):
    report, (nora, judge) = await _proposed(run)

    assert report.calls == 4 and not report.missing  # 2 days x 2 proposers
    for fake in (nora, judge):
        assert len(fake.prompts) == 2
        assert "m4" not in fake.prompts[0] and "m1" not in fake.prompts[1]
    key = read_key(run.read("key.jsonl"))
    assert [p["alias"] for p in key.header["proposers"]] == ["nora", "judge"]
    assert key.header["proposers"][0]["served_model"] == "served-nora"

    # a handle from outside the day's rows refuses that call: nothing of it enters the key
    outside = {**ANSWERS, ("judge", "2026-10-02"): {
        "facts": [_fact("Ann moves", ["m1"])], "identities": []}}
    other = PrivateRun(run.path.parent / "other")
    refused = await propose(
        load_days("\n".join(map(json.dumps, DAYS))),
        [Fake("nora").proposer(), Fake("judge", outside).proposer()], other, header=HEADER)
    assert refused.missing == (("2026-10-02", "judge"),) and refused.agreement is None
    assert other.read("key.jsonl") is None
    logged = other.read("key-candidates.jsonl")
    assert logged is not None
    log = [json.loads(line) for line in logged.decode().splitlines()]
    assert [c["cause"] for c in log if c.get("status") == "error"] == [
        "handle_outside_day: evidence"]
    # the refused call counted: at the cap, a rerun asks nobody
    with pytest.raises(KeyCapError):
        await propose(load_days("\n".join(map(json.dumps, DAYS))),
                      [Fake("nora").proposer(), Fake("judge", outside).proposer()], other,
                      header=HEADER, cap=refused.calls)


async def test_key_union_dedupe_and_agreement(run):
    report, _ = await _proposed(run)
    key = read_key(run.read("key.jsonl"))
    facts = {f["what"]: f for f in key.items if f["type"] == "fact"}

    # the Tokyo fact was proposed twice, worded differently, and merged
    assert len(facts) == 3
    merged = facts["Ann moves to Tokyo"]
    assert merged["proposed_by"] == ["nora", "judge"] and merged["evidence"] == ["m1", "m3"]
    assert merged["needs_reading"] is True  # one cited row is a media item
    assert facts["Bob shared a ramen photo"]["proposed_by"] == ["judge"]
    assert facts["The ramen place closes at nine"]["proposed_by"] == ["nora"]
    assert [i["proposed_by"] for i in key.items if i["type"] == "identity"] == [["nora", "judge"]]
    assert report.agreement == {
        "fact": {"both": 1, "only": {"nora": 1, "judge": 1}},
        "identity": {"both": 1, "only": {"nora": 0, "judge": 0}}}


def test_approve_reflection_key_kind(inputs_for, tmp_path, monkeypatch, capsys):
    inputs = inputs_for(declared_case("unused"))
    key = tmp_path / "key.jsonl"
    key.write_text('{"schema": 2}\n')
    digest = hashlib.sha256(key.read_bytes()).hexdigest()
    monkeypatch.setattr("evals.approvals.trusted_path", lambda: inputs.approvals)
    argv = ["reflection", "--out", str(inputs.plan), "--source-url", SOURCE, *SLICE,
            "--key", str(key), "--max-requests", "400"]

    def plan() -> int:
        return plan_main(argv, root=inputs.root, corpora=inputs.corpora,
                         lock_path=inputs.lock_path, read_cut=source_cut,
                         approvals_path=inputs.approvals)

    assert plan() == 2 and "missing operator approval for reflection-key" in capsys.readouterr().err
    assert approve_main(["reflection-key", digest]) == 0
    require_approval("reflection-key", digest, path=inputs.approvals)
    # the approval is for this kind and this digest only
    with pytest.raises(ApprovalError):
        require_approval("plan", digest, path=inputs.approvals)
    assert plan() == 0
    key.write_text('{"schema": 2, "edited": true}\n')
    assert plan() == 2

    for bad in (digest[:63], digest.upper(), digest + "0", "not-a-digest"):
        assert approve_main(["reflection-key", bad]) == 2
    with pytest.raises(SystemExit):
        approve_main(["reflection_key", digest])


def _edit(run, change) -> None:
    key = read_key(run.read("key.jsonl"))
    change(key)
    run.write("key.jsonl", "".join(
        json.dumps(o, ensure_ascii=False, separators=(",", ":")) + "\n"
        for o in [key.header, *key.items]).encode())


async def test_key_confirmation_digest_and_paths(run, capsys):
    await _proposed(run)
    operator = lambda: True  # noqa: E731

    # confirm and seal are the operator's: a run with no terminal is refused
    with pytest.raises(KeyRefusedError, match="operator-only"):
        confirm(run, interactive=lambda: False)
    with pytest.raises(KeyRefusedError, match="operator-only"):
        seal(run, interactive=lambda: False)
    # the key's directory is never a checkout
    with pytest.raises(ValueError, match="inside a checkout"):
        PrivateRun(ROOT / "evals" / "key-under-test")
    assert reflection_key_main(["confirm", "--root", str(ROOT / "key-under-test")]) == 2
    assert "inside a checkout" in capsys.readouterr().err and not (ROOT / "key-under-test").exists()
    assert reflection_key_main(["days", "--root", str(ROOT / "key-under-test")]) == 2
    assert "inside a checkout" in capsys.readouterr().err and not (ROOT / "key-under-test").exists()

    def review(key) -> None:
        status = {"Ann moves to Tokyo": "confirmed",
                  "The ramen place closes at nine": "rejected"}  # the third stays a candidate
        for item in key.items:
            item["status"] = status.get(item.get("what"), item["status"])

    _edit(run, review)
    assert confirm(run, interactive=operator) == {"candidate": 2, "confirmed": 1, "rejected": 1}
    # only the confirmed fact is in a denominator
    assert [f["what"] for f in read_key(run.read("key.jsonl")).confirmed_facts()] == [
        "Ann moves to Tokyo"]
    first = seal(run, interactive=operator)
    assert first == hashlib.sha256(run.read("key.jsonl")).hexdigest()
    assert run.read("key.sha256") == (first + "\n").encode()

    # an edit after confirm is refused until it is confirmed, and then changes the digest
    _edit(run, lambda key: key.items[0].update(what="Ann moves to Osaka"))
    with pytest.raises(KeyRefusedError, match="changed since confirm"):
        seal(run, interactive=operator)
    confirm(run, interactive=operator)
    second = seal(run, interactive=operator)
    assert second != first
    assert [f["edited"] for f in read_key(run.read("key.jsonl")).items if f["type"] == "fact"
            ].count(True) == 1
    # a status change alone moves the digest too
    _edit(run, lambda key: key.items[0].update(status="rejected"))
    confirm(run, interactive=operator)
    with pytest.raises(KeyRefusedError, match="no fact is confirmed"):
        seal(run, interactive=operator)


async def test_key_chat_reads_the_served_model():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer secret"
        body = {"choices": [{"message": {"content": "{}"}}]}
        return httpx.Response(200, json=body, headers={"x-omniroute-model": "served-x"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await _chat(client, "http://gateway/v1", "secret", "alias", "s", "u") == (
            "{}", "served-x")
    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={}))) as client:
        with pytest.raises(OSError, match="unavailable"):  # no served-model header: not answered
            await _chat(client, "http://gateway/v1", "secret", "alias", "s", "u")
