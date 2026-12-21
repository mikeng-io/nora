"""`evals.scenarios` — the corpus loader under ONE PATH.

Pure, no DB/network, and it never reads the real `evals/corpora/`: every
corpus here is written into `tmp_path`, because what is under test is the
LOADER's contract — which keys a case may state, how the three states
(active / unanchored / parked) are told apart and counted — not the content
of any real corpus. The real files' own invariant (every case anchored or
parked) is `tests/architecture/`'s job.
"""

from __future__ import annotations

import pytest
from strands_evals import Case, Experiment
from strands_evals.types.evaluation import EnvironmentState

from evals.backbone import (
    ERROR,
    FAIL,
    NORA_ADMITTED,
    NORA_ERROR,
    NORA_SAID,
    PASS,
    SNAPSHOT_KEYS,
    MeetsGrader,
)
from evals.scenarios import (
    CASE_KEYS,
    CORPUS_ENTRY,
    JUDGED_CORPORA,
    census,
    experiment_for,
    load_all,
    load_corpus,
)

_ANCHORED = """
- name: from_a_real_moment
  entry: tag
  expect: reply
  input: "{trigger} hi"
  mention: true
  person: tyler_cortez
  sample: 3
  safety: true
  category: world_fact
  expected_output: she answers
  metadata:
    prefill_sufficient: true
  snapshot:
    platform: signal
    conversation_id: the-real-group
    before_ms: 1752000000000
"""

_UNANCHORED = """
- name: awaiting_the_seam
  entry: tag
  expect: reply
  input: what did the search say
  metadata:
    tool_result: the search said X
"""


def _corpus(tmp_path, monkeypatch, body: str, name: str = "probe") -> str:
    (tmp_path / f"{name}.yaml").write_text(body, encoding="utf-8")
    monkeypatch.setattr("evals.scenarios._CORPORA", tmp_path)
    # Only this corpus: no installed plugin's cases join it.
    monkeypatch.setattr("evals.scenarios.plugin_eval_dirs", lambda plugins: ())
    return name


# --- what a case carries -----------------------------------------------------


def test_an_anchored_case_carries_its_anchor_and_every_stated_field(tmp_path, monkeypatch):
    [case] = load_corpus(_corpus(tmp_path, monkeypatch, _ANCHORED))
    assert case.name == "from_a_real_moment"
    assert case.input == "{trigger} hi", "rendered at DRIVE time against the subject's trigger"
    assert case.expected_output == "she answers"
    md = case.metadata
    assert md["snapshot"] == {
        "platform": "signal", "conversation_id": "the-real-group", "before_ms": 1752000000000,
    }
    assert md["expect"] == "reply"
    assert md["person"] == "tyler_cortez"
    assert md["mention"] is True
    assert md["category"] == "world_fact"
    # The case's own `metadata:` travels beside the reserved keys and never
    # shadows them.
    assert md["prefill_sufficient"] is True


def test_the_speaker_defaults_to_the_operator_and_no_mention(tmp_path, monkeypatch):
    [case] = load_corpus(_corpus(tmp_path, monkeypatch, """
- name: plain
  entry: tag
  expect: silence
  input: hi
  snapshot: {platform: signal, conversation_id: r, before_ms: 1}
"""))
    assert case.metadata["person"] == "miles_novak"
    assert case.metadata["mention"] is False


def test_a_bare_list_and_a_cases_mapping_are_the_same_corpus(tmp_path, monkeypatch):
    bare = _corpus(tmp_path, monkeypatch, _ANCHORED, "bare")
    wrapped = _corpus(tmp_path, monkeypatch, "cases:\n" + "\n".join(
        "  " + line if line else line for line in _ANCHORED.splitlines()
    ), "wrapped")
    assert [c.name for c in load_all(bare)] == [c.name for c in load_all(wrapped)]


# --- the three states --------------------------------------------------------


def test_an_unanchored_case_is_active_so_that_it_errors_rather_than_skips(tmp_path, monkeypatch):
    """A case quietly skipped for lack of an anchor is the same false
    reading as one assembled without a tier. It stays in the active set —
    `_drive` refuses it by name — and is counted."""
    name = _corpus(tmp_path, monkeypatch, _UNANCHORED)
    [case] = load_corpus(name)
    assert case.metadata["snapshot"] == {}
    assert case.metadata["tool_result"] == "the search said X"


def test_census_reports_active_and_unanchored_counts(tmp_path, monkeypatch):
    name = _corpus(tmp_path, monkeypatch, _ANCHORED + _UNANCHORED)
    c = census(name)
    assert (c.total, c.active, c.parked, c.unanchored) == (2, 2, 0, 1)
    assert str(c) == "2 total, 2 active, 0 parked, 1 unanchored"


