"""Runtime capability wiring composed by the application root."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import base64
import os
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

import nora.documents
from nora.agent import tool_choice
from nora.agent.bedrock_models import ModelFacts
from nora.app.composition import build_dependencies
from nora.app.model_start import check_models
from nora.app.startup import StartupError
from nora.config import ProviderConfig
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.owed_readings import SqlOwedReadings
from nora.infra.sql.registry_rows import SqlRegistryRecord
from nora.platform.instagram.media import InstagramMediaSource
from tests.builders import override_config
from tests.fakes import StaticTranscriptGraph
from tests.infra.test_situation_staleness import intention
from tests.test_composition import _spawned, cfg, owned_dependencies  # noqa: F401
from tests.unit.bedrock_wire import ERGO, NOVA, REGION, made_up_sign_in

_HOME_POLICY = (
    'default = "deny"\n'
    '[[conversations]]\nplatform = "signal"\nid = "g1"\npersons = "*"\n'
    'unit = "friends"\nlabel = "Friends"\nhome_room = true\nproactive = true\n'
    'location = true\n'
    '[[conversations]]\nplatform = "signal"\nid = "g2"\npersons = "*"\n'
    'unit = "wedding"\nlabel = "Wedding"\n'
)


async def test_the_dreamer_runtime_is_built_when_it_is_on(cfg):
    deps = await build_dependencies(
        override_config(cfg, {"dreamer.enabled": True})
    )

    assert deps.dreamer_runtime is not None


@pytest.mark.parametrize("replayed", [False, True])
async def test_a_start_has_the_rows_follow_the_file_and_a_replay_does_not(cfg, replayed):
    clock = {"clock": lambda: datetime(2026, 1, 1, tzinfo=UTC)} if replayed else {}
    cfg.policy_file.write_text(_HOME_POLICY)
    deps = await build_dependencies(cfg, **clock)
    rows = await SqlRegistryRecord(deps.record_store._engine).read()
    assert {unit.key for unit in rows.units} == (set() if replayed else {"friends", "wedding"})


async def test_what_a_change_is_held_to_is_what_a_start_builds(cfg, monkeypatch, tmp_path):
    made_up_sign_in(monkeypatch, tmp_path)
    asked: set[tuple] = set()
    monkeypatch.setattr(ModelFacts, "check", lambda self, **how: asked.add(
        (self.model, *sorted((key, str(value)) for key, value in how.items()))))
    aws = ProviderConfig(api="bedrock-converse", region=REGION)
    on_bedrock = override_config(cfg, {
        "providers": {"aws": aws}, "llm.provider": "aws", "llm.model": NOVA,
        "llm.reasoning_effort": "none", "dreamer.model": ERGO, "dreamer.reasoning_effort": "low",
        "dreamer.max_tokens": 16_000, "judge.model": NOVA, "proactive.reasoning_effort": "medium",
        "media.comprehension": False, "reaction.enabled": False,
        "cognition.reviser.enabled": True, "social.instagram.enabled": True,
        "social.instagram.summons.enabled": True, "subagent.enabled": True,
        "compute.enabled": True})
    await build_dependencies(on_bedrock)
    built = set(asked)
    asked.clear()
    check_models(on_bedrock)
    assert asked == built and len(built) >= 7


async def test_the_dreamer_runs_on_a_model_that_can_stop(cfg):
    """The gap between the factory's `tool_choice` parameter and the runtime
    actually getting one: `ModelSource` builds the provider, and it built every
    one from the tag path's spec.

    Under `"required"` the model must call something on every pass, and the
    only thing that ends a turn is a guard observing a TERMINAL call — which
    the Dreamer has none of. So this asserts the property the whole phase
    depends on, at the one place it is decided."""
    deps = await build_dependencies(
        override_config(cfg, {"dreamer.enabled": True})
    )
    assert deps.dreamer_runtime is not None

    model = deps.dreamer_runtime._models.create()
    assert model.config["params"]["tool_choice"] == "auto"


async def test_the_dreamer_model_is_built_with_the_dreamers_own_effort(cfg):
    """**A config key nothing reads is the phantom-metric rule again.** Config tests that
    assert only the VALUE stay green when the line in composition that uses it is removed.

    The effort is baked into the model object at construction rather than passed per call,
    so the only place it can be observed is the spec the Dreamer's own `ModelSource` was
    built with. Asserted with a value that is NOT the tier's, so a composition still
    reading `[llm]` fails rather than coincidentally agreeing.
    """
    deps = await build_dependencies(override_config(cfg, {
        "dreamer.reasoning_effort": "xhigh",
    }))

    assert deps.dreamer_runtime is not None, "the runtime must be built at all"
    spec = deps.dreamer_runtime._models._spec
    assert spec.reasoning_effort == "xhigh"


async def test_an_unset_dreamer_effort_leaves_the_model_on_the_tiers(cfg):
    """The inherit path, and the positive control for the test above: a
    composition that hard-coded the Dreamer's key would pass the first
    assertion and break every deployment that never set it."""
    deps = await build_dependencies(override_config(cfg, {
        "dreamer.reasoning_effort": "",
    }))

    assert deps.dreamer_runtime is not None
    spec = deps.dreamer_runtime._models._spec
    assert spec.reasoning_effort == cfg.llm.reasoning_effort


async def test_the_dreamer_is_built_with_its_own_per_call_max_tokens(cfg):
    """The Dreamer's PER-CALL ceiling is its own, not the tier's.

    Asserted on the SPEC and not on the config value, for the reason the effort test above
    states outright: a config key nothing reads is a phantom. Reverting `composition.py`
    to `max_tokens=tier.max_tokens` must turn THIS red, so the value asserted is
    deliberately not the tier's.

    This is the ceiling that raises. `[dreamer.budgets.*] output_tokens` is the Strands
    LOOP budget and binds without raising (`nora/agent/factory.py`); exceeding THIS one
    raises `MaxTokensReachedException` -> `PartialReplyError`, which holds one scope's
    watermark.
    """
    deps = await build_dependencies(override_config(cfg, {
        "dreamer.max_tokens": 16000,
    }))

    assert deps.dreamer_runtime is not None, "the runtime must be built at all"
    spec = deps.dreamer_runtime._models._spec
    assert spec.max_tokens == 16000
    assert spec.max_tokens != cfg.llm.max_tokens, (
        "the fixture's tier value would make this test pass by coincidence"
    )


async def test_an_unset_dreamer_max_tokens_leaves_it_on_the_tiers(cfg):
    """The inherit path, and the positive control for the test above.

    `0` is the sentinel. A composition that read the raw field instead of
    `Config.dreamer_max_tokens()` would build the Dreamer with `max_tokens=0`
    — not "no limit" but a model asked to emit nothing — and every deployment
    that never set the key would break. That is the failure this pins.
    """
    deps = await build_dependencies(override_config(cfg, {
        "dreamer.max_tokens": 0,
    }))

    assert deps.dreamer_runtime is not None
    spec = deps.dreamer_runtime._models._spec
    assert spec.max_tokens == cfg.llm.max_tokens
    assert spec.max_tokens > 0, "0 is the inherit sentinel, never a ceiling"


async def test_a_misspelt_inherited_effort_refuses_to_start(cfg):
    """**The typed declaration alone does not give the boot refusal it claims.**

    `[dreamer] reasoning_effort` is typed, so it cannot arrive wrong. But `""` is its
    default AND its documented inherit value, and what it inherits is `[llm]
    reasoning_effort`, a bare `str`. Unwrapped, `[llm] = "hgh"` with `[dreamer] = ""`
    LOADS and resolves to `"hgh"`, which reaches the provider as a 400 mid-tick and
    surfaces as one more `unavailable` in a background pass nobody watches.

    A declaration copied from `StandingConfig` needs its RESOLUTION too:
    `_reasoning_effort` is that half and exists for this case.
    """
    with pytest.raises(StartupError, match="reasoning effort"):
        await build_dependencies(override_config(cfg, {
            "dreamer.reasoning_effort": "",
            "llm.reasoning_effort": "hgh",
        }))


async def test_a_valid_inherited_effort_still_starts(cfg):
    """The positive control: a refusal that fired on every inherited value
    would satisfy the test above while making `""` — the default — unusable."""
    deps = await build_dependencies(override_config(cfg, {
        "dreamer.reasoning_effort": "",
        "llm.reasoning_effort": "medium",
    }))

    assert deps.dreamer_runtime is not None
    assert deps.dreamer_runtime._models._spec.reasoning_effort == "medium"


# --- the proactive adaptor (DEC-162) ------------------------------------


async def test_the_proactive_runner_thinks_at_its_own_effort(cfg, tmp_path):
    """The proactive poller and fire path share the configured proactive runner."""
    (tmp_path / "policy.toml").write_text(_HOME_POLICY)
    deps = await build_dependencies(override_config(cfg, {
        "heartbeat.enabled": True,
        "compute.enabled": True,
        "proactive.reasoning_effort": "low",
    }))
    try:
        poller = deps.proactive_poller
        path = deps.fire_path
        assert path is not None
        assert poller._proactive._agent.runner is path._proactive_runner
        assert path._proactive_runner._models._spec.reasoning_effort == "low"
        assert path._proactive_runner._models._spec.max_tokens == cfg.proactive.max_tokens
    finally:
        await deps.background.cancel_all()



async def test_the_instagram_backend_is_composed_with_the_person_index(cfg):
    """`[social.instagram] enabled` composes the bridge client behind BOTH Instagram rows,
    with `PersonsSubjectIndex` beside it. The router refuses to be built with a
    person-keyed backend and no index, so a composition that forgot the index would not
    boot, and one that wired only the story row would leave profiles `unavailable` forever
    while the flag read as on."""
    from nora.infra.social import (
        EXCEPTION_ROUTES,
        InstagramSocialClient,
        PersonsSubjectIndex,
        SocialRouter,
    )

    deps = await build_dependencies(override_config(cfg, {"social.instagram.enabled": True}))
    try:
        router = deps.engagement._tool_registry._deps.social_web.social_source
        assert isinstance(router, SocialRouter)
        assert isinstance(router._subjects, PersonsSubjectIndex)
        assert set(router._exceptions) == EXCEPTION_ROUTES
        assert all(
            isinstance(client, InstagramSocialClient)
            for client in router._exceptions.values()
        )
        # P10: a handle or a link resolves through the SAME client's exact
        # username lookup. Without it every handle and link would answer
        # `unavailable` while the flag read as on.
        assert isinstance(router._accounts, InstagramSocialClient)
    finally:
        await deps.background.cancel_all()


@pytest.mark.parametrize("linkedin_on", [False, True])
async def test_the_linkedin_tools_get_the_router_only_when_switched_on(cfg, linkedin_on):
    """The router applies the LinkedIn switch independently of the default backend."""
    from nora.infra.social import SocialRouter

    deps = await build_dependencies(override_config(cfg, {
        "social.enabled": True, "social.linkedin.enabled": linkedin_on,
    }))
    try:
        registry = deps.engagement._tool_registry
        social = registry._deps.social_web.social_source
        assert isinstance(social, SocialRouter)
        x = social._provider_for(("x", "search"))
        assert x is not None
        assert social._provider_for(("linkedin", "search")) is (
            x if linkedin_on else None
        )
    finally:
        await deps.background.cancel_all()


@pytest.mark.parametrize(("instagram", "summons"), [(False, False), (True, False)])
async def test_the_summons_consumer_is_not_spawned_unless_both_flags_are_on(
    cfg, instagram, summons,
):
    """The summons consumer runs only under `[social.instagram] enabled` AND
    `[social.instagram.summons] enabled` (the config refuses the second without the
    first). Off is the shipped state, and a summons spends requests on the session her
    group chats run on, so off must mean not spawned."""
    on = override_config(cfg, {
        "social.instagram.enabled": instagram,
        "social.instagram.summons.enabled": summons,
    })
    deps = await build_dependencies(on)
    try:
        assert not _spawned(deps, "SummonsConsumer.run")
    finally:
        await deps.background.cancel_all()


async def test_the_summons_consumer_is_spawned_with_both_flags_on_and_no_poller_remains(cfg):
    """The positive half, so the test above cannot pass against a feature
    that never wires at all. The consumer drains an ENABLED inbox (the same
    `summons_wired` gate), its occasion holds an `AFTER_SPEAKING` runner
    (silence is expressible) and the mode the config names. And nothing polls
    the notification feed: no poller task, no poller module."""
    import importlib.util

    on = override_config(cfg, {
        "social.instagram.enabled": True,
        "social.instagram.summons.enabled": True,
    })
    deps = await build_dependencies(on)
    try:
        (consumer,) = _spawned(deps, "SummonsConsumer.run")
        assert consumer._inbox.enabled is True
        occasion = consumer._occasion
        assert occasion.mode == "dry_run"
        spec = occasion._runner._models._spec
        assert spec.tool_choice == tool_choice.AFTER_SPEAKING
        assert not _spawned(deps, "SummonsPoller.run")
        assert importlib.util.find_spec("nora.app.summons_poller") is None
    finally:
        await deps.background.cancel_all()


async def test_the_social_poller_is_built_only_when_enabled(cfg, monkeypatch):
    """`[social.poll] enabled = false` is the shipped state, and off builds no
    poller for `__main__` to start. On, it reads through the Instagram bridge
    with the same custody every room's media takes."""
    from nora.app.social_poller import SocialPoller

    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    deps = await build_dependencies(override_config(cfg, {"social.instagram.enabled": True}))
    try:
        assert deps.social_poller is None
        assert deps.social_perception is None
    finally:
        await deps.background.cancel_all()

    deps = await build_dependencies(override_config(cfg, {
        "social.instagram.enabled": True, "social.poll.enabled": True,
    }))
    try:
        poller = deps.social_poller
        assert isinstance(poller, SocialPoller)
        assert poller._source.network == "instagram"
        assert isinstance(poller._files._media, InstagramMediaSource)
        assert poller._files._blobs is deps.blobs
        assert not await poller._event_today("nobody", ("no-unit",), datetime.now(UTC))
        # Its perception pass reads through the SAME store, the one holding
        # who opted out.
        assert deps.social_perception is not None
        assert deps.social_perception._store is poller._store
        # Recognition is off as shipped: nothing names, nothing learns.
        assert deps.social_perception._naming is None
        assert deps.recognition_loop is None
    finally:
        await deps.background.cancel_all()


