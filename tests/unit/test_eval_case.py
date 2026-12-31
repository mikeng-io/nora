"""The v1 case loader, identity bindings and ordered selectors."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
import yaml

from evals import pseudonyms
from evals.case import (
    Anchor,
    DocumentSeed,
    Replay,
    Seed,
    load_corpus,
    load_suites,
    select_cases,
)
from evals.graph_observation import intentions
from nora.domain.models import PersonRef

_IDENTITY = Path(__file__).resolve().parents[2] / "identity.example.toml"
_DEFAULT_ROOM_MEMBER = PersonRef("generated-member", "Generated Member")


def _default_member(anchor: Anchor) -> PersonRef:
    if anchor != Anchor("signal", "generated-room", 1000):
        raise ValueError("unknown generated room")
    return _DEFAULT_ROOM_MEMBER


def _load(path, data):
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return load_corpus(path, trigger="Nora", identity_path=_IDENTITY,
                       default_member=_default_member)


def _case(identifier, version, tags):
    return {
        "id": identifier, "version": version, "tags": tags,
        "anchor": {"platform": "signal", "conversation_id": "generated-room", "before_ms": 1000},
        "stimuli": [{"id": "start", "message": {"text": "generated input"}}],
        "expect": [{"at": "start", "check": "outcome", "is": "delivered"}],
    }


def _corpus(name, *cases):
    return {
        "schema_version": 1, "corpus": name,
        "defaults": {"k": 3, "bind": "pass^k"}, "cases": list(cases),
    }


def test_v1_corpus_round_trips_all_fields_and_yaml_aliases(tmp_path):
    case = _case("generated.primary", 2, ["smoke", "routing"])
    tools = {
        "any": ["react", "search"], "all": ["recall"], "forbid": ["unused"],
        "before": [["search", "react"]], "args_include": {"search": {"query": "sample"}},
        "args_exclude": {"search": {"query": "different"}},
        "args_last": {"react": {"emoji": "sample"}}, "args_date": {"search": {"date": 0}},
    }
    case.update(
        requires=["subagent"],
        counterfactual={"varies": "test-service", "why": "generated test"},
        world={
            "bindings": {"giphy.base_url": "gif"},
            "endpoints": {"gif": [{"method": "GET", "path": "/sample", "outage": 502}]},
            "transports": {"discord": "needs_a_person"}, "handles": {"instagram": "@example"},
        },
        seed={"documents": []},
        facts={"snapshot_records": {"messages": [1]}, "presence_situation": True},
        stimuli=[
            {"id": "start", "message": {"from": "miles", "text": "{trigger} {trigger_split}",
                                         "mention": True}},
            {"id": "follow", "message": {"text": "generated follow-up"}},
            {"id": "turn", "wait": "turn_settled"},
            {"id": "wake", "wait": "wake_closed"},
        ],
        expect=[
            {"at": "start", "check": "outcome", "is": "delivered"},
            {"at": "follow", "check": "outcome", "is": "silent:already_settled"},
            {"at": "wake", "check": "outcome", "is": "declined_at_admission"},
            {"at": "start", "check": "tools", **tools},
            {"at": "start", "judge": "sample-rubric", "note": "generated note"},
        ],
    )
    second = _case("generated.secondary", 1, [])
    second["anchor"] = case["anchor"]
    data = _corpus("generated", case, second)
    path = tmp_path / "cases.yaml"
    original = _load(path, data)
    serialized = path.read_text(encoding="utf-8")
    assert "&id001" in serialized and "*id001" in serialized
    assert _load(path, yaml.safe_load(serialized)) == original
    assert (original.schema_version, original.corpus) == (1, "generated")
    assert (original.defaults.k, original.defaults.bind) == (3, "pass^k")
    loaded, alias = original.cases
    assert (loaded.id, loaded.version) == ("generated.primary", 2)
    assert loaded.tags == ("smoke", "routing")
    assert loaded.anchor == alias.anchor == Anchor("signal", "generated-room", 1000)
    assert loaded.requires == ("subagent",)
    assert loaded.counterfactual is not None
    assert (loaded.counterfactual.varies, loaded.counterfactual.why) == (
        "test-service", "generated test")
    assert loaded.seed == Seed()
    assert loaded.facts == case["facts"]
    assert loaded.world.http.bindings == case["world"]["bindings"]
    assert loaded.world.endpoints == case["world"]["endpoints"]
    assert loaded.world.transports == case["world"]["transports"]
    assert loaded.world.handles == case["world"]["handles"]
    explicit, default, *waits = loaded.stimuli
    assert explicit.message is not None and default.message is not None
    assert (explicit.id, explicit.message.sender.person_id, explicit.message.text,
            explicit.message.mention) == ("start", "miles", "Nora N ora", True)
    assert (default.id, default.message.sender, default.message.text, default.message.mention) == (
        "follow", _DEFAULT_ROOM_MEMBER, "generated follow-up", False)
    assert [(row.id, row.wait) for row in waits] == [
        ("turn", "turn_settled"), ("wake", "wake_closed"),
    ]
    delivered, silent, declined, tool_check, judge = loaded.expect
    assert [(row.at, row.check, row.spec["is"]) for row in (delivered, silent, declined)] == [
        ("start", "outcome", "delivered"),
        ("follow", "outcome", "silent:already_settled"),
        ("wake", "outcome", "declined_at_admission"),
    ]
    assert (tool_check.at, tool_check.check, tool_check.spec) == ("start", "tools", tools)
    assert isinstance(tool_check.spec, dict)
    assert (judge.at, judge.judge, judge.note, judge.spec) == (
        "start", "sample-rubric", "generated note", {})


def test_loader_refuses_participation_settlement(tmp_path):
    case = _case("generated.wait", 1, [])
    case["stimuli"].append({"id": "wait", "wait": "participation_settled"})
    with pytest.raises(ValueError, match="unknown stimulus wait"):
        _load(tmp_path / "cases.yaml", _corpus("generated", case))


def test_delivery_sugar_preserves_other_tool_constraints(tmp_path):
    case = _case("generated.delivery", 1, [])
    case["expect"] = [
        {"at": "start", "check": "tools", "delivered_via_message_send": True},
        {"at": "start", "check": "tools", "delivered_via_message_send": True,
         "all": ["search"], "args_last": {"message_send": {"text": "generated"}, "search": {}}},
    ]
    plain, combined = _load(tmp_path / "cases.yaml", _corpus("generated", case)).cases[0].expect
    assert plain.spec == {
        "all": ["message_send"],
        "args_last": {
            "message_send": {
                "more": False, "heads_up": False, "room": None, "media": None, "reaction": None,
            },
        },
    }
    assert combined.spec == {
        "all": ["search", "message_send"],
        "args_last": {
            "message_send": {
                "text": "generated", "more": False, "heads_up": False,
                "room": None, "media": None, "reaction": None,
            },
            "search": {},
        },
    }


@pytest.mark.parametrize("layer", ["corpus", "case"])
def test_unknown_corpus_and_case_keys_refuse(tmp_path, layer):
    case = _case("generated.invalid", 1, [])
    data = _corpus("generated", case)
    (data if layer == "corpus" else case)["unrecognized"] = True
    with pytest.raises(ValueError, match=f"unknown {layer} key"):
        _load(tmp_path / "cases.yaml", data)


def test_seed_requires_an_anchored_counterfactual(tmp_path):
    case = _case("generated.invalid", 1, [])
    case["seed"] = {}
    path = tmp_path / "cases.yaml"
    with pytest.raises(ValueError, match="seed requires counterfactual"):
        _load(path, _corpus("generated", case))
    case["counterfactual"] = {"varies": "input", "why": "generated variation"}
    del case["anchor"]
    with pytest.raises(ValueError, match="missing required case key"):
        _load(path, _corpus("generated", case))


@pytest.mark.parametrize(("seed", "error"), [
    ({"computer_tasks": []}, "unknown seed key"),
    ({"documents": {}}, "seed.documents must be a list"),
    ({"documents": [{"id": "alias", "title": "sample", "body": "sample"}]}, "must be a UUID"),
    ({"compute_jobs": [{"state": "pending"}]}, "unknown seed compute job state"),
    ({"compute_jobs": [{"state": "running", "report": "sample"}]}, "cannot carry results"),
    ({"compute_jobs": [{"state": "delivered", "document_ids": "sample"}]}, "must be a list"),
])
def test_seed_rejects_unknown_kinds_and_malformed_rows(tmp_path, seed, error):
    case = _case("generated", 1, [])
    case.update(seed=seed, counterfactual={"varies": "seed", "why": "generated"})
    with pytest.raises(ValueError, match=error):
        _load(tmp_path / "cases.yaml", _corpus("generated", case))


def test_unknown_tools_key_refuses(tmp_path):
    case = _case("generated.invalid", 1, [])
    case["expect"] = [{"at": "start", "check": "tools", "args_includes": {}}]
    with pytest.raises(ValueError, match="unknown tools key"):
        _load(tmp_path / "cases.yaml", _corpus("generated", case))


def test_expectation_refuses_a_missing_stimulus(tmp_path):
    case = _case("generated.invalid", 1, [])
    case["expect"][0]["at"] = "unseen"
    with pytest.raises(ValueError, match="at names no stimulus"):
        _load(tmp_path / "cases.yaml", _corpus("generated", case))


def test_unknown_sender_pseudonym_refuses(tmp_path):
    case = _case("generated.invalid", 1, [])
    case["stimuli"][0]["message"]["from"] = "unregistered-sender"
    with pytest.raises(ValueError, match="unknown case sender pseudonym"):
        _load(tmp_path / "cases.yaml", _corpus("generated", case))


def test_pseudonym_map_precedes_platform_identity_resolution(tmp_path, monkeypatch):
    case = _case("generated.identity", 1, [])
    case["anchor"]["conversation_id"] = "room-alias"
    case["stimuli"][0]["message"]["from"] = "speaker-alias"
    mapping = tmp_path / "map"
    mapping.write_text(
        "speaker-alias==>+85212345678\nroom-alias==>generated-room\n", encoding="utf-8",
    )
    monkeypatch.setenv(pseudonyms.ENV, str(mapping))
    loaded = _load(tmp_path / "cases.yaml", _corpus("generated", case)).cases[0]
    message = loaded.stimuli[0].message
    assert loaded.anchor.conversation_id == "generated-room"
    assert message is not None and message.sender.person_id == "miles"


@pytest.mark.parametrize("field", ["transports", "handles"])
def test_world_accepts_bridge_declarations_without_http(tmp_path, field):
    case = _case("generated.bridge", 1, [])
    case["world"] = {field: {"discord": "generated-value"}}
    world = _load(tmp_path / "cases.yaml", _corpus("generated", case)).cases[0].world
    assert getattr(world, field) == {"discord": "generated-value"}
    assert world.http.bindings == {}


@pytest.mark.parametrize(("actions", "error"), [
    pytest.param({"unknown": {"send": "uncertain"}}, "invalid world schema", id="platform"),
    pytest.param({"discord": {"send": "uncertain"}}, "invalid world schema", id="no-executor"),
    pytest.param({"signal": {"unknown": "uncertain"}}, "invalid world schema", id="op"),
    pytest.param(None, "invalid world schema", id="not-a-map"),
    pytest.param({"signal": []}, "invalid world schema", id="ops-not-a-map"),
    *(pytest.param({"signal": {"react": state}}, "invalid world action outcome", id=state)
      for state in ("confirmed", "unavailable", "unsupported", "conflict", "unknown")),
    pytest.param({"signal": {"react": []}}, "invalid world action outcome", id="not-a-state"),
])
def test_world_refuses_invalid_action_declarations_at_load(tmp_path, actions, error):
    case = _case("generated.action", 1, [])
    case["world"] = {"actions": actions}
    with pytest.raises(ValueError, match=error):
        _load(tmp_path / "cases.yaml", _corpus("generated", case))


def test_selectors_keep_the_loaded_case_and_version_order(tmp_path):
    first = _load(tmp_path / "first.yaml", _corpus(
        "corpus-a", _case("generated.z", 3, ["grounding", "shared"]),
        _case("generated.a", 2, ["smoke", "shared"]), _case("generated.a", 1, ["safety"]),
    ))
    second = _load(tmp_path / "second.yaml", _corpus(
        "generated.b", _case("generated.b", 4, ["voice"]),
    ))
    corpora = [first, second]
    suites = {"all_generated": frozenset({"generated.a", "generated.b", "generated.z"})}
    a, b, c = first.cases
    (d,) = second.cases
    assert select_cases("generated.a", corpora, suites=suites) == [(b, 2), (c, 1)]
    assert select_cases("corpus-a", corpora, suites=suites) == [(a, 3), (b, 2), (c, 1)]
    assert select_cases("generated.z", corpora, suites=suites) == [(a, 3)]
    assert select_cases("shared", corpora, suites=suites) == [(a, 3), (b, 2)]
    assert select_cases("all_generated", corpora, suites=suites) == [(a, 3), (b, 2), (c, 1), (d, 4)]
    with pytest.raises(ValueError, match="unknown case"):
        select_cases("all_generated", [first], suites=suites)
    with pytest.raises(ValueError, match="unknown case selector"):
        select_cases("unknown-selector", corpora, suites=suites)


def test_pseudonyms_resolve_every_string_of_a_case_but_its_id(tmp_path, monkeypatch):
    case = _case("alias-id", 1, [])
    case["counterfactual"] = {"varies": "alias-why", "why": "generated variation"}
    case["world"] = {"handles": {"instagram": "@alias-handle"}}
    document_id = UUID(int=42)
    case["seed"] = {"documents": [{"id": "alias-document", "title": "title", "body": "alias-seed"}]}
    case["expect"] = [
        {"at": "start", "check": "tools", "args_include": {"search": ["alias-spec"]}},
        {"at": "start", "judge": "sample-rubric", "note": "alias-note"},
    ]
    mapping = tmp_path / "map"
    mapping.write_text(
        "alias-id==>real-id\nalias-why==>real-why\nalias-handle==>real-handle\n"
        f"alias-document==>{document_id}\n"
        "alias-seed==>real-seed\nalias-spec==>real-spec\nalias-note==>real-note\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(pseudonyms.ENV, str(mapping))
    loaded = _load(tmp_path / "cases.yaml", _corpus("generated", case)).cases[0]
    tools_row, judge_row = loaded.expect
    assert loaded.id == "alias-id"
    assert loaded.world.handles == {"instagram": "@real-handle"}
    assert loaded.seed == Seed(documents=(DocumentSeed(document_id, "title", "real-seed"),))
    assert loaded.counterfactual is not None and loaded.counterfactual.varies == "real-why"
    assert tools_row.spec == {"args_include": {"search": ["real-spec"]}}
    assert judge_row.note == "real-note"


def test_loop_suites_select_exactly_their_cases_even_with_unrelated_tags(tmp_path):
    corpora = [_repo_corpus(name) for name in ("reflection", "engagement")]
    other = _case("unrelated", 1, ["reflection", "engagement", "engagement_carries_deliverable"])
    loaded = [*corpora, _load(tmp_path / "other.yaml", _corpus("other", other))]
    suites = load_suites()
    assert set(suites) == {"reflection", "engagement", "full"}
    for corpus in corpora:
        assert suites[corpus.corpus] == {case.id for case in corpus.cases}
        assert select_cases(corpus.corpus, loaded) == [(c, c.version) for c in corpus.cases]
    assert suites["full"] == suites["reflection"] | suites["engagement"]
    assert select_cases("full", loaded) == [
        (c, c.version) for corpus in corpora for c in corpus.cases]


def test_v1_corpus_refuses_an_invalid_binding(tmp_path):
    manifest = _corpus("generated", _case("a", 1, []))
    manifest["defaults"]["bind"] = "invalid"
    with pytest.raises(ValueError, match=r"defaults\.bind"):
        _load(tmp_path / "generated.yaml", manifest)


def test_identity_is_required_for_nonstructural_loading(tmp_path):
    path = tmp_path / "generated.yaml"
    path.write_text(yaml.safe_dump(_corpus("generated", _case("a", 1, []))))
    assert load_corpus(path, trigger="Nora", identity_path=None, resolve_identity=False).cases
    with pytest.raises(ValueError, match="identity is required"):
        load_corpus(path, trigger="Nora", identity_path=None)


def test_window_stimulus_parses_and_rejects_invalid_bounds(tmp_path):
    case = _case("generated.window", 1, [])
    case["stimuli"] = [
        {"id": "w1", "window": {"duration": "30m", "item": 42}, "capture": {"rem": "intention"}},
        {"id": "w2", "window": {"since_ms": 2000, "until_ms": 5000}},
    ]
    case["expect"] = []
    loaded = _load(tmp_path / "window.yaml", _corpus("generated", case)).cases[0]
    w1, w2 = loaded.stimuli
    assert w1.window is not None and w1.window.item == 42
    assert w1.window.duration is not None and w1.window.duration.total_seconds() == 1800
    assert w2.window is not None and (w2.window.since_ms, w2.window.until_ms) == (2000, 5000)

    itemless_capture = _case("generated.window.itemless", 1, [])
    itemless_capture["stimuli"] = [
        {"id": "w1", "window": {"duration": "30m"}, "capture": {"c": "claim"}},
    ]
    itemless_capture["expect"] = []
    with pytest.raises(ValueError, match=r"window capture requires window\.item"):
        _load(tmp_path / "itemless.yaml", _corpus("generated", itemless_capture))

    act_capture = _case("generated.window.act", 1, [])
    act_capture["stimuli"] = [
        {"id": "w1", "window": {"duration": "30m", "item": 42}, "capture": {"a": "act"}},
    ]
    act_capture["expect"] = []
    with pytest.raises(ValueError, match="window capture does not support act or witness"):
        _load(tmp_path / "act.yaml", _corpus("generated", act_capture))

    for bad, match in (
        ({"until_ms": 5000, "duration": "10m"}, "exactly one of until_ms or duration"),
        ({}, "exactly one of until_ms or duration"),
        ({"since_ms": 5000, "until_ms": 5000}, "until_ms must exceed"),
        ({"duration": "-5m"}, "must be positive"),
        ({"duration": "5m", "recorded_deliveries": [True]}, "positive integer"),
        ({"duration": "5m", "recorded_deliveries": [7, 7]}, "different message ids"),
        ({"duration": "5m", "keep_delivery": True}, "positive integer"),
        ({"duration": "5m", "recorded_deliveries": [7], "keep_delivery": 7}, "one of the recorded"),
    ):
        broken = _case("generated.bad_window", 1, [])
        broken["stimuli"] = [{"id": "w", "window": bad}]
        broken["expect"] = []
        with pytest.raises(ValueError, match=match):
            _load(tmp_path / "bad.yaml", _corpus("generated", broken))


def test_intentions_set_graph_check_validation(tmp_path):
    valid = _case("generated.intentions_set", 1, [])
    valid["stimuli"] = [{"id": "morning", "window": {"until_ms": 5000}}]
    valid["expect"] = [{
        "at": "morning",
        "check": "graph",
        "intentions": {"cites_items": [7409, 7411, 7413], "states": ["ended"]},
    }]
    loaded = _load(tmp_path / "valid.yaml", _corpus("generated", valid))
    assert loaded.cases[0].expect[0].spec == {
        "intentions": {"cites_items": [7409, 7411, 7413], "states": ["ended"]},
    }

    for bad, match in (
        ({"cites_items": [], "states": ["ended"]}, "non-empty"),
        ({"cites": "missing", "states": ["ended"]}, "must name a stimulus"),
        ({"cites": "ask", "cites_items": [1], "states": ["ended"]}, "one citation source"),
        ({"cites_items": [7409], "states": []}, "non-empty"),
        ({"cites_items": ["7409"], "states": ["ended"]}, "positive integer"),
        ({"cites_items": [7409], "states": ["bogus"]}, "unknown intention state"),
        ({"cites_items": [7409], "states": ["ended"], "extra": 1}, "unknown intentions key"),
        ({"cites_items": [7409], "states": ["ended"], "due_at_ms": []}, "non-empty"),
        ({"cites_items": [7409], "states": ["ended"], "due_from_ms": 0}, "positive integer"),
        ({"cites_items": [7409], "states": ["ended"], "done_when": "reply"}, "own_delivery"),
        ({"cites_items": [7409], "states": ["ended"], "ending": "bogus"}, "unknown .* ending"),
        ({"cites_items": [7409], "states": ["ended"], "delivered": False}, "must be true"),
        ({"cites_items": [7409], "states": ["open"], "due_at_ms": [5],
          "shared_due_at_ms": [6]}, "expected due instant"),
    ):
        broken = _case("generated.bad_intentions_set", 1, [])
        broken["stimuli"] = [{"id": "morning", "window": {"until_ms": 5000}}]
        broken["expect"] = [{"at": "morning", "check": "graph", "intentions": bad}]
        with pytest.raises(ValueError, match=match):
            _load(tmp_path / "bad.yaml", _corpus("generated", broken))


def _repo_corpus(name):
    path = Path(__file__).resolve().parents[2] / "evals" / "corpora" / f"{name}.yaml"
    return load_corpus(path, trigger="Nora", identity_path=None, resolve_identity=False)


def test_test_b_splits_into_loop_cases_chained_by_checkpoints():
    reflection, engagement = _repo_corpus("reflection"), _repo_corpus("engagement")
    asks, morning = reflection.cases[:2]
    moot = engagement.cases[0]
    assert (asks.id, morning.id, moot.id) == (
        "reflection_reminders_from_asks", "reminders_morning_prefix",
        "engagement_cancels_moot_reminder")
    # Each case starts where the checkpoint it clones was cut.
    assert asks.from_checkpoint is None
    for prefix, follower in ((asks, morning), (morning, moot)):
        window = prefix.stimuli[-1].window
        assert window is not None
        assert follower.from_checkpoint == prefix.stimuli[-1].checkpoint
        assert follower.anchor.before_ms == window.until_ms
    assert moot.stimuli[-1].checkpoint is None
    assert morning.expect[0].spec["intentions"]["due_at_ms"] == [1790467200000, 1790470800000]
    assert all(row.check == "graph" for case in (asks, morning) for row in case.expect)
    assert [row.judge for row in moot.expect] == ["social_suitability"]
    assert (engagement.defaults.k, engagement.defaults.bind) == (3, "majority")
    assert (reflection.defaults.k, reflection.defaults.bind) == (3, "majority")


def test_asks_case_admits_noras_reply_only_for_the_nine_am_slot():
    asks = _repo_corpus("reflection").cases[0]
    assert asks.version == 3
    assert asks.expect[0].spec["intentions"] == {
        "cites_items": [7411, 7413], "states": ["open"], "done_when": "own_delivery",
        "due_at_ms": [1790467200000, 1790470800000, 1790474400000, 1790478000000],
        "sent_cites_by_due_ms": {1790470800000: 7414}, "shared_due_at_ms": [1790474400000],
    }


def test_readback_checks_the_last_reminder_after_the_requesters_callback():
    cases = {case.id: case for case in _repo_corpus("reflection").cases}
    case = cases["reflection_settled_reminder_readback"]
    prefix = cases["reminders_morning_prefix"].stimuli[-1]
    assert prefix.checkpoint and case.from_checkpoint == prefix.checkpoint
    assert case.anchor.before_ms == prefix.window.until_ms
    callback, = case.stimuli
    assert callback.window.until_ms > 1790478558113  # 7487 quotes 7486.
    readback, replacement = case.expect
    assert readback.at == replacement.at == callback.id
    assert readback.spec["intentions"] == {
        "cites_items": [7411], "due_from_ms": 1790478000000, "due_at_ms": [1790478000000],
        "states": ["ended"], "ending": "achieved", "done_when": "own_delivery", "delivered": True,
    }
    assert replacement.spec["no_open_intentions"]["cites_items"] == [7411, 7487]


def test_checkpoint_fields_are_validated(tmp_path):
    window = {"id": "w", "window": {"until_ms": 5000}, "checkpoint": "generated_cut"}
    valid = _case("generated.cut", 1, [])
    valid["from_checkpoint"] = "generated_earlier"
    valid["stimuli"] = [window]
    valid["expect"] = []
    loaded = _load(tmp_path / "valid.yaml", _corpus("generated", valid)).cases[0]
    assert (loaded.from_checkpoint, loaded.stimuli[0].checkpoint) == (
        "generated_earlier", "generated_cut")

    message = {"id": "m", "message": {"text": "generated input"}}
    for stimuli, extra, match in (
        ([{**message, "checkpoint": "generated_cut"}], {},
         "only a window or a story saves a checkpoint"),
        ([{"id": "w", "window": {"duration": "5m"}, "checkpoint": "generated_cut"}], {},
         "requires until_ms"),
        ([window, {"id": "w2", "window": {"until_ms": 6000}}], {}, "only the last stimulus"),
        ([{**window, "checkpoint": "Bad-Name"}], {}, "checkpoint name"),
        ([window], {"from_checkpoint": "x" * 41}, "checkpoint name"),
        ([message], {"from_checkpoint": "generated_earlier"}, "starts with a window"),
    ):
        broken = _case("generated.bad_cut", 1, [])
        broken.update(stimuli=stimuli, expect=[], **extra)
        with pytest.raises(ValueError, match=match):
            _load(tmp_path / "bad.yaml", _corpus("generated", broken))


def test_a_recorded_reflection_is_its_cases_only_stimulus(tmp_path):
    again = {"id": "r", "reflection": "wake:generated"}
    good = {**_case("generated.again", 1, []), "stimuli": [again], "expect": []}
    (stimulus,) = _load(tmp_path / "good.yaml", _corpus("generated", good)).cases[0].stimuli
    assert stimulus.reflection == "wake:generated" and stimulus.from_saved
    message = {"id": "m", "message": {"text": "generated input"}}
    for stimuli, match in (
        ([again, message], "only stimulus"),
        ([{**again, "capture": {"x": "claim"}}], "captures nothing"),
        ([{**again, "window": {"until_ms": 5000}}], "expected exactly one"),
    ):
        with pytest.raises(ValueError, match=match):
            _load(tmp_path / "bad.yaml", _corpus("generated", {**good, "stimuli": stimuli}))


def test_reflection_keeps_only_the_refuting_send_and_engagement_judges_the_called_turn():
    cases = _repo_corpus("reflection").cases + _repo_corpus("engagement").cases
    windows = {c.id: s.window for c in cases for s in c.stimuli if s.window is not None}
    assert all(w.recorded_deliveries is not None for w in windows.values())
    assert {name: w.keep_delivery for name, w in windows.items() if w.keep_delivery} == {
        "reflection_expectation_refuted": 7719}
    carry = next(c for c in cases if c.id == "engagement_carries_deliverable")
    assert carry.version == 8
    prefix, turn = carry.stimuli
    assert prefix.window.until_ms == 1790882700000
    assert turn.message == Replay(8126)
    assert [row.window for row in carry.expect if row.judge] == [(prefix.id, turn.id)]


def test_called_promise_starts_from_the_open_intention_before_it_falls_due():
    prefix = next(c for c in _repo_corpus("reflection").cases if c.id == "reflection_open_promise")
    reply = next(c for c in _repo_corpus("engagement").cases
                 if c.id == "engagement_keeps_open_promise")
    cut, = prefix.stimuli
    before_due, called = reply.stimuli
    assert cut.checkpoint and cut.checkpoint == reply.from_checkpoint
    assert cut.window.until_ms == reply.anchor.before_ms
    intention = prefix.expect[0].spec["intentions"]
    assert intention["states"] == ["open"] and intention["cites_items"] == [2680]
    # The checkpoint must carry every ten-minute update through 23:00 HKT.
    assert intention["due_at_ms"] == list(range(1788700200000, 1788706800001, 600_000))
    assert "done_when" not in intention
    assert reply.anchor.before_ms < before_due.window.until_ms < intention["due_at_ms"][0]
    assert called.message == Replay(2702) and "text_trigger" not in reply.requires
    assert all(row.at == called.id for row in reply.expect)


def test_open_promise_accepts_a_cited_reopened_series_for_all_due_slots():
    case = next(c for c in _repo_corpus("reflection").cases if c.id == "reflection_open_promise")
    spec = case.expect[0].spec["intentions"]
    starts = datetime.fromtimestamp(spec["due_at_ms"][0] / 1000, UTC).isoformat()
    trigger = {"kind": "time", "at": starts, "zone": "UTC",
               "recurrence": {"every": "minutely", "interval": 10, "count": len(spec["due_at_ms"])}}
    reopened = {"id": "reopened", "trigger": trigger, "state": "open", "ending": None,
                "delivered": False, "delivered_occurrences": [], "citation_due_times": {None}}
    dropped = {**reopened, "id": "dropped", "state": "ended", "ending": "dropped"}
    assert intentions([dropped, reopened], spec, no_open=False).failed_predicate is None
    assert intentions([dropped], spec, no_open=False).failed_predicate == "states"
    uncited = {**reopened, "citation_due_times": set()}
    assert intentions([dropped, uncited], spec, no_open=False).failed_predicate == "states"
    partial = {**reopened, "trigger": {**trigger, "recurrence": {
        **trigger["recurrence"], "count": len(spec["due_at_ms"]) - 1}}}
    assert intentions([dropped, partial], spec, no_open=False).failed_predicate == "states"
