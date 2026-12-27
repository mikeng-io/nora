"""The composition root is the ONE place that reads config. Everything else
receives dependencies. This test pins that property."""

import ast
import base64
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nora.__main__ import App
from nora.app.composition import (
    Dependencies,
    build_dependencies,
)
from nora.app.startup import StartupError
from nora.config import MediaConfig, load
from nora.domain.models import NormalizedMessage
from nora.infra.blobs import FilesystemBlobStore, RustfsBlobStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.media.app.small_copies import SmallCopies
from nora.memory import DeliveryArbitration
from nora.platform.bridge.client import BridgeMediaSource
from nora.platform.bridge.serving import bridge_services, not_set_up_part
from nora.platform.discord.media import DiscordMediaSource
from nora.platform.registry import MediaSourceRegistry
from nora.platform.signal.media import SignalMediaSource
from nora.web.v1.services import issue_service_credential
from tests.builders import override_config
from tests.conftest import RUSTFS_TEST_PASSWORD, RUSTFS_TEST_USER

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
async def owned_dependencies(clean_pg_url, monkeypatch, request):
    build = build_dependencies
    owned = []

    async def build_owned(cfg, **kwargs):
        deps = await build(cfg, **kwargs)
        owned.append(deps)
        return deps

    monkeypatch.setattr(request.module, "build_dependencies", build_owned)
    yield
    for deps in reversed(owned):
        await deps.background.cancel_all()
        await deps.audit.aclose()



@pytest.fixture
def cfg(tmp_path, monkeypatch, clean_pg_url, example_config_path, owned_dependencies):
    # `clean_pg_url` (tests/conftest.py) supplies a reset module database and exports
    # DATABASE_URL, which build_dependencies() reads (store.database_url_env) to run
    # migrations and wire the store: a throwaway database, never production.
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    # config.example.toml's identity_file ("identity.toml") resolves relative to
    # the config file's own directory (nora/config.py's path-resolution context);
    # build_dependencies() calls load_persons() against it, so it must exist.
    (tmp_path / "identity.toml").write_text(
        '[persons.miles]\nname = "Miles"\n[[persons.miles.signal]]\nphone = "+852111"\n'
    )
    # policy.toml resolves the same way. `persons = "*"` keeps these wiring tests about
    # the dependency graph rather than the allowlist. `label` is required at startup (an
    # unlabelled allowed room is a `PolicyError`, the way a second home room is), so this
    # fixture's room needs one for `load_policy` to succeed.
    (tmp_path / "policy.toml").write_text(
        'default = "deny"\n[[conversations]]\nplatform = "signal"\n'
        'id = "g1"\nlabel = "g1"\npersons = "*"\n'
    )
    # A fixed account and direct mode: the graph under test holds signal-cli itself, and starts
    # without asking a daemon or a bridge who she is. Files go to a throwaway directory.
    # The instructions are read where they are: a relative path would start at the copied file.
    return override_config(load(example_config_path), {
        "store.data_dir": tmp_path,
        "platforms.signal.mode": "direct",
        "platforms.signal.base_url": "http://127.0.0.1:18080",
        "platforms.signal.account": "+85290000100",
        "doctrine.dir": ROOT / "nora" / "doctrine",
        "dreamer.dir": ROOT / "nora" / "prompts" / "reflection",
    })


async def test_build_dependencies_returns_the_wired_graph(cfg, tmp_path):
    deps = await build_dependencies(cfg)
    assert isinstance(deps, Dependencies)
    assert deps.audit is not None
    assert deps.persons is not None
    assert deps.metrics is not None
    assert deps.policy is not None
    assert deps.assembler is not None
    assert deps.ingest is not None
    assert deps.engagement is not None
    assert deps.dispatcher is not None
    assert deps.access.tells_faces.__module__ == "nora.agent.face_names", "else no chat is told"


async def test_the_trigger_phrase_engages_by_default(cfg):
    """`[engagement.trigger].enabled` defaults to True: the trigger phrase engages her on
    every deployment, so the wired `CompositePolicy` must include `TriggerTextPolicy` when
    the key is left at its default."""
    deps = await build_dependencies(cfg)
    msg = NormalizedMessage(
        platform="signal", conversation_id="g1", conversation_type="group",
        sender_id="+852111", sender_name="Miles", timestamp=1,
        body="nora.000 you around?", raw={},
    )

    decision = await deps.policy.should_engage(message=msg)

    assert decision.engage is True
    assert decision.reason == "trigger_text"