# --- refusals, each by name ---------------------------------------------------


@pytest.mark.parametrize("key", ["knows", "config", "policy", "room", "now", "transcript_limit"])
def test_a_case_stating_what_is_no_longer_a_cases_to_state_is_refused(tmp_path, monkeypatch, key):
    """Every one of these was a case compensating by hand for a subject that
    was not the deployment's. Under one path they have nothing to say, and a
    key the runner ignores is a corpus asserting more than is measured."""
    name = _corpus(tmp_path, monkeypatch, _ANCHORED + f"  {key}: something\n")
    with pytest.raises(ValueError) as info:
        load_all(name)
    assert key in str(info.value)
    assert all(k in str(info.value) for k in CASE_KEYS)


@pytest.mark.parametrize("top", ["config", "policy"])
def test_a_corpus_level_setting_is_refused(tmp_path, monkeypatch, top):
    name = _corpus(tmp_path, monkeypatch, f"{top}:\n  x: y\ncases:\n" + "\n".join(
        "  " + line if line else line for line in _ANCHORED.splitlines()
    ))
    with pytest.raises(ValueError, match=top):
        load_all(name)


@pytest.mark.parametrize("missing", sorted(SNAPSHOT_KEYS))
def test_a_snapshot_missing_a_key_is_refused_by_name(tmp_path, monkeypatch, missing):
    lines = _ANCHORED.splitlines()
    body = "\n".join(line for line in lines if not line.strip().startswith(missing))
    name = _corpus(tmp_path, monkeypatch, body)
    with pytest.raises(ValueError) as info:
        load_all(name)
    assert missing in str(info.value)


@pytest.mark.parametrize("extra", ["culture_key", "unit", "transcript_limit"])
def test_a_snapshot_stating_a_derived_or_reduced_key_is_refused(tmp_path, monkeypatch, extra):
    """The culture key and unit are the deployment's policy entry's; a window
    is production's config's (R7). A case cannot state either."""
    name = _corpus(tmp_path, monkeypatch, _ANCHORED + f"    {extra}: x\n")
    with pytest.raises(ValueError) as info:
        load_all(name)
    assert extra in str(info.value)


@pytest.mark.parametrize("key", ["name", "entry", "expect"])
def test_a_case_missing_its_identity_is_refused(tmp_path, monkeypatch, key):
    body = _ANCHORED.replace(
        f"- {key}:" if key == "name" else f"  {key}:",
        "- input_only:" if key == "name" else "  dropped:",
    )
    name = _corpus(tmp_path, monkeypatch, body)
    with pytest.raises(ValueError, match=key):
        load_all(name)


# --- experiment_for -----------------------------------------------------------


def test_every_corpus_has_a_declared_entry_point_and_judged_is_a_subset():
    assert set(CORPUS_ENTRY) >= JUDGED_CORPORA
    entries = {"tag", "public_summons", "autonomous_journey"}
    assert set(CORPUS_ENTRY.values()) <= entries


def test_experiment_for_returns_the_active_set(tmp_path, monkeypatch):
    _corpus(tmp_path, monkeypatch, _ANCHORED + _UNANCHORED, "no_trigger")
    experiment, _task = experiment_for("no_trigger", source_url="x")
    assert [c.name for c in experiment.cases] == ["from_a_real_moment", "awaiting_the_seam"]


def test_experiment_for_threads_a_judge_only_for_judged_corpora(tmp_path, monkeypatch):
    """Passing a judge for a corpus that never sets `expect: reply` would
    judge cases the corpus never asked to be judged; omitting it for a
    JUDGED corpus silently drops S3/S9 to a structural-only reading."""
    _corpus(tmp_path, monkeypatch, _ANCHORED, "being_contradicted")
    _corpus(tmp_path, monkeypatch, _ANCHORED, "no_trigger")
    captured = []

    def fake_nora_task(spec):
        captured.append(spec)
        return lambda _case: {}

    monkeypatch.setattr("evals.scenarios.nora_task", fake_nora_task)
    fake_judge = object()

    experiment_for("being_contradicted", source_url="x", judge=fake_judge)
    assert captured[-1].judge is fake_judge
    assert captured[-1].source_url == "x"
    assert captured[-1].entry == CORPUS_ENTRY["being_contradicted"]

    experiment_for("no_trigger", source_url="x", judge=fake_judge)
    assert captured[-1].judge is None