async def test_recognition_names_and_learns_only_while_it_is_enabled(cfg, monkeypatch):
    """On, arriving items are named by the store that also decides, at a sighting's write,
    whether its person may be named, and the loop is there for `__main__` to start."""
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    deps = await build_dependencies(override_config(cfg, {
        "social.instagram.enabled": True, "social.poll.enabled": True,
        "media.recognition.enabled": True,
    }))
    try:
        naming = deps.social_perception._naming
        assert naming is not None
        assert deps.recognition_loop._naming is naming
        consent = naming._sightings._admission._store.writes._consent
        assert isinstance(consent, type(naming._references))
    finally:
        await deps.background.cancel_all()


# --- the graph wake -------------------------------------------------------------

async def test_the_graph_wake_builds_from_the_example_config_with_no_switch(
    cfg, tmp_path,
):
    (tmp_path / "policy.toml").write_text(_HOME_POLICY)
    assert "enabled" not in type(cfg.cognition).model_fields
    assert "enabled" not in type(cfg.dreamer).model_fields
    deps = await build_dependencies(cfg)
    assert deps.wake_poller is not None
    assert deps.dreamer_runtime is not None



async def test_the_document_tools_reach_the_registry_only_while_documents_are_on(cfg):
    """`[documents] enabled` ships false, and off the registry is built with no document
    service, so no turn is offered `document_publish` or `document_read`. A published
    document with nowhere to open it is worse than no tool."""
    off = await build_dependencies(cfg)
    assert off.engagement._tool_registry._deps.conversation.documents is None
    on = await build_dependencies(override_config(cfg, {"documents.enabled": True}))
    assert on.engagement._tool_registry._deps.conversation.documents is on.document_service