async def test_disabling_the_trigger_removes_only_that_path(cfg):
    """Turning the flag off narrows `CompositePolicy` down to `MentionPolicy` +
    `ReplyToNoraPolicy` — the trigger PHRASE alone stops matching, which is
    the only property this test needs to pin (the two structural policies
    have their own coverage in `tests/unit/test_ingest_policy.py`)."""
    disabled = override_config(cfg, {"engagement.trigger.enabled": False})
    deps = await build_dependencies(disabled)
    msg = NormalizedMessage(
        platform="signal", conversation_id="g1", conversation_type="group",
        sender_id="+852111", sender_name="Miles", timestamp=1,
        body="nora.000 you around?", raw={},
    )

    decision = await deps.policy.should_engage(message=msg)

    assert decision.engage is False
    assert decision.reason == "no_trigger"


async def test_dependencies_speaker_is_none_when_tts_is_disabled(cfg, monkeypatch):
    """`[speech.tts]` ships INERT like every other optional capability: the
    template config has `enabled = false`, so even with a key in the
    environment the root wires no speaker and nothing about the deployment
    changes."""
    monkeypatch.setenv("MINIMAX_CN_API_KEY", "test-minimax-key")
    deps = await build_dependencies(cfg)
    assert deps.speaker is None


async def test_dependencies_speaker_is_none_when_tts_is_enabled_but_keyless(cfg, monkeypatch):
    """The keyless-`route_search`/`search` shape: enabled with a provider named but the env var
    unset is a loud warning and NO speaker, never a speaker that fails on every call."""
    monkeypatch.delenv("MINIMAX_CN_API_KEY", raising=False)
    keyless = override_config(cfg, {
        "speech.tts.enabled": True,
        "speech.tts.provider": "minimax_cn",
    })
    deps = await build_dependencies(keyless)
    assert deps.speaker is None


async def test_dependencies_builds_a_speaker_when_tts_is_enabled_and_keyed(cfg, monkeypatch):
    from nora.infra.tts import MiniMaxTtsSpeaker

    monkeypatch.setenv("MINIMAX_CN_API_KEY", "test-minimax-key")
    keyed = override_config(cfg, {
        "speech.tts.enabled": True,
        "speech.tts.provider": "minimax_cn",
        "speech.tts.voice": "Cantonese_CuteGirl",
    })
    deps = await build_dependencies(keyed)
    assert isinstance(deps.speaker, MiniMaxTtsSpeaker)


@pytest.mark.parametrize(("mode", "kind"), [
    ("off", type(None)), ("normalise", "_NormaliseOnly"), ("model", "SpeechFormatter"),
])
async def test_the_speech_formatter_is_wired_by_its_mode(cfg, monkeypatch, mode, kind):
    """`off` (the template's value) wires NO formatter, so the speaker sends her reply
    exactly as written; the other two modes wire the deterministic half alone or the model
    call."""
    monkeypatch.setenv("MINIMAX_CN_API_KEY", "test-minimax-key")
    keyed = override_config(cfg, {
        "speech.tts.enabled": True,
        "speech.tts.provider": "minimax_cn",
        "speech.tts.format.mode": mode,
    })
    deps = await build_dependencies(keyed)
    formatter = deps.speaker._formatter  # type: ignore[union-attr]
    if kind is type(None):
        assert formatter is None
    else:
        assert type(formatter).__name__ == kind


async def test_the_doctrine_the_root_builds_carries_no_capability_section(cfg):
    """DEC-150: the composition root must not wire a capability block.

    The store assembles only the authored sections; the schema is the single source of
    truth for what she can do. If the root passes a `capability=` argument, the generated
    section reappears and this reddens (and `DoctrineStore` does not accept the
    parameter)."""
    deps = await build_dependencies(cfg)
    text = deps.doctrine.doctrine_text
    assert '<section kind="capability"' not in text
    # The capability block's signature line was "- <tool> — <when clause>".
    # Assert that shape is gone: no bullet that begins with a registered tool
    # name followed by an em-dash.
    import re

    from nora.agent.catalog.entries import NATIVE_TOOLS
    names = "|".join(re.escape(n) for n in NATIVE_TOOLS)
    assert not re.search(rf"^- ({names}) — ", text, re.MULTILINE), "tool-catalogue line present"


async def test_the_runtime_context_carries_the_configured_language_tag(cfg):
    """The composition root must hand the loader `doctrine.language_hint`, or every tag's
    runtime_context ships a blank `language:` line and the model is never told, from
    outside, what to speak. The value is a BCP 47 tag (RFC 5646), asserted against the
    real assembled runtime_context. Drop `language_hint=` from the root and the line reads
    `language:` with nothing after it, and this goes red.
    """
    deps = await build_dependencies(cfg)
    assert "language: yue-Hant-HK" in deps.doctrine.runtime_context
    assert "language: \n" not in deps.doctrine.runtime_context