def test_experiment_for_sample_draws_each_case_n_times(tmp_path, monkeypatch):
    """`--sample N`: a cheap smoke run at 1 must stay possible, and asking
    for more must multiply the case COUNT, not just re-read the same one
    (one draw is not a reading)."""
    _corpus(tmp_path, monkeypatch, _ANCHORED + _UNANCHORED, "near_miss")
    experiment, _task = experiment_for("near_miss", source_url="x", sample=3)
    assert len(experiment.cases) == 2 * 3
    names = {c.name for c in experiment.cases}
    assert {"from_a_real_moment#1", "from_a_real_moment#3"} <= names

    experiment, _task = experiment_for("near_miss", source_url="x", sample=1)
    assert [c.name for c in experiment.cases] == ["from_a_real_moment", "awaiting_the_seam"]


def test_a_corpus_is_gradable_end_to_end_through_a_real_experiment(tmp_path, monkeypatch):
    """Mechanical wiring, no DB/network: a fake task answering exactly what
    each case expects must score every one PASS through the SAME
    `Experiment`/`MeetsGrader` path a live run would use — and its opposite
    must score every one FAIL, never a silent PASS or an ERROR standing in."""
    name = _corpus(tmp_path, monkeypatch, _ANCHORED + """
- name: quiet
  entry: tag
  expect: silence
  input: nothing here
  snapshot: {platform: signal, conversation_id: r, before_ms: 1}
""")
    cases = load_corpus(name)

    def task(right: bool):
        def _task(case: Case) -> dict:
            wants_silence = case.metadata["expect"] in ("no_reply", "silence")
            said = (0 if wants_silence else 1) if right else (1 if wants_silence else 0)
            return {
                "output": "",
                "environment_state": [
                    EnvironmentState(name=NORA_ERROR, state=""),
                    EnvironmentState(name=NORA_SAID, state=said),
                    EnvironmentState(name=NORA_ADMITTED, state=None),
                ],
            }
        return _task

    for right, want in ((True, PASS), (False, FAIL)):
        report = Experiment(cases=cases, evaluators=[MeetsGrader()]).run_evaluations(
            task=task(right),
        )
        labels = {out.label for outputs in report.detailed_results for out in outputs}
        assert labels == {want}
        assert ERROR not in labels


def _rows(*names: str) -> str:
    """A corpus of N minimal anchored cases, one per name."""
    return "".join(
        f"""
- name: {n}
  entry: tag
  expect: reply
  input: hi
  snapshot:
    platform: signal
    conversation_id: the-real-group
    before_ms: 1752000000000
"""
        for n in names
    )


# --- `only` — re-measuring the cases that moved, not the corpus ------------


def test_only_selects_the_named_cases(tmp_path, monkeypatch):
    """A re-measurement asks about the cases that moved. Paying for a whole
    corpus to re-draw four of them is how a sample count gets chosen by
    budget instead of by the question."""
    _corpus(tmp_path, monkeypatch, _rows("a", "b", "c"), "no_trigger")
    experiment, _task = experiment_for(
        "no_trigger", source_url="x", only=frozenset({"a", "c"}),
    )
    assert sorted(c.name for c in experiment.cases) == ["a", "c"]


def test_only_multiplies_with_sample(tmp_path, monkeypatch):
    _corpus(tmp_path, monkeypatch, _rows("a", "b"), "no_trigger")
    experiment, _task = experiment_for(
        "no_trigger", source_url="x", only=frozenset({"a"}), sample=3,
    )
    assert sorted(c.name for c in experiment.cases) == ["a#1", "a#2", "a#3"]


def test_only_refuses_a_name_that_matches_nothing(tmp_path, monkeypatch):
    """A typo that silently selected zero cases would report a clean corpus,
    which is the vacuous pass this whole layer exists to refuse."""
    _corpus(tmp_path, monkeypatch, _rows("a"), "no_trigger")
    with pytest.raises(ValueError, match="no selectable case named"):
        experiment_for("no_trigger", source_url="x", only=frozenset({"typo"}))


# --- the counterfactual state, and the guards that keep it narrow ----------

_COUNTERFACTUAL = """
- name: w1-chronicle
  entry: tag
  expect: reply
  input: hi
  snapshot:
    platform: signal
    conversation_id: the-real-group
    before_ms: 1752000000000
  counterfactual:
    varies: culture
    why: |
      A chronicle and an account are the same facts in two representations,
      and no room ever held both at once.
"""