async def test_the_documents_block_reaches_the_assembler_only_while_documents_are_on(cfg):
    off = await build_dependencies(cfg)
    assert off.assembler._documents_reader is None
    on = await build_dependencies(override_config(cfg, {"documents.enabled": True}))
    assert on.assembler._documents_reader is not None


async def test_computer_sweeper_and_block_exist_only_while_on(cfg, monkeypatch):
    """Composition builds the session sweeper (and `__main__` spawns its loop) only under
    `[computer] enabled`."""
    off = await build_dependencies(cfg)
    assert off.computer_sweeper is None
    # `<computer>` likewise: no reader, so no room renders the block.
    assert off.assembler._computer_reader is None
    monkeypatch.setenv(cfg.computer.token_env, "t")
    on = override_config(cfg, {
        "computer.enabled": True, "heartbeat.enabled": False,
        "computer.sessions.sweep_interval_seconds": 42.0,
    })
    deps = await build_dependencies(on)
    assert deps.computer_sweeper is not None
    assert deps.computer_sweep_seconds == 42.0
    assert deps.assembler._computer_reader is not None
    # DEC-261: the probe of computerd exists only while on, and "off" leaves no
    # `nora_computer_up` sample (not applicable), where "on" has primed series
    # at zero and still no `up` until the first probe has run.
    assert off.computer_probe is None
    assert not [ln for ln in off.metrics.render().splitlines()
                if ln.startswith(("nora_computer_up", "nora_computer_calls_total"))]
    assert deps.computer_probe is not None
    on_lines = deps.metrics.render().splitlines()
    assert any(ln.startswith("nora_computer_calls_total{") for ln in on_lines)
    assert not [ln for ln in on_lines if ln.startswith("nora_computer_up")]