async def test_the_root_hands_the_loader_the_tool_names_its_gate_needs(cfg, tmp_path, monkeypatch):
    """Only supplying the catalogue lets the loader recognize the single-word name."""
    import shutil

    from nora.app import composition_stores

    names = composition_stores.tool_names
    monkeypatch.setattr(composition_stores, "tool_names", lambda: (*names(), "about"))
    d = tmp_path / "doctrine"
    shutil.copytree(ROOT / "nora" / "doctrine", d)
    conduct = d / "rooms" / "conduct.md"
    conduct.write_text(conduct.read_text().replace(
        "# Read the situation",
        "Reach for `about` when you need to.\n\n# Read the situation", 1))
    with pytest.raises(StartupError, match="may not name a tool"):
        await build_dependencies(override_config(cfg, {"doctrine.dir": d}))


async def test_the_nora_aipeer_id_is_reserved_and_no_human_may_hold_it(cfg):
    """The aiPeer id is `[agent].name`, Nora's own person id. A human mapped to it
    would be read as her. Setting `agent.name` to an existing person id ("miles" in
    this fixture) must refuse to start, not silently merge the two."""
    with pytest.raises(StartupError, match="reserved for Nora"):
        await build_dependencies(override_config(cfg, {"agent.name": "miles"}))


async def test_nora_starts_with_nothing_connected_and_is_well(cfg, tmp_path, aiohttp_client):
    """No platform is on, Signal included, and the contract allows nothing yet: a first set-up,
    not a fault (docs/design/platform/README.md «Without an account»)."""
    (tmp_path / "policy.toml").write_text('default = "deny"\n')
    nothing = override_config(cfg, {"platforms.signal.enabled": False})

    deps = await build_dependencies(nothing)

    assert (deps.adapter, deps.account, len(deps.registry)) == (None, None, 0)
    client = await aiohttp_client(App(cfg=nothing, deps=deps).health_app(started_at=time.time()))
    response = await client.get("/health")
    body = await response.json()
    assert (response.status, body["platforms"]) == (200, {}), body


async def test_a_platform_on_record_as_up_is_signed_out_when_its_bridge_waits(
    cfg, monkeypatch, clean_pg_url, aiohttp_server,
):
    """Her own record is what tells a lost account from one never set up, so the root wires it."""
    credential, recogniser = issue_service_credential()
    bridge = await aiohttp_server(
        not_set_up_part("telegram", services=bridge_services(recogniser)))
    monkeypatch.setenv("TELEGRAM_BRIDGE_CREDENTIAL", credential)
    monkeypatch.setenv("NORA_REDIS_URL", "redis://127.0.0.1:1/0")
    on = override_config(cfg, {
        "platforms.signal.enabled": False, "platforms.telegram.enabled": True,
        "platforms.telegram.base_url": str(bridge.make_url("")).rstrip("/")})

    first = await build_dependencies(on)
    assert first.registry.state_of("telegram") == "not_set_up"
    engine = create_sql_engine(clean_pg_url)
    try:
        assert await SqlSourceHealthLog(engine).record(
            source="telegram", scope="", event="transition", outcome="up", at_ms=1)
    finally:
        await engine.dispose()
    after = await build_dependencies(on)

    assert after.registry.state_of("telegram") == "degraded"
    assert (await after.registry.get("telegram").health()).signed_out


@pytest.mark.parametrize("had_rooms", [True, False])
async def test_a_start_that_allows_nothing_warns_and_says_when_rooms_were_allowed_before(
    cfg, tmp_path, caplog, had_rooms,
):
    boot = tmp_path / "config.toml"
    boot.write_text("# booted\n")
    nothing = override_config(cfg, {"platforms.signal.enabled": False})
    if had_rooms:
        await build_dependencies(nothing, boot_config=(boot, boot.read_bytes()))
    (tmp_path / "policy.toml").write_text('default = "deny"\n')
    caplog.clear()

    await build_dependencies(nothing, boot_config=(boot, boot.read_bytes()))

    (said,) = [r.getMessage() for r in caplog.records
               if r.levelname == "WARNING" and "lists no conversation" in r.getMessage()]
    assert ("listed rooms" in said) is had_rooms


def test_build_dependencies_never_wires_the_real_database(cfg, tmp_path, clean_pg_url):
    """A fixture that forgot to point the store at a throwaway database would wire a real
    SqlRecordStore against production. The store's URL comes from DATABASE_URL, which
    `clean_pg_url` set to an ephemeral `t_…` database; the media root is under tmp_path. Both
    being throwaways is what proves it."""
    assert os.environ["DATABASE_URL"] == clean_pg_url
    assert "/t_" in clean_pg_url                          # the ephemeral-database marker
    assert cfg.store.data_dir == tmp_path