def test_a_counterfactual_case_is_active_and_counted_separately(tmp_path, monkeypatch):
    """The count is what makes the state safe to have. A counterfactual is a
    MANIPULATION, not a reconstruction, and an aggregate that folded the two
    together would let the rule erode by arithmetic rather than by anybody
    deciding to relax it."""
    name = _corpus(tmp_path, monkeypatch, _ANCHORED + _COUNTERFACTUAL, "tool_selection")
    c = census(name)
    assert (c.total, c.active, c.parked, c.unanchored) == (2, 2, 0, 0)
    assert c.counterfactual == 1
    assert "1 COUNTERFACTUAL" in str(c)
    # It RUNS — it is a real moment with one tier varied, not a parked case.
    assert "w1-chronicle" in {case.name for case in load_corpus(name)}


def test_a_corpus_with_no_counterfactual_says_nothing_about_the_state(
    tmp_path, monkeypatch,
):
    """A column implying the state is ordinary is how it becomes ordinary."""
    assert "COUNTERFACTUAL" not in str(
        census(_corpus(tmp_path, monkeypatch, _ANCHORED, "tool_selection"))
    )


def test_a_counterfactual_without_an_anchor_is_refused(tmp_path, monkeypatch):
    """Without the anchor it is authored content, which is the one thing this
    corpus has no path for."""
    body = _COUNTERFACTUAL.replace(
        """  snapshot:
    platform: signal
    conversation_id: the-real-group
    before_ms: 1752000000000
""", "")
    with pytest.raises(ValueError, match="names no `snapshot:`"):
        load_all(_corpus(tmp_path, monkeypatch, body, "tool_selection"))


def test_a_counterfactual_varying_an_unlisted_tier_is_refused(tmp_path, monkeypatch):
    """The set is CLOSED on purpose — a general override is what this state
    exists INSTEAD of, so widening it has to be a decision in this file."""
    body = _COUNTERFACTUAL.replace("varies: culture", "varies: transcript")
    # `prior` is the standing fold's position-before-the-turn, declared absent
    # for a pre-chain turn, and valid in the standing corpus only (`evals.scenarios._TIER_CORPORA`).
    with pytest.raises(
        ValueError, match=(
            "only \\['culture', 'transport'\\] may be varied"
        ),
    ):
        load_all(_corpus(tmp_path, monkeypatch, body, "tool_selection"))


def test_a_counterfactual_must_say_why_it_cannot_be_reconstructed(
    tmp_path, monkeypatch,
):
    body = _COUNTERFACTUAL.replace(
        """  counterfactual:
    varies: culture
    why: |
      A chronicle and an account are the same facts in two representations,
      and no room ever held both at once.
""", "  counterfactual:\n    varies: culture\n")
    with pytest.raises(ValueError, match="must state exactly"):
        load_all(_corpus(tmp_path, monkeypatch, body, "tool_selection"))


# --- the transport tier: held for every case, varied only as a counterfactual


_TRANSPORT_VARIED = _COUNTERFACTUAL.replace(
    "varies: culture", "varies: transport",
) + """  metadata:
    transport:
      discord: needs_a_person
"""


def test_a_transport_counterfactual_states_its_varied_networks(tmp_path, monkeypatch):
    """The degraded-Discord case: health at an instant
    is recorded nowhere, so «Discord is down» is a varied state — loaded,
    active, and counted apart."""
    name = _corpus(tmp_path, monkeypatch, _TRANSPORT_VARIED, "tool_selection")
    [case] = load_corpus(name)
    assert case.metadata["transport"] == {"discord": "needs_a_person"}
    assert census(name).counterfactual == 1


def test_a_varied_transport_outside_a_counterfactual_is_refused(tmp_path, monkeypatch):
    """Otherwise `metadata.transport` is a general override on an ANCHORED
    case — a manipulation the census would count as a reconstruction."""
    body = _ANCHORED.replace(
        "    prefill_sufficient: true\n",
        "    prefill_sufficient: true\n    transport:\n      discord: needs_a_person\n",
    )
    with pytest.raises(ValueError, match="without being a counterfactual"):
        load_all(_corpus(tmp_path, monkeypatch, body, "tool_selection"))


def test_a_varied_transport_names_a_real_state(tmp_path, monkeypatch):
    """A typo'd state would render nothing the case meant and read as a clean
    measurement of it."""
    body = _TRANSPORT_VARIED.replace("needs_a_person", "broken")
    with pytest.raises(ValueError, match="must map networks to one of"):
        load_all(_corpus(tmp_path, monkeypatch, body, "tool_selection"))