@pytest.mark.parametrize(
    "origin",
    [
        "https://12345678-1234-1234-1234-123456789012.example.com",  # UUID-shaped host
        "https://api-abcdefghijklmnop.example.com",  # key-shaped host
    ],
)
def test_a_public_url_egress_would_block_refuses_to_start(origin) -> None:
    # The validator accepts these origins; egress blocks the whole link, so every reply that
    # carried it would vanish. The boot check uses egress's own scan.
    with pytest.raises(StartupError, match="egress would block the link"):
        nora.documents.wire._require_a_sendable_public_url(origin)


@pytest.mark.parametrize("origin", ["", "https://nora.67.example", "http://localhost:3000"])
def test_a_sendable_public_url_or_none_starts(origin) -> None:
    nora.documents.wire._require_a_sendable_public_url(origin)


async def test_otp_refuses_to_start_without_its_key(cfg, monkeypatch):
    """An empty key would hash every code under nothing."""
    on = override_config(cfg, {"otp.enabled": True, "heartbeat.enabled": False})
    monkeypatch.delenv(cfg.otp.secret_env, raising=False)

    with pytest.raises(StartupError, match=cfg.otp.secret_env):
        await build_dependencies(on)


async def test_the_senders_hold_identity_toml_as_their_direct_message_allowlist(
    cfg, monkeypatch,
):
    """R-101's wiring: without `dm_recipients` reaching the adapter, every
    direct message (every one-time code included) would be refused, quietly.
    The fixture's identity.toml holds one Signal number, and that is the
    whole set."""
    on = override_config(cfg, {"otp.enabled": True, "heartbeat.enabled": False})
    monkeypatch.setenv(cfg.otp.secret_env, "k" * 32)

    deps = await build_dependencies(on)

    assert deps.otp is not None
    assert deps.registry.adapters["signal"]._sender._dm_recipients == frozenset({"+852111"})