async def test_dependencies_do_not_expose_settings(cfg):
    """A stage must never be able to reach the whole config through its deps —
    that is how a god object grows back."""
    deps = await build_dependencies(cfg)
    assert not hasattr(deps, "config")
    assert not hasattr(deps, "settings")


async def test_media_custody_is_off_when_the_key_env_is_unset(cfg):
    """config.example.toml ships `[media] enabled = true`, but the key env var
    is not set in this fixture — so custody degrades to OFF (never a crash), and
    the ingest pipeline is wired with no source and no store. That is the one
    state `nora.ingest.stages.media` counts as `not_configured`."""
    deps = await build_dependencies(cfg)
    assert deps.ingest._media_sources is None
    assert deps.ingest._blobs is None
    assert deps.story_expiry is None, "no bytes in custody, none to expire"


async def test_a_valid_key_turns_media_custody_on_with_an_encrypting_store(cfg, monkeypatch):
    """A base64 32-byte key present in the named env var is what wires the
    MediaSourceRegistry (Signal + Discord) + the encrypting FilesystemBlobStore
    into the pipeline."""
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    deps = await build_dependencies(cfg)
    assert isinstance(deps.ingest._media_sources, MediaSourceRegistry)
    assert isinstance(deps.ingest._media_sources.for_platform("signal"), SignalMediaSource)
    assert isinstance(deps.ingest._media_sources.for_platform("discord"), DiscordMediaSource)
    # Instagram is wired whether or not it is enabled: without a source every attachment is
    # counted `not_supported` and is a bare `[image]` with no handle.
    assert isinstance(deps.ingest._media_sources.for_platform("instagram"), BridgeMediaSource)
    assert isinstance(deps.ingest._blobs, FilesystemBlobStore)
    # A story frame's bytes are deleted only once an operator turns it on.
    assert deps.story_expiry is None, "[social] story_expiry_enabled is off by default"

async def test_a_config_that_names_neither_previews_nor_recognition_starts_neither(
    cfg, monkeypatch,
):
    """Files are kept and posts are read, so each would have all it needs once turned on."""
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    unnamed = MediaConfig.model_fields
    cfg = override_config(cfg, {
        "social.instagram.enabled": True, "social.poll.enabled": True,
        "media.small_copies": unnamed["small_copies"].default,
        "media.recognition": unnamed["recognition"].default,
    })

    async def copies(cfg):
        deps = await build_dependencies(cfg)
        [loop] = [loop for loop in deps.area_loops if isinstance(loop, SmallCopies)]
        return deps, loop

    off, loop = await copies(cfg)
    assert off.recognition_loop is None and off.social_perception._naming is None
    assert loop._making is False, "it only deletes, and here there is nothing to delete"
    on, loop = await copies(override_config(cfg, {
        "media.small_copies": True, "media.recognition.enabled": True}))
    assert on.recognition_loop is not None and on.social_perception._naming is not None
    assert loop._making is True



async def test_story_expiry_runs_on_custodys_store_once_turned_on(cfg, monkeypatch):
    """With custody on and `[social] story_expiry_enabled`, the pass is built
    on the store custody writes to, poller on or off (`[social.poll]` is off
    in the template)."""
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    on = cfg.model_copy(update={
        "social": cfg.social.model_copy(update={"story_expiry_enabled": True}),
    })
    deps = await build_dependencies(on)
    assert deps.story_expiry is not None
    assert deps.story_expiry._blobs is deps.ingest._blobs


async def test_an_enabled_instagram_gets_its_own_roster_even_while_degraded(cfg, monkeypatch):
    """ONE ROSTER PER PLATFORM: Instagram's is built even for a DEGRADED adapter.

    Without one `member_list` is `unavailable`, `location_read` refuses and mentions stay plain
    text; a checkpoint clears without restart. The READ fails closed."""
    from nora.platform.bridge.client import BridgeRoster

    monkeypatch.setenv("INSTAGRAM_BRIDGE_CREDENTIAL", "generated-credential")
    monkeypatch.setenv("WHATSAPP_BRIDGE_CREDENTIAL", "another-credential")
    monkeypatch.setattr("nora.platform.registry._BRIDGE_IDENTITY_WAIT_SECONDS", 0)
    monkeypatch.setenv("NORA_REDIS_URL", "redis://127.0.0.1:1/0")
    deps = await build_dependencies(override_config(cfg, {
        "platforms.instagram.enabled": True,
        "platforms.instagram.base_url": "http://127.0.0.1:1",
        "platforms.whatsapp.enabled": True, "platforms.whatsapp.base_url": "http://127.0.0.1:1",
    }))
    assert isinstance(deps.engagement._rosters.get("whatsapp"), BridgeRoster)

    assert "instagram" in deps.registry
    assert deps.registry.get("instagram").degraded, "the fixture cannot reach a bridge"
    roster = deps.engagement._rosters.get("instagram")
    assert isinstance(roster, BridgeRoster)
    assert roster.platform == "instagram"
    # Not Signal's, which has never heard of an Instagram thread id and would
    # answer `available=False` forever — fail-closed, and therefore invisible.
    assert deps.engagement._rosters["signal"] is not roster