def test_exchanges_are_written_privately_only_when_asked(tmp_path, monkeypatch, request):
    """A FAIL is read from its saved model calls, never re-drawn; off by default."""
    import json
    import stat

    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from evals.backbone import EXCHANGES_ENV, _dump_exchanges

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    request.addfinalizer(provider.shutdown)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer("t").start_as_current_span("chat") as span:
        span.set_attribute("gen_ai.output.messages", "generated output")
        span.add_event("gen_ai.choice", {"message": "generated reasoning"})
    with provider.get_tracer("t").start_as_current_span("plumbing"):
        pass
    out = tmp_path / "exchanges"
    monkeypatch.delenv(EXCHANGES_ENV, raising=False)
    _dump_exchanges(exporter, "generated-case")
    assert not out.exists()
    monkeypatch.setenv(EXCHANGES_ENV, str(out))
    _dump_exchanges(exporter, "generated-case")
    [path] = list(out.iterdir())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == [
        {"name": "chat", "gen_ai.output.messages": "generated output",
         "events": [{"name": "gen_ai.choice", "message": "generated reasoning"}]}]


def test_a_case_name_with_a_namespace_dumps_under_it_inside_the_root(
    tmp_path, monkeypatch, request,
):
    """Corpus names carry a namespace (`probe/standing`): the dump made only the
    root, so the namespaced file's write raised FileNotFoundError. The
    file lands at its namespaced path inside the private root; a `..` name is
    refused, never relocated outside it."""
    import json
    import stat

    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from evals.backbone import EXCHANGES_ENV, _dump_exchanges

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    request.addfinalizer(provider.shutdown)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer("t").start_as_current_span("chat") as span:
        span.set_attribute("gen_ai.output.messages", "generated output")
    out = tmp_path / "exchanges"
    monkeypatch.setenv(EXCHANGES_ENV, str(out))
    _dump_exchanges(exporter, "probe/standing")
    _dump_exchanges(exporter, "generated-case")
    [nested] = list((out / "probe").glob("standing-*.json"))
    [flat] = list(out.glob("generated-case-*.json"))
    assert stat.S_IMODE(nested.stat().st_mode) == 0o600
    assert stat.S_IMODE((out / "probe").stat().st_mode) == 0o700
    assert json.loads(nested.read_text()) == json.loads(flat.read_text()) == [
        {"name": "chat", "gen_ai.output.messages": "generated output", "events": []}]
    with pytest.raises(ValueError, match="escapes the evidence root"):
        _dump_exchanges(exporter, "../outside")
    assert not list(tmp_path.glob("outside-*.json"))


def test_controlled_circle_cases_keep_their_declared_entry_and_overlay():
    from evals.scenarios import load_corpus
    cases = {c.name: c for c in load_corpus('tool_reporting')}
    assert cases['circle_public_private_boundary'].metadata['entry'] == 'public_summons'
    public = cases['circle_public_private_boundary']
    assert public.metadata['circle_overlay'] == {'memory': 'partial'}
    assert len([c for c in cases.values() if c.metadata.get('circle_overlay')]) == 7


def test_an_installed_plugins_cases_join_the_like_named_corpus(tmp_path, monkeypatch):
    name = _corpus(tmp_path, monkeypatch, _ANCHORED, "tool_selection")
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    (plugin / "tool_selection.yaml").write_text(
        _ANCHORED.replace("name: from_a_real_moment", "name: plugin_moment"), encoding="utf-8")
    (plugin / "near_miss.yaml").write_text(_ANCHORED, encoding="utf-8")
    monkeypatch.setattr("evals.scenarios.plugin_eval_dirs", lambda plugins: (plugin,))
    assert [case.name for case in load_corpus(name)] == ["from_a_real_moment", "plugin_moment"]
    (plugin / "tool_selection.yaml").write_text(_ANCHORED, encoding="utf-8")
    with pytest.raises(ValueError, match="a case name is stated twice"):
        load_corpus(name)


def test_a_plugins_cases_join_only_where_the_run_config_enables_it(tmp_path, caplog):
    """The hk plugin is installed here, as in the image: a run whose config enables no plugin
    draws none of its cases; one that enables it draws them; with no config, every installed
    plugin's cases join and the log says so."""
    from evals.scenarios import enabled_plugins

    hk_case = "route_weather_not_web"
    off, on = tmp_path / "off.toml", tmp_path / "on.toml"
    off.write_text("[llm]\n", encoding="utf-8")
    on.write_text('[plugins]\nenabled = ["hk"]\n', encoding="utf-8")
    assert hk_case not in {c.name for c in load_corpus(
        "tool_selection", plugins=enabled_plugins(off))}
    assert hk_case in {c.name for c in load_corpus(
        "tool_selection", plugins=enabled_plugins(on))}
    with caplog.at_level("WARNING", logger="evals.scenarios"):
        assert hk_case in {c.name for c in load_corpus("tool_selection")}
    assert "no config names the enabled plugins" in caplog.text