async def test_drafts_are_composed_only_while_cards_are_on(cfg):
    """One setting decides both halves: whether she may propose words, and whether approved ones
    are sent."""
    quiet = {"heartbeat.enabled": False}
    off = await build_dependencies(override_config(cfg, quiet))
    assert off.drafts is None and "draft_create" not in off.engagement._tool_registry.budgets()

    on = await build_dependencies(override_config(
        cfg, {**quiet, "cards.enabled": True, "api.public.enabled": True}))
    assert on.drafts is not None and "draft_create" in on.engagement._tool_registry.budgets()


async def test_markdown_identity_reaches_the_live_tools(cfg, tmp_path):
    import shutil

    from nora.agent.room import Room
    from nora.domain.models import DeliveryStatus, TranscriptRow
    directory = tmp_path / "renamed-doctrine"
    shutil.copytree(cfg.doctrine.dir, directory)
    identity = directory / "core/identity.md"
    identity.write_text(
        identity.read_text().replace("display_name: Nora", "display_name: AgentAlpha")
    )
    (tmp_path / "policy.toml").write_text(_HOME_POLICY)
    deps = await build_dependencies(override_config(cfg, {"doctrine.dir": directory}))
    registry = deps.engagement._tool_registry
    registry._deps = replace(
        registry._deps,
        memory=replace(registry._deps.memory, graph_retrieval=StaticTranscriptGraph()),
    )
    own = TranscriptRow(1, "self", "PreviousLabel", 1, "I checked the venue", True,
                        DeliveryStatus.SENT, None)
    tools = {t.name: t.call for t in registry.specs(
        store=deps.record_store, conversation_id="g1", conversation_type="group",
        persons=deps.persons, deliverer=None, metrics=deps.metrics,
        room=Room(platform="signal", conversation_id="g1", roster_source=None,
                  persons=deps.persons), transcript=(own,),
    )}
    result = await tools["transcript_search"](words="checked the venue")
    assert result["status"] == "ok"
    assert result["said_by"] == [{"who": "AgentAlpha", "line": "I checked the venue"}]