async def test_the_agents_composed_rosters_record_what_they_see(cfg, tmp_path, monkeypatch):
    """The agent (`boot_config`) records each platform's roster read on change
    (`nora.app.audience`); any other composition, a subject, records none."""
    from nora.app.audience import RecordingRoster

    monkeypatch.setenv("WHATSAPP_BRIDGE_CREDENTIAL", "generated-credential")
    monkeypatch.setattr("nora.platform.registry._BRIDGE_IDENTITY_WAIT_SECONDS", 0)
    monkeypatch.setenv("NORA_REDIS_URL", "redis://127.0.0.1:1/0")
    on = override_config(cfg, {
        "platforms.whatsapp.enabled": True, "platforms.whatsapp.base_url": "http://127.0.0.1:1",
    })
    boot = tmp_path / "config.toml"
    boot.write_text("# booted\n")
    deps = await build_dependencies(on, boot_config=(boot, boot.read_bytes()))
    assert set(deps.engagement._rosters) >= {"signal", "whatsapp"}
    assert all(isinstance(r, RecordingRoster) for r in deps.engagement._rosters.values())
    stubbed = await build_dependencies(on)
    assert set(stubbed.engagement._rosters) >= {"signal", "whatsapp"}
    assert not any(isinstance(r, RecordingRoster) for r in stubbed.engagement._rosters.values())


async def test_a_disabled_instagram_gets_no_roster(cfg):
    """A roster for a platform with no adapter would be a client nothing can
    use — and `Room` reads `rosters.get(platform)`, so a stray entry would be
    reached by nothing but a misconfiguration."""
    deps = await build_dependencies(cfg)

    assert "instagram" not in deps.registry
    assert "instagram" not in deps.engagement._rosters


async def test_rustfs_disabled_keeps_the_filesystem_store(cfg, monkeypatch):
    """`[media.rustfs].enabled` defaults False (DEC-136) — a config.toml
    written before this existed must keep writing to the filesystem exactly
    as before, with no new failure mode to configure around."""
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    deps = await build_dependencies(cfg)
    assert isinstance(deps.ingest._blobs, FilesystemBlobStore)


async def test_rustfs_enabled_with_no_endpoint_falls_back_to_the_filesystem(
    cfg, monkeypatch,
):
    """`enabled = true` with a blank endpoint is a misconfiguration, not a
    startup failure — media is a bonus (the section's own docstring), so this
    degrades to the same filesystem store an unset key already degrades to."""
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    deps = await build_dependencies(
        override_config(cfg, {"media.rustfs.enabled": True})
    )
    assert isinstance(deps.ingest._blobs, FilesystemBlobStore)


async def test_rustfs_enabled_with_unresolved_credentials_falls_back(cfg, monkeypatch):
    """`endpoint` set but the named credential env vars are not exported —
    the same "a bonus feature never crashes the daemon" posture as a
    misconfigured encryption key."""
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    deps = await build_dependencies(override_config(cfg, {
        "media.rustfs.enabled": True,
        "media.rustfs.endpoint": "http://rustfs:9000",
    }))
    assert isinstance(deps.ingest._blobs, FilesystemBlobStore)


async def test_rustfs_enabled_and_reachable_wires_a_rustfs_blob_store(
    cfg, monkeypatch, rustfs_container,
):
    """The happy path: a real, reachable RustFS with resolved credentials is
    what actually wires `RustfsBlobStore` into the pipeline — everything
    about ITS behaviour (put/get, dedup, encryption-through) is already
    covered by tests/contract/test_blob_store_contract.py; this test is only
    about the WIRING decision."""
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("RUSTFS_ACCESS_KEY_TEST", RUSTFS_TEST_USER)
    monkeypatch.setenv("RUSTFS_SECRET_KEY_TEST", RUSTFS_TEST_PASSWORD)
    endpoint = (
        f"http://{rustfs_container.get_container_host_ip()}:"
        f"{rustfs_container.get_exposed_port(9000)}"
    )
    deps = await build_dependencies(override_config(cfg, {
        "media.rustfs.enabled": True,
        "media.rustfs.endpoint": endpoint,
        "media.rustfs.bucket": f"composition-test-{uuid.uuid4().hex[:8]}",
        "media.rustfs.access_key_env": "RUSTFS_ACCESS_KEY_TEST",
        "media.rustfs.secret_key_env": "RUSTFS_SECRET_KEY_TEST",
    }))
    assert isinstance(deps.ingest._blobs, RustfsBlobStore)