async def test_every_loop_waits_on_the_nudges_its_databases_commits_send(cfg, monkeypatch):
    from nora.domain.work_nudges import WorkKind
    from nora.infra.sql.work_nudges import nudges_of

    monkeypatch.setenv(cfg.otp.secret_env, "k" * 32)
    deps = await build_dependencies(override_config(cfg, {
        "otp.enabled": True, "compute.enabled": True, "subagent.enabled": True,
    }))
    try:
        nudges = nudges_of(deps.record_store._engine)
        (jobs,) = _spawned(deps, "ComputeJobPoller.run")
        pauses = {
            WorkKind.DUE_TIME: deps.graph_observe._pause,
            WorkKind.REMINDER: deps.proactive_poller._pause,
            WorkKind.REFLECTION: deps.wake_poller._pause,
            WorkKind.JOB_RESULT: jobs._pause, WorkKind.SIGN_IN_CODE: deps.otp._pause,
        }
        assert {kind: set(nudges._pauses[kind]) for kind in pauses} == {
            kind: {pause} for kind, pause in pauses.items()}
        # Room work is waited for by lanes that make their pause as they start.
        assert {deps.bridge_runtime.runner._nudges, deps.subagent_backend._nudges,
                deps.wake_poller._nudges, deps.proactive_poller._nudges, jobs._nudges} == {nudges}
    finally:
        await deps.background.cancel_all()


async def test_the_reader_that_marks_arrivals_is_the_one_that_reads_what_is_owed(
    cfg, monkeypatch,
):
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    deps = await build_dependencies(cfg)
    try:
        assert isinstance(deps.owed_readings._owed, SqlOwedReadings)
        assert deps.ingest._comprehension is deps.owed_readings
    finally:
        await deps.background.cancel_all()


@pytest.mark.parametrize("served", [True, False])
async def test_a_groups_music_is_asked_for_in_a_chat_only_where_its_list_is_served(cfg, served):
    deps = await build_dependencies(override_config(cfg, {"api.public.enabled": served}))
    assert (deps.engagement._tool_registry._deps.conversation.music.group is not None) is served


@pytest.mark.parametrize("enabled", [False, True])
async def test_the_compute_lease_keeper_runs_whether_or_not_a_poller_does(
    cfg, no_build_stamp, enabled,
):
    """Any process can open a job (a deferred computer delivery needs no poller), so its leases
    are renewed in every configuration; neither config here spawns a poller. It recovers only
    where a fire path can tell, and never fails a video job, with or without its backend."""
    deps = await build_dependencies(override_config(
        cfg, {"compute.enabled": enabled, "heartbeat.enabled": False}))
    try:
        [keeper] = [t.get_coro().cr_frame.f_locals for t in deps.background._tasks
                    if t.get_coro().__qualname__ == "keep_leases"]
        assert (keeper["tell"] is not None) is enabled  # compute off wires no fire path
        assert keeper["durable_kinds"] == {"video"}
        assert _spawned(deps, "ComputeJobPoller.run") == []
    finally:
        await deps.background.cancel_all()


async def test_an_intention_made_in_a_room_ends_at_its_deadline(cfg):
    """Not while the room is being spoken in; the observer finds it under the slots' own key."""
    deps = await build_dependencies(cfg)
    try:
        engine = deps.record_store._engine
        await intention(
            SimpleNamespace(graph=SqlCognitiveGraph(engine)), "due", unit="nora",
            origin_room="signal:g1", deadline=datetime(2026, 11, 1, 13, tzinfo=UTC),
        )

        async def ticked():
            assert await deps.graph_observe.tick()
            async with engine.connect() as conn:
                row = await conn.execute(sa.select(INTENTION.c.state, INTENTION.c.ending))
                return tuple(row.one())

        assert await deps.slots.try_acquire(("signal", "g1")) is not None
        assert await ticked() == ("open", None)
        await deps.slots.release_and_dispatch(("signal", "g1"))
        assert await ticked() == ("ended", "unknown")
    finally:
        await deps.background.cancel_all()


async def test_the_location_reads_count_in_the_analytics_zone(cfg):
    """The summaries are written in `[analytics] tz_name`, so the tools read them in it."""
    deps = await build_dependencies(override_config(cfg, {"analytics.tz_name": "Europe/London"}))

    assert deps.engagement._tool_registry._deps.location.mobility.tz_name == "Europe/London"