async def test_rustfs_unreachable_at_startup_falls_back_rather_than_crashing(
    cfg, monkeypatch,
):
    """A fully-configured RustFS that is simply not there (network refused)
    must degrade the same way a misconfiguration does — this runs BEFORE the
    ingest pipeline's own per-message protection exists
    (nora.ingest.stages.media._take), so an unhandled exception here would
    take the whole daemon down over a bonus feature."""
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("RUSTFS_ACCESS_KEY_TEST", "irrelevant")
    monkeypatch.setenv("RUSTFS_SECRET_KEY_TEST", "irrelevant")
    deps = await build_dependencies(override_config(cfg, {
        "media.rustfs.enabled": True,
        # Port 1 on loopback: nothing listens there, so this is a clean
        # connection-refused rather than a slow timeout — the test stays fast.
        "media.rustfs.endpoint": "http://127.0.0.1:1",
        "media.rustfs.access_key_env": "RUSTFS_ACCESS_KEY_TEST",
        "media.rustfs.secret_key_env": "RUSTFS_SECRET_KEY_TEST",
    }))
    assert isinstance(deps.ingest._blobs, FilesystemBlobStore)


async def test_a_malformed_key_degrades_to_off_rather_than_crashing(cfg, monkeypatch):
    """The deliberate asymmetry with the LLM key: media is a bonus, so a bad key
    is custody OFF (warned), never a startup failure and never plaintext."""
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", "not-a-valid-base64-32-byte-key!!")
    deps = await build_dependencies(cfg)
    assert deps.ingest._media_sources is None
    assert deps.ingest._blobs is None


async def test_media_disabled_is_off_even_with_a_valid_key(cfg, monkeypatch):
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    deps = await build_dependencies(override_config(cfg, {"media.enabled": False}))
    assert deps.ingest._media_sources is None
    assert deps.ingest._blobs is None


async def test_the_chat_can_turn_recognition_off_only_where_recognition_runs(cfg):
    off = await build_dependencies(cfg)
    assert "recognition_cancel" in off.engagement._tool_registry._withheld
    on = await build_dependencies(override_config(cfg, {"media.recognition.enabled": True}))
    assert "recognition_cancel" not in on.engagement._tool_registry._withheld


async def test_heartbeat_config_wires_only_the_graph_proactive_poller(cfg):
    """Only the live app starts the composed proactive poller in the background."""
    on = override_config(cfg, {
        "heartbeat.enabled": True, "heartbeat.tick_seconds": 42, "heartbeat.timeout_seconds": 71,
    })
    deps = await build_dependencies(on)
    try:
        App(cfg=on, deps=deps, driven=True)._start_clocks()
        assert not _spawned(deps, "ProactivePoller.run")
        App(cfg=on, deps=deps)._start_clocks()
        loops = [
            task.get_coro().cr_frame.f_locals["self"]
            for task in deps.background._tasks
            if task.get_coro().__qualname__ == "HeartbeatLoop.run"
        ]
        assert loops == []
        [poller] = [
            task.get_coro().cr_frame.f_locals["self"]
            for task in deps.background._tasks
            if task.get_coro().__qualname__ == "ProactivePoller.run"
        ]
        assert poller._tick_seconds == 42
        assert poller._bound.total_seconds() == 71
        assert isinstance(poller._proactive._recheck, DeliveryArbitration)
    finally:
        await deps.background.cancel_all()


def _spawned(deps, qualname: str) -> list:
    """Every live background task running `qualname`, as its `self`."""
    return [
        task.get_coro().cr_frame.f_locals["self"]
        for task in deps.background._tasks
        if task.get_coro().__qualname__ == qualname
    ]


async def test_compute_boot_recovery_sweeps_a_stranded_row_even_when_disabled(cfg, clean_pg_url):
    """Mirrors `test_boot_recovery_counts_the_rows_it_swept`: a `FIRING` `ComputeJob` (a
    crash mid-delivery) must resolve to `FAILED` at boot whether or not `[compute]
    enabled` is true. That is the point of the unconditional `compute_poller_recover` call
    in `build_dependencies` (composition.py, beside `reminders`' own unconditional sweep):
    gating it behind `cfg.compute.enabled` would leave a row stranded forever on a
    deployment that crashed with compute on and was then switched off.
    `cfg.compute.enabled` is False here (the shipped default); the sweep must still run.
    """
    from nora.domain.compute import ComputeJob, ComputeJobState
    from nora.infra.sql import create_sql_engine
    from nora.infra.sql.compute_jobs import JobLease, SqlComputeJobStore

    assert cfg.compute.enabled is False

    store = SqlComputeJobStore(create_sql_engine(clean_pg_url), lease=JobLease(owner="before"))
    now = datetime.now(UTC)
    await store.create(ComputeJob(
        id=uuid.uuid4(), backend_job_id="job_stranded", task="make a chart",
        artifact_id=None, platform="signal", conversation_id="g1",
        conversation_type="group", requester_person_id="miles",
        created_at=now - timedelta(hours=1), state=ComputeJobState.FIRING,
        completed_at=None, result_url=None, result_summary=None, error=None,
        task_sha256="hash-task", context_sha256="hash-context", kind="subagent",
    ))
    await store.release()  # the process before this boot is gone
    await store.aclose()

    deps = await build_dependencies(cfg)

    assert deps.metrics.get(
        "nora_compute_jobs_delivered_total", outcome="failed_error",
    ) == 1


@pytest.mark.parametrize("token", [None, "", "   "])
async def test_computer_refuses_to_start_without_its_token(cfg, monkeypatch, token):
    """`[computer] enabled` with computerd's bearer token unset or blank refuses to start
    (R-5), the `policy.toml` discipline: otherwise every computer call would answer
    `unavailable` from computerd's 401, in front of the group, for a fault only the
    operator can fix. The variable NAME is read off `cfg` (DEC-8)."""
    on = override_config(cfg, {"computer.enabled": True, "heartbeat.enabled": False})
    if token is None:
        monkeypatch.delenv(cfg.computer.token_env, raising=False)
    else:
        monkeypatch.setenv(cfg.computer.token_env, token)

    with pytest.raises(StartupError, match=cfg.computer.token_env):
        await build_dependencies(on)


async def test_compute_enabled_without_an_adapter_boots_and_spawns_no_poller(
    cfg, monkeypatch, no_build_stamp,
):
    """The outbox, poller and boot recovery are generic deferred delivery, so with `[subagent]`
    off a config saying `[compute] enabled = true` must still BOOT and spawn no poller: with no
    `ComputeBackend` it would claim `pending` rows it cannot answer. Reads `background._tasks`."""
    on = override_config(cfg, {"compute.enabled": True, "heartbeat.enabled": False})
    deps = await build_dependencies(on)
    try:
        assert _spawned(deps, "ComputeJobPoller.run") == []
    finally:
        await deps.background.cancel_all()


async def test_composition_wires_graph_and_observation_reads(cfg, no_build_stamp):
    deps = await build_dependencies(cfg)
    try:
        registry = deps.engagement._tool_registry
        assert registry._graph_retrieval is not None and registry._observations is not None
        assert {"graph_search", "observation_query"}.isdisjoint(registry._withheld)
    finally:
        await deps.background.cancel_all()


async def test_subagent_off_registers_no_backend(cfg, no_build_stamp):
    """`[subagent] enabled = false` is the shipped default: nothing is built, nothing is
    registered with the poller, and boot is unchanged."""
    assert cfg.subagent.enabled is False
    deps = await build_dependencies(cfg)
    try:
        assert deps.subagent_backend is None
        # and the four model-facing tools are withheld from every turn
        from nora.agent.catalog.groups import SUBAGENT_TOOLS

        assert deps.engagement._tool_registry._withheld >= SUBAGENT_TOOLS
    finally:
        await deps.background.cancel_all()


async def test_subagent_on_registers_its_backend_under_its_kind_and_the_poller_runs(
    cfg, no_build_stamp,
):
    """On, the worker is the one `ComputeBackend` the poller resolves by kind `subagent`, and
    the poller (which needs a backend to be spawned) runs."""
    from nora.app.subagent_backend import SubagentBackend

    on = override_config(cfg, {
        "compute.enabled": True, "subagent.enabled": True,
        "heartbeat.enabled": False,
    })
    deps = await build_dependencies(on)
    try:
        assert isinstance(deps.subagent_backend, SubagentBackend)
        # the tools are offered, and their desk launches into THIS backend
        from nora.agent.catalog.groups import SUBAGENT_TOOLS

        registry = deps.engagement._tool_registry
        assert registry._withheld.isdisjoint(SUBAGENT_TOOLS)
        assert registry._subagent._worker is deps.subagent_backend
        (poller,) = _spawned(deps, "ComputeJobPoller.run")
        assert dict(poller._backends) == {"subagent": deps.subagent_backend}
    finally:
        await deps.background.cancel_all()


async def test_video_off_builds_nothing_and_withholds_the_tool(cfg, no_build_stamp):
    """`[video_gen] enabled = false`, the shipped default: no backend, no tool."""
    assert cfg.video_gen.enabled is False
    deps = await build_dependencies(cfg)
    try:
        registry = deps.engagement._tool_registry
        assert "video_create" in registry._withheld and registry._video is None
    finally:
        await deps.background.cancel_all()


async def test_video_on_without_its_key_boots_and_withholds_the_tool(
    cfg, monkeypatch, no_build_stamp,
):
    """Enabled with the key unset is a wiring gap: boot goes on, the tool is withheld, and
    no backend is registered with the poller. Never a crash."""
    monkeypatch.delenv("MINIMAX_CN_API_KEY", raising=False)
    on = override_config(cfg, {"compute.enabled": True, "video_gen.enabled": True,
                               "heartbeat.enabled": False})
    deps = await build_dependencies(on)
    try:
        registry = deps.engagement._tool_registry
        assert "video_create" in registry._withheld and registry._video is None
        assert _spawned(deps, "ComputeJobPoller.run") == []
    finally:
        await deps.background.cancel_all()


async def test_video_on_with_its_key_registers_its_backend_under_its_kind(
    cfg, monkeypatch, no_build_stamp,
):
    from nora.infra.video_gen import MiniMaxVideoBackend

    monkeypatch.setenv("MINIMAX_CN_API_KEY", "test-key")
    on = override_config(cfg, {"compute.enabled": True, "video_gen.enabled": True,
                               "heartbeat.enabled": False})
    deps = await build_dependencies(on)
    try:
        registry = deps.engagement._tool_registry
        assert "video_create" not in registry._withheld and registry._video is not None
        (poller,) = _spawned(deps, "ComputeJobPoller.run")
        assert isinstance(poller._backends["video"], MiniMaxVideoBackend)
    finally:
        await deps.background.cancel_all()


def _resolved_module_name(rel: Path) -> str:
    """The dotted module name `nora/<rel>` would have at import time, e.g.
    `infra/sql/migrations_runner.py` -> `nora.infra.sql.migrations_runner`."""
    parts = rel.with_suffix("").parts
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(("nora", *parts))


def _resolve_import_from(module_name: str, node: ast.ImportFrom) -> str:
    """Resolve an `ast.ImportFrom` node's target to a fully-qualified dotted name,
    following Python's own relative-import rule so `from ..config import X` inside
    a deeply nested module resolves to the package it actually names — not to
    whatever text happens to follow the dots."""
    if node.level == 0:
        return node.module or ""
    # node.level dots: 1 means "this module's own package"; each extra dot climbs
    # one more level. A non-package module's own package is its dotted name minus
    # its last component.
    package_parts = module_name.split(".")[:-1]
    base_parts = package_parts[: len(package_parts) - (node.level - 1)]
    if node.module:
        base_parts = [*base_parts, node.module]
    return ".".join(base_parts)


def test_only_app_and_main_import_config():
    """Enforced properly by import-linter too (contract 3); asserted here as an
    AST-level check so the rule also has a home in the suite, with no allowlist."""
    offenders = []
    for p in (ROOT / "nora").rglob("*.py"):
        rel = p.relative_to(ROOT / "nora")
        # `app/`, `presence/` and `analytics/` are all composition roots — the
        # three packages allowed to read Config (import-linter contract 3
        # lists none as forbidden), same standing as `__main__.py`/`config.py`
        # themselves.
        #
        # `subject/` is the FOURTH, and it needs an argument rather than a precedent. It
        # is a composition root by the same definition: `obtain()` calls
        # `build_dependencies(cfg)`, so it must build a `Config` to call it with.
        # Composing the real graph means reading the real config, and a subject that read
        # something else would not be Nora, which is the entire property it exists
        # to hold.
        #
        # The exemption is narrow: it admits ONE caller of `build_dependencies`
        # outside the application, and `tests/architecture/
        # test_the_subject_is_obtained_not_assembled.py` holds that there is
        # exactly one. Without that pin this line would be the door the eighth
        # assembly walks through.
        if rel.parts[0] in ("app", "presence", "analytics", "subject") or str(rel) in (
            "__main__.py", "config.py",
        ):
            continue
        module_name = _resolved_module_name(rel)
        tree = ast.parse(p.read_text())
        for n in ast.walk(tree):
            if not isinstance(n, ast.ImportFrom):
                continue
            resolved = _resolve_import_from(module_name, n)
            if resolved == "nora.config" or resolved.startswith("nora.config."):
                offenders.append(str(rel))
    assert not offenders, f"config imported outside app/ and __main__: {offenders}"
