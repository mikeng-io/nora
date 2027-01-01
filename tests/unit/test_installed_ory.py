"""Release-shape and transaction contracts for the optional Ory installation."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from pydantic import ValidationError

from nora.config.identity import IdentityBackendConfig
from scripts import komodo_deploy, release_bundle, secret_delivery
from scripts.instance.postgres import _READABLE
from tests.unit.earlier_release import KETO_SECRETS, give_keto

ROOT = Path(__file__).resolve().parents[2]
ORY_SECRETS = {
    "ORY_KRATOS_DB_PASSWORD": "generated-kratos-db",
    "ORY_KRATOS_SECRET_DEFAULT": "d" * 32,
    "ORY_KRATOS_SECRET_COOKIE": "c" * 32,
    "ORY_KRATOS_SECRET_PAGINATION": "p" * 32,
    "ORY_KRATOS_SECRET_CIPHER": "s" * 32,
}
ISSUER_SECRETS = {
    "ORY_HYDRA_DB_PASSWORD": "generated-hydra-db",
    "ORY_HYDRA_SECRET_SYSTEM": "h" * 32,
    "ORY_HYDRA_SECRET_COOKIE": "k" * 32,
    "ORY_HYDRA_PAIRWISE_SALT": "g" * 32,
}
ISSUER = "https://nora.example"
WITH_ISSUER = (f'[identity.managed]\ndeploy_ory = true\nhydra_admin_url = "http://hydra:4445"\n'
               f'[api.public]\nurl = "{ISSUER}"\n')
ORY_SERVICES = {"ory-provision", "kratos-migrate", "kratos"}
ORY_MEMBERS = ORY_SERVICES | {"db", "nora", "presence", "analytics"}
DOCKER_CLI = pytest.mark.skipif(shutil.which("docker") is None, reason="Docker CLI is required")


def git(*args: str) -> str:
    return subprocess.check_output(  # noqa: S603 -- fixture-owned Git commands
        ["git", *args], cwd=ROOT, text=True).strip()


def base_sha() -> str:
    return git("merge-base", "HEAD", "origin/master")


def rendered(directory: Path, source: str, revision: str,
             bundler: ModuleType = release_bundle) -> tuple[Path, dict]:
    images = {name: f"{bundler.REGISTRY}{name}@sha256:" + "a" * 64
              for name in bundler.BUILDS}
    tree, manifest = bundler.render(yaml.safe_load(source), images, "v7.0.0", revision)
    directory.mkdir()
    path = directory / "compose.json"
    path.write_text(json.dumps(tree))
    return path, manifest


def today_env(source: str, runtime: Path) -> dict[str, str]:
    values = dict.fromkeys(re.findall(r"\$\{([A-Z_]+):\?", source), "generated")
    return {**values, "NORA_RUNTIME_ROOT": str(runtime)}


def write_env(path: Path, values: dict[str, str]) -> Path:
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    return path


def compose(path: Path, env: Path, project: str) -> list[str]:
    return ["docker", "compose", "-p", project, "--env-file", str(env), "-f", str(path)]


def test_the_bridges_list_of_an_added_agent_may_read_what_the_release_gives_the_first():
    source = (ROOT / "docker-compose.yml").read_text()
    listed = re.search(r"unnest\(ARRAY\[(.*?)\]\) AS readable", source, re.DOTALL)
    assert listed is not None
    given = set(re.findall(r"'(\w+)'", listed.group(1)))
    # The view is not among them: nobody new is let in at an added agent's bridges yet.
    assert given - set(_READABLE) == {"first_account_door"}
    assert set(_READABLE) - given == {"managed_authority_block"}  # an earlier release's


@pytest.fixture
def release(tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    source = (ROOT / "docker-compose.yml").read_text()
    old_source = git("show", f"{base_sha()}:docker-compose.yml")
    path, manifest = rendered(tmp_path / "new", source, git("rev-parse", "HEAD"))
    return path, manifest, runtime, today_env(old_source, runtime)


@DOCKER_CLI
def test_rendered_ory_config_uses_the_committed_schema(release, tmp_path, monkeypatch):
    path, _, _, variables = release
    prefix = compose(path, write_env(tmp_path / "compose.env", variables | ORY_SECRETS),
                     "ory-release-model")
    control = tmp_path / "control"
    control.mkdir()
    monkeypatch.setattr(komodo_deploy, "__file__", str(control / "komodo_deploy.py"))
    carried, overlay = komodo_deploy.ory_overlay(prefix, control)
    assert set(carried) == ORY_SERVICES
    assert Path(overlay[1]).stat().st_mode & 0o777 == 0o600
    model = json.loads(komodo_deploy.run([*prefix, *overlay, "config", "--format", "json"],
                                        stage="render-installed-ory", output=True))
    development = yaml.safe_load((ROOT / "deploy/ory/compose.yaml").read_text())["services"]
    for name in ORY_SERVICES - {"ory-provision"}:
        service = model["services"][name]
        assert service["image"] == development[name]["image"].removeprefix(
            "${NORA_CI_IMAGE_PREFIX:-}"
        )
        argv = [*(service.get("command") or []), *(service.get("entrypoint") or [])]
        assert all("--dev" not in token for token in argv)
        assert service["environment"]["DSN"].startswith(f"postgres://{name.split('-')[0]}:")
        assert "@db:5432/" in service["environment"]["DSN"]
        assert "?sslmode=disable" in service["environment"]["DSN"]
    for name in ORY_SERVICES:
        service = model["services"][name]
        assert "ports" not in service and "volumes" not in service
        assert set(service["networks"]) == {"ory"}

    assert model["networks"]["ory"]["internal"] is True
    # The publisher of the bridges' access list gets the one database role that can only look.
    publisher = model["services"]["bridge-projection"]["environment"]
    assert publisher["NORA_ACCESS_DATABASE_URL"].startswith(
        "postgresql+asyncpg://nora_access_reader:")
    assert not {"DATABASE_URL", "POSTGRES_PASSWORD"} & set(publisher)
    assert {name for name, service in model["services"].items()
            if "ory" in service.get("networks", {})} == ORY_MEMBERS
    # Compose's JSON output escapes dollar characters for another parse.
    schema = model["configs"]["ory-identity-schema"]["content"].replace("$$", "$").encode()
    assert schema == (ROOT / "deploy/ory/kratos/identity.schema.json").read_bytes()


@DOCKER_CLI
def test_the_issuer_shares_a_network_with_nora_and_the_database_alone(release, tmp_path):
    path, _, _, variables = release
    env = write_env(tmp_path / "compose.env", variables | ORY_SECRETS | ISSUER_SECRETS)
    prefix = compose(path, env, "ory-issuer-model")
    control = tmp_path / "control"
    control.mkdir()

    def model(issuer: komodo_deploy.Issuer | None) -> dict:
        _, overlay = komodo_deploy.ory_overlay(prefix, control, issuer)
        assert all(Path(file).stat().st_mode & 0o777 == 0o600 for file in overlay[1::2])
        return json.loads(komodo_deploy.run([*prefix, *overlay, "config", "--format", "json"],
                                            stage="render-installed-issuer", output=True))

    apart = tomllib.loads(WITH_ISSUER + 'issuer_url = "https://auth.example"\n'
                          'portal_origin = "https://nora.example"\n')
    without, installed = model(None), model(
        komodo_deploy.installed_issuer(tomllib.loads(WITH_ISSUER)))
    pages = {"LOGIN": "login", "CONSENT": "consent", "ERROR": "error",
             "DEVICE_VERIFICATION": "code", "DEVICE_SUCCESS": "approved"}
    for told, issuer in ((installed, ISSUER), (
            model(komodo_deploy.installed_issuer(apart)), "https://auth.example")):
        said = told["services"]["hydra"]["environment"]
        assert {name: said[name] for name in said if "URL" in name} == {
            "URLS_SELF_ISSUER": issuer,
            "WEBFINGER_OIDC_DISCOVERY_CLIENT_REGISTRATION_URL": f"{issuer}/oauth2/register",
            **{f"URLS_{name}": f"{ISSUER}/sign-in/issuer/{at}" for name, at in pages.items()}}
    hydra = installed["services"]["hydra"]
    assert hydra["environment"]["DSN"].startswith("postgres://hydra:generated-hydra-db@db:5432/")
    development = yaml.safe_load((ROOT / "deploy/ory/compose.yaml").read_text())["services"]
    assert hydra["image"] == development["hydra"]["image"].removeprefix(
        "${NORA_CI_IMAGE_PREFIX:-}") == installed["services"]["hydra-migrate"]["image"]
    assert "--dev" not in hydra["command"]
    # Whoever reaches its admin port can answer the issuer for anybody.
    assert installed["networks"]["ory-issuer"]["internal"] is True
    assert {name for name, service in installed["services"].items()
            if "ory-issuer" in (service.get("networks") or {})} == {
                *komodo_deploy.ISSUER_SERVICES, "db", "nora"}
    for name in komodo_deploy.ISSUER_SERVICES:
        service = installed["services"].pop(name)
        assert set(service["networks"]) == {"ory-issuer"}
        assert "ports" not in service and "volumes" not in service
    # Beside its own services, network and files nothing of the installation has moved.
    del installed["networks"]["ory-issuer"]
    for name in ("db", "nora"):
        del installed["services"][name]["networks"]["ory-issuer"]
    for name in ("hydra-provision", "ory-hydra"):
        del installed["configs"][name]
    assert installed == without


@DOCKER_CLI
def test_the_discord_file_changes_only_what_the_installed_kratos_needs(
    release, tmp_path, monkeypatch,
):
    path, _, runtime, variables = release
    control = tmp_path / "control"
    control.mkdir()
    monkeypatch.setattr(komodo_deploy, "__file__", str(control / "komodo_deploy.py"))
    client = {"DISCORD_CLIENT_ID": "generated-id", "DISCORD_CLIENT_SECRET": "generated-secret"}
    (runtime / "secret.toml").write_text("[credentials]\n" + "".join(
        f'{name} = "{value}"\n' for name, value in (variables | ORY_SECRETS | client).items()))

    def installed() -> dict:
        prefix = ["docker", "compose", "-p", "ory-discord-model", "-f", str(path),
                  *secret_delivery.prepare(runtime, {}, output_directory=control)]
        return json.loads(komodo_deploy.run(
            [*prefix, *komodo_deploy.ory_overlay(prefix, control)[1], "config", "--format", "json"],
            stage="render-discord", output=True))

    without = installed()
    (runtime / "compose.d").mkdir()
    shutil.copy(ROOT / "deploy/ory/sign-in-discord.compose.yaml", runtime / "compose.d")
    model = installed()

    kratos = model["services"]["kratos"]
    assert set(kratos["networks"]) == {"ory", "kratos-out"}
    assert not model["networks"].pop("kratos-out").get("internal", False)
    del kratos["networks"]["kratos-out"]
    settings = {name: kratos["environment"].pop(name)
                for name in set(kratos["environment"]) - set(
                    without["services"]["kratos"]["environment"])}
    # The way out is Kratos's alone, and nothing else of the installation moved.
    assert model == without
    [provider] = json.loads(settings["SELFSERVICE_METHODS_OIDC_CONFIG_PROVIDERS"])
    assert (provider["client_id"], provider["client_secret"]) == tuple(client.values())
    assert provider["pkce"] == "force"
    assert settings["SELFSERVICE_FLOWS_REGISTRATION_ENABLED"] == "false"
    assert settings["SQA_OPT_OUT"] == "true"


def _policy_mounts(model: dict) -> list[dict]:
    return [mount for mount in model["services"]["presence"]["volumes"]
            if mount.get("target") == "/app/policy.toml"]

@DOCKER_CLI
def base_script(name: str, revision: str, directory: Path) -> ModuleType:
    path = directory / f"{name}.py"
    path.write_text(git("show", f"{revision}:scripts/{name}.py"))
    spec = importlib.util.spec_from_file_location(f"base_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SOCIAL_BRIDGE = "SOCIAL_BRIDGE_CREDENTIAL"
_GONE_ENV = ("KIMI_CODE_API_KEY", "OPENCODE_GO_API_KEY", "NORA_OTP_API_TOKEN")


def _allow_servers_settings(old: dict, new: dict) -> None:
    _allow_database_settings(old["db"], new["db"])
    if "redis" in old and "redis" in new:
        asks = "+script|load +xgroup|create "
        old["redis"]["entrypoint"] = [
            re.sub(r'case "[^"$]+" in(?= \*\S+ echo \'nora-redis: (\w+) )', r'case "$$\1" in', part)
            .replace("'user default off'", "'user default off resetpass ~* &* +@all'")
            .replace(f"{asks}+ping", f"{asks}+xinfo|groups +xpending +ping")
            for part in old["redis"]["entrypoint"]]


def _allow_redis_removal(old_model: dict, new_model: dict, old_services: list[str]) -> None:
    """Nora's queue moved from Redis to Postgres and `intake`."""
    if "redis" not in old_model["services"] or "redis" in new_model["services"]:
        return
    old_model["services"].pop("redis")
    old_model.get("volumes", {}).pop("redis-data", None)
    if "redis" in old_services:
        old_services.remove("redis")
    bridges = ("signal-bridge", "discord-bridge", "whatsapp-bridge", "instagram-bridge")
    for name in ("nora", *bridges):
        old_svc = old_model["services"][name]
        new_svc = new_model["services"][name]
        old_svc.get("depends_on", {}).pop("redis", None)
        if old_svc.get("depends_on") == {}:
            old_svc.pop("depends_on")
        old_svc.get("environment", {}).pop("NORA_REDIS_URL", None)
        if name == "nora":
            for platform in ("SIGNAL", "DISCORD", "WHATSAPP", "INSTAGRAM"):
                assert new_svc["environment"].pop(f"{platform}_BRIDGE_INTAKE_RECOGNISER") == ""
        else:
            assert new_svc["environment"].pop("NORA_BRIDGE_INTAKE_URL") == "http://nora:9110"
            assert new_svc["environment"].pop("NORA_BRIDGE_INTAKE_CREDENTIAL") == ""


def _allow_database_settings(old_db, new_db):
    if not old_db.get("command"):
        assert new_db.pop("shm_size")
        new_db["command"] = old_db.get("command")
    for db in (old_db, new_db):  # a larger cache of its own
        db["command"] = [arg for arg in db["command"] or () if "shared_buffers" not in arg]


def _allow_the_old_web_app_to_leave(old_model, old_services):
    if "app" in old_model["services"]:
        old_model["services"].pop("app")
        old_model["volumes"].pop("app-downloads")
        old_services.remove("app")


def _allow_no_bridge_to_hold_nora_back(before, after):
    """She starts after the bridges replaced with her; one that stays ill never holds her."""
    well = {"condition": "service_healthy", "required": False}
    for name in ("discord-bridge", "whatsapp-bridge", "instagram-bridge"):
        if name not in before:
            assert after.pop(name) == well
    if before["signal-bridge"]["required"]:
        assert after["signal-bridge"] == well
        before["signal-bridge"]["required"] = False


def _allow_the_page_scraper(new_model):
    """Its services, its networks and the gateway's leg into them."""
    for section in ("services", "networks", "volumes"):
        for name in [n for n in new_model.get(section, {}) if n.startswith("firecrawl")]:
            new_model[section].pop(name)
    for service in new_model["services"].values():
        for name in [n for n in service.get("networks") or {} if n.startswith("firecrawl")]:
            service["networks"].pop(name)


def test_base_wrapper_accepts_the_key_off_release(release, tmp_path, record_property):
    path, manifest, runtime, variables = release
    revision = base_sha()
    old_path, old_manifest = rendered(
        tmp_path / "old", git("show", f"{revision}:docker-compose.yml"), revision,
        base_script("release_bundle", revision, tmp_path))
    old_wrapper = base_script("komodo_deploy", revision, tmp_path)
    env = write_env(tmp_path / "base-only.env", variables)
    project = "ory-key-off"

    def resolve(file, release_manifest):
        prefix = compose(file, env, project)
        model = json.loads(old_wrapper.run([*prefix, "config", "--format", "json"],
                                          stage="compose-config", output=True))
        owned = old_wrapper.expected_images(release_manifest)
        old_wrapper.validate_final_compose(model, owned, runtime, project)
        services = old_wrapper.run([*prefix, "config", "--services"], stage="compose-services",
                                   output=True).splitlines()
        # Extensions are emitted by Compose but never become part of the project model.
        effective = {key: value for key, value in model.items() if not key.startswith("x-")}
        return effective, sorted(services)

    old_model, old_services = resolve(old_path, old_manifest)
    if "app" in old_wrapper.COHORT:
        # A wrapper that still owns the old web app refuses a release without it, before any change.
        with pytest.raises(ValueError, match=r"^release service set differs from installed"):
            resolve(path, manifest)
        return
    new_model, new_services = resolve(path, manifest)
    _allow_the_old_web_app_to_leave(old_model, old_services)
    # Sixteen changes independent of Ory are allowed only forward, from a base that predates them.
    if "honcho" in old_model["networks"] and "honcho" not in new_model["networks"]:
        old_model["networks"].pop("honcho")
        old_model["services"]["nora"]["networks"].pop("honcho", None)
    if not _policy_mounts(old_model) and _policy_mounts(new_model):
        presence = new_model["services"]["presence"]
        presence["volumes"] = [m for m in presence["volumes"] if m not in _policy_mounts(new_model)]
    old_nora, new_nora = old_model["services"]["nora"], new_model["services"]["nora"]
    if any(m.get("target") == "/app/nora/dreamer" for m in old_nora["volumes"]):
        old_nora["volumes"] = [m for m in old_nora["volumes"]
                               if m.get("target") != "/app/nora/dreamer"]
        new_nora["volumes"] = [m for m in new_nora["volumes"]
                               if m.get("target") != "/app/nora/prompts/reflection"]
    if not any(name.startswith("firecrawl") for name in old_model["networks"]):
        _allow_the_page_scraper(new_model)
        new_services = [name for name in new_services if not name.startswith("firecrawl")]
    if "face-recogniser" not in old_model["networks"]:
        new_model["networks"].pop("face-recogniser")
        new_nora["networks"].pop("face-recogniser")
    for name in ("NORA_SOCIAL_WRITE_TOKEN", "NORA_SOCIAL_ACTION_SECRET", SOCIAL_BRIDGE):
        if name not in old_nora["environment"]:
            assert new_nora["environment"].pop(name) == ""
    # Provider logins, old media-lane keys and the old web app's bearer left Nora's compose env.
    for name in [n for n in old_nora["environment"] if n.startswith("LIFE360_") or n in _GONE_ENV]:
        if name not in new_nora["environment"]:
            assert old_nora["environment"].pop(name) == ""
    if "NORA_PRESENCE_DIRECTORY_KEY" not in old_model["services"]["presence"]["environment"]:
        assert new_model["services"]["presence"]["environment"].pop(
            "NORA_PRESENCE_DIRECTORY_KEY") == ""
    old_bridge, new_bridge = (model["services"]["instagram-bridge"]["environment"]
                              for model in (old_model, new_model))
    for name in ("INSTAGRAM_LIKE_DOC_ID", "INSTAGRAM_UNLIKE_DOC_ID"):
        if name not in old_bridge:
            assert new_bridge.pop(name) == ""
    _allow_servers_settings(old_model["services"], new_model["services"])
    _allow_redis_removal(old_model, new_model, old_services)
    for name in ("nora", "db", "presence", "embedder", "face-recogniser", "voice-wake"):
        before, after = old_model["services"].get(name, {}), new_model["services"].get(name, {})
        for limit in ("mem_limit", "memswap_limit", "mem_reservation"):
            if after.pop(limit, None) is not None:
                before.pop(limit, None)
    old_check, new_check = (model["services"]["bridge-projection"]["healthcheck"]
                            for model in (old_model, new_model))
    if "/ready" not in " ".join(old_check["test"]):
        new_check["test"] = [part.replace("/ready", "/live") for part in new_check["test"]]
    if "SIGNAL_BRIDGE_CREDENTIAL" not in old_nora["environment"]:
        # Each bridge's own credentials, empty until they are set, in place of the shared bearer.
        for name in ("nora", "signal-bridge", "discord-bridge", "bridge-projection"):
            before, after = old_model["services"][name], new_model["services"][name]
            for setting in [n for n in after["environment"] if n.endswith(
                    ("_RECOGNISER", "_BRIDGE_CREDENTIAL", "_PROJECTION_CREDENTIAL"))]:
                assert after["environment"].pop(setting) == ""
            if name in ("signal-bridge", "bridge-projection"):
                before["environment"].pop("NORA_BRIDGE_API_TOKEN")
            if name in ("signal-bridge", "discord-bridge"):
                assert after["healthcheck"]["test"][-1].endswith("/ready")
                before["healthcheck"]["test"] = after["healthcheck"]["test"]
    before, after = (model["services"]["whatsapp-bridge"] for model in (old_model, new_model))
    if "NORA_BRIDGE_RECOGNISER" not in before["environment"]:
        # The same for WhatsApp's, whose own addresses took the shared bearer until then.
        for caller in ("", "PROJECTION_", "OPERATOR_"):
            assert after["environment"].pop(f"NORA_BRIDGE_{caller}RECOGNISER") == ""
        for setting in ("NORA_BRIDGE_TOKEN", "NORA_BRIDGE_API_TOKEN"):
            before["environment"].pop(setting)
        assert after["healthcheck"]["test"] == [
            "CMD", "curl", "-fsS", "-m", "5", "http://127.0.0.1:18081/ready"]
        before["healthcheck"]["test"] = after["healthcheck"]["test"]
    _allow_no_bridge_to_hold_nora_back(old_nora["depends_on"], new_nora["depends_on"])
    if "VOICE_WAKE_CREDENTIAL" not in old_model["services"]["voice-wake"]["environment"]:
        # The voice contract: a credential for each caller, empty until set, and new addresses.
        for name, gone, come in (
            ("discord-bridge", ["NORA_BRIDGE_API_TOKEN"], {"VOICE_CONTROLLER_CREDENTIAL": ""}),
            ("voice-sidecar", ["NORA_EVENT_URL"], {
                "VOICE_CONTROLLER_RECOGNISER": "", "VOICE_CONTROLLER_OPERATOR_RECOGNISER": "",
                "VOICE_OWNER_CREDENTIAL": "", "VOICE_OWNER_URL": "http://discord-bridge:18093"}),
            ("voice-wake", ["NORA_INGEST_URL"], {
                "VOICE_WAKE_CREDENTIAL": "", "NORA_INTAKE_URL": "http://nora:9110"})):
            before, after = old_model["services"][name], new_model["services"][name]
            for setting in gone:
                before["environment"].pop(setting)
            assert {setting: after["environment"].pop(setting, None) for setting in come} == come
            if name != "discord-bridge":
                assert "/ready" in after["healthcheck"]["test"][-1]
                before["healthcheck"]["test"] = after["healthcheck"]["test"]
    before, after = (model["services"]["instagram-bridge"] for model in (old_model, new_model))
    if "NORA_BRIDGE_RECOGNISER" not in before["environment"]:
        # Instagram's own credentials too; the shared bearer stays, for its social addresses.
        for caller in ("", "PROJECTION_", "OPERATOR_"):
            assert after["environment"].pop(f"NORA_BRIDGE_{caller}RECOGNISER") == ""
        assert after["healthcheck"]["test"] == [
            "CMD", "curl", "-fsS", "-m", "5", "http://127.0.0.1:18082/ready"]
        before["healthcheck"]["test"] = after["healthcheck"]["test"]
    assert (new_model, new_services) == (old_model, old_services)
    record_property("base_wrapper_sha", revision)
    print(f"Base wrapper {revision}: "
          "expected_images, validate_final_compose and service list match")


def test_deploy_ory_is_a_strict_boolean_independent_of_backend():
    assert IdentityBackendConfig().managed.deploy_ory is False
    config = IdentityBackendConfig.model_validate({"managed": {"deploy_ory": True}})
    assert config.backend == "file" and config.managed.deploy_ory is True
    for bad in ("true", "false", 0, None):
        with pytest.raises(ValidationError, match="deploy_ory"):
            IdentityBackendConfig.model_validate({"managed": {"deploy_ory": bad}})


def test_ory_dsn_override_requires_a_postgres_role_database_and_sslmode():
    dsn = "postgres://kratos:generated@restore-db:5432/kratos?sslmode=require"
    secret_delivery.validate_ory_credentials(
        ORY_SECRETS | {"ORY_KRATOS_DSN": dsn}, {}, issuer=False)
    for bad in (dsn.replace("?sslmode=require", ""), dsn.replace("5432", "private"),
                dsn.replace("/kratos?", "/nora?"), dsn.replace("postgres://", "sqlite://")):
        with pytest.raises(ValueError, match=r"^malformed Ory DSN$"):
            secret_delivery.validate_ory_credentials(
                ORY_SECRETS | {"ORY_KRATOS_DSN": bad}, {}, issuer=False)


@pytest.fixture
def transaction(release, tmp_path, monkeypatch):
    path, manifest, runtime, variables = release
    config = runtime / "config.toml"
    config.write_text("[identity.managed]\ndeploy_ory = false\n")
    write_env(runtime / ".env", variables | ORY_SECRETS | ISSUER_SECRETS)
    monkeypatch.setattr(komodo_deploy, "__file__", str(tmp_path / "komodo_deploy.py"))
    (tmp_path / "verify-deploy.py").write_text(
        "def clear_unstarted(*args): pass\ndef containers_for_services(*args): return []\n"
        "def verify_services(*args, **kwargs): pass\n"
    )
    project = "ory-transaction"
    model = {
        "name": project,
        "services": {s: {"image": i} for s, i in manifest["services"].items()},
        **{key: value for key, value in json.loads(path.read_text()).items()
           if key.startswith("x-nora-")},
    }
    model["services"]["nora"]["volumes"] = [
        {"target": "/app/config.toml", "source": str(config)},
    ]
    model["services"]["stt"].update(mem_limit=8 * 1024**3, memswap_limit=8 * 1024**3)
    calls = []
    issuer = {"network": None, "containers": (), "attached": False}
    state = {"network": None, "containers": (), "attached": False, "issuer": issuer,
             "model": model, "keto": {}}

    def run(command, *, stage, output=False):
        calls.append((stage, command))
        marker = tmp_path / "release-attempt.json"
        if stage == "pull":
            assert not marker.exists()
        if stage == "recreate":
            assert marker.exists()
        if stage in ("compose-config", "final-compose-config", "ory-release-config"):
            return json.dumps(model)
        if stage == "stamp-readback":
            return json.dumps(manifest)
        return parts(command, stage)

    def parts(command, stage):
        if stage.startswith("keto-"):
            if isinstance(answer := whole["keto"].get(stage, ""), Exception):
                raise answer
            return answer
        state = whole["issuer"] if stage.startswith("issuer-") else whole
        stage = stage.replace("issuer-", "ory-", 1)
        if stage == "ory-create":
            state["network"] = f"{project}_ory" + ("-issuer" if state is not whole else "")
        if stage == "ory-network":
            return state["network"] or ""
        if stage == "ory-find-db":
            return "generated-db"
        if stage == "ory-db-endpoint":
            return json.dumps({state["network"]: {"Aliases": ["db"]}} if state["attached"] else {})
        if stage == "ory-db-attach":
            assert command[3:5] == ["--alias", "db"]
            state["attached"] = True
        if stage == "ory-find-containers":
            return "\n".join(state["containers"])
        if (stage == "ory-find-endpoint" and state["attached"]
                and "label=com.docker.compose.service=db" in command):
            return "generated-db"
        if stage == "ory-detach":
            state["attached"] = False
        if stage == "ory-remove-network":
            assert not state["attached"]
        return ""

    whole = state
    monkeypatch.setattr(komodo_deploy, "run", run)
    prefix = compose(path, runtime / ".env", project)
    return prefix, manifest, runtime, calls, state


def test_key_off_reconciles_the_base_up_argv(transaction, tmp_path):
    prefix, manifest, runtime, calls, _ = transaction
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    assert [cmd for stage, cmd in calls if stage == "recreate"] == [
        [*prefix, "-f", str(tmp_path / "stt.json"), "up", "-d", "--no-deps", "--no-build",
         "--pull", "never", *komodo_deploy.expected_images(manifest)]
    ]
    assert not list(tmp_path.glob("**/ory-*.json"))


def test_key_on_pulls_attaches_provisions_migrates_and_waits_before_nora(transaction):
    prefix, manifest, runtime, calls, _ = transaction
    (runtime / "config.toml").write_text("[identity.managed]\ndeploy_ory = true\n")
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    lifecycle = {"pull", "ory-db-attach", "ory-provision", "ory-kratos-migrate", "ory-ready",
                 "recreate"}
    assert [stage for stage, _ in calls if stage in lifecycle] == [
        "pull", "ory-db-attach", "ory-provision", "ory-kratos-migrate", "ory-ready", "recreate"]
    assert set(next(cmd for stage, cmd in calls if stage == "pull")) >= ORY_SERVICES
    assert "--wait" in next(cmd for stage, cmd in calls if stage == "ory-ready")


@pytest.mark.parametrize("key,bad", [
    ("ORY_KRATOS_DB_PASSWORD", None),
    ("ORY_KRATOS_DB_PASSWORD", "generated-unsafe/"),
    ("ORY_KRATOS_SECRET_CIPHER", "generated-short"),
    ("ORY_KRATOS_SECRET_PAGINATION", None),
])
def test_key_on_refuses_missing_or_malformed_credentials_before_pull(
        transaction, tmp_path, monkeypatch, key, bad):
    prefix, manifest, runtime, calls, _ = transaction
    (runtime / "config.toml").write_text("[identity.managed]\ndeploy_ory = true\n")
    monkeypatch.delenv(key, raising=False)
    env_path = runtime / ".env"
    env = dict(line.split("=", 1) for line in env_path.read_text().splitlines())
    del env[key]
    if bad is not None:
        env[key] = bad
    write_env(env_path, env)
    with pytest.raises(ValueError, match="missing or malformed Ory credential") as error:
        komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    assert not calls and not (tmp_path / "release-attempt.json").exists()
    assert bad is None or bad not in str(error.value)


@pytest.mark.parametrize("backend,deploy,password,refused", [
    ("managed", "true", None, True),
    ("managed", "true", "generated@unsafe", True),
    ("file", "true", "generated@unsafe", True),  # its address would stop the publisher
    ("managed", "true", "generated-safe", False),
    ("file", "true", None, False),
    ("file", "false", None, False),
])
def test_the_bridges_reader_password_is_judged_before_anything_is_touched(
        transaction, tmp_path, monkeypatch, backend, deploy, password, refused):
    prefix, manifest, runtime, calls, _ = transaction
    monkeypatch.delenv("NORA_ACCESS_READER_DB_PASSWORD", raising=False)
    (runtime / "config.toml").write_text(
        f'[identity]\nbackend = "{backend}"\n[identity.managed]\ndeploy_ory = {deploy}\n')
    if password is not None:
        with (runtime / ".env").open("a") as env:
            env.write(f"\nNORA_ACCESS_READER_DB_PASSWORD={password}\n")
    if not refused:
        komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
        assert "recreate" in [stage for stage, _ in calls]
        return
    with pytest.raises(ValueError, match="NORA_ACCESS_READER_DB_PASSWORD") as error:
        komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    assert not calls and not (tmp_path / "release-attempt.json").exists()
    assert password is None or password not in str(error.value)


def test_the_issuer_follows_the_rest_of_ory_and_nora_starts_when_it_is_ready(transaction):
    prefix, manifest, runtime, calls, _ = transaction
    (runtime / "config.toml").write_text(WITH_ISSUER)
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    lifecycle = {"pull", "ory-ready", "issuer-db-attach", "issuer-hydra-provision",
                 "issuer-hydra-migrate", "issuer-ready", "recreate"}
    assert [stage for stage, _ in calls if stage in lifecycle] == [
        "pull", "ory-ready", "issuer-db-attach", "issuer-hydra-provision",
        "issuer-hydra-migrate", "issuer-ready", "recreate"]
    assert set(next(cmd for stage, cmd in calls if stage == "pull")) >= {
        *ORY_SERVICES, *komodo_deploy.ISSUER_SERVICES}


def test_an_installation_that_names_no_issuer_is_asked_for_nothing_new(transaction):
    prefix, manifest, runtime, calls, _ = transaction
    env = dict(line.split("=", 1) for line in (runtime / ".env").read_text().splitlines())
    write_env(runtime / ".env", {k: v for k, v in env.items() if k not in ISSUER_SECRETS})
    (runtime / "config.toml").write_text(
        '[identity.managed]\ndeploy_ory = true\nhydra_admin_url = "http://elsewhere:4445"\n')
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    assert not [cmd for _, cmd in calls if any("hydra" in token for token in cmd)]


@pytest.mark.parametrize("key,bad", [
    ("ORY_HYDRA_DB_PASSWORD", None),
    ("ORY_HYDRA_SECRET_SYSTEM", "generated-short"),
    ("ORY_HYDRA_SECRET_COOKIE", None),
    ("ORY_HYDRA_PAIRWISE_SALT", "generated-short"),
    ("ORY_HYDRA_DSN", "postgres://hydra:generated@db:5432/nora?sslmode=disable"),
])
def test_the_issuers_credentials_are_checked_before_pull(
        transaction, tmp_path, monkeypatch, key, bad):
    prefix, manifest, runtime, calls, _ = transaction
    (runtime / "config.toml").write_text(WITH_ISSUER)
    monkeypatch.delenv(key, raising=False)
    env = dict(line.split("=", 1) for line in (runtime / ".env").read_text().splitlines())
    env.pop(key, None)
    write_env(runtime / ".env", env if bad is None else env | {key: bad})
    with pytest.raises(ValueError, match="malformed Ory") as error:
        komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    assert not calls and (bad is None or bad not in str(error.value))


@pytest.mark.parametrize("public", ["", 'url = "http://nora.example"', 'url = "https://a/b"'])
def test_an_issuer_without_a_public_https_address_is_refused_before_pull(transaction, public):
    prefix, manifest, runtime, calls, _ = transaction
    (runtime / "config.toml").write_text(WITH_ISSUER.replace(f'url = "{ISSUER}"', public))
    with pytest.raises(ValueError, match="https origin"):
        komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    assert not calls


def test_an_issuer_named_no_more_is_removed_and_the_rest_of_ory_stays(transaction):
    prefix, manifest, runtime, calls, state = transaction
    (runtime / "config.toml").write_text("[identity.managed]\ndeploy_ory = true\n")
    state["issuer"].update(network="ory-transaction_ory-issuer", containers=["generated-hydra"],
                           attached=True)
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    stages = [stage for stage, _ in calls]
    assert [s for s in stages if s in {"issuer-remove-containers", "issuer-detach",
                                       "issuer-remove-network", "ory-ready"}] == [
        "issuer-remove-containers", "issuer-detach", "issuer-remove-network", "ory-ready"]
    assert "ory-remove-containers" not in stages
    assert "label=io.nora.release.issuer=true" in next(
        cmd for stage, cmd in calls if stage == "issuer-find-containers")


def test_key_off_removes_labelled_containers_detaches_db_and_reconciles(transaction):
    prefix, manifest, runtime, calls, state = transaction
    state.update(network="ory-transaction_ory", containers=["generated-kratos"], attached=True)
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    expected = ["ory-remove-containers", "ory-detach", "ory-remove-network", "recreate"]
    assert [stage for stage, _ in calls if stage in expected] == expected
    assert "label=io.nora.release.ory=true" in next(
        cmd for stage, cmd in calls if stage == "ory-find-containers")


def test_every_service_that_asks_or_answers_who_shares_a_circle_has_the_key():
    base = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    asked = {**base["services"], **base["x-nora-portal"]["services"]}
    key = "NORA_PRESENCE_DIRECTORY_KEY"
    for name in ("nora", "presence", "public-door"):
        assert key in str(asked[name]["environment"]), name


# --- Keto left the release: the script takes one without it and, for the way back, one with it ---


def _with_ory(runtime, monkeypatch, **more):
    """`deploy_ory` on, and in `.env` what Keto needs only where `more` says so."""
    for name in ("ORY_KETO_DB_PASSWORD", "ORY_KETO_DSN"):
        monkeypatch.delenv(name, raising=False)
    (runtime / "config.toml").write_text("[identity.managed]\ndeploy_ory = true\n")
    with (runtime / ".env").open("a") as env:
        env.writelines(f"{name}={value}\n" for name, value in more.items())


def test_a_release_without_keto_takes_away_the_earlier_ones_once_the_new_nora_runs(
        transaction, monkeypatch, capsys):
    prefix, manifest, runtime, calls, state = transaction
    _with_ory(runtime, monkeypatch, **KETO_SECRETS)
    state["keto"] = {"keto-find-containers": "earlier-keto",
                     "keto-network": "ory-transaction_keto-read"}
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    stages = [stage for stage, _ in calls]
    # A Nora of that release still asks it until she is replaced.
    taken = ["keto-find-containers", "keto-remove-containers", "keto-network",
             "keto-remove-network"]
    assert stages[stages.index("stamp-readback") + 1:] == taken
    assert [stage for stage in stages if stage.startswith("keto-")] == taken
    told = dict(calls)
    assert told["keto-remove-containers"] == ["docker", "rm", "-f", "earlier-keto"]
    assert told["keto-find-containers"][3:] == [
        "--filter", "label=com.docker.compose.project=ory-transaction",
        "--filter", "label=io.nora.release.ory=true",
        "--filter", "label=com.docker.compose.service=keto"]
    assert told["keto-remove-network"] == [
        "docker", "network", "rm", "ory-transaction_keto-read"]
    assert told["ory-ready"][-1:] == ["kratos"]
    assert not {"keto", "keto-migrate"} & {*told["pull"], *told["ory-ready"]}
    [line] = [line for line in capsys.readouterr().out.splitlines() if "KETO" in line]
    assert line == "SECRETS: nothing reads ORY_KETO_DB_PASSWORD any more; ignored"


@pytest.mark.parametrize(("stage", "fault", "why"), [
    ("keto-remove-network", komodo_deploy.CommandError("this", 1, None), "this failed (exit 1)"),
    ("keto-network", ValueError("two networks"), "ValueError"),
    ("keto-remove-containers", OSError("no docker"), "OSError")])
def test_an_earlier_keto_that_cannot_be_taken_away_is_told_and_fails_no_release(
        transaction, tmp_path, capsys, stage, fault, why):
    prefix, manifest, runtime, _, state = transaction
    state["keto"] = {"keto-find-containers": "one", "keto-network": "its", stage: fault}
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    assert json.loads((tmp_path / "release-deploy.json").read_text()) == manifest
    assert not (tmp_path / "release-attempt.json").exists()
    left = capsys.readouterr().out.splitlines()[-2]
    assert left.startswith(f"LEFT OVER: keto of an earlier release is still there: {why}")


def test_an_installation_that_never_heard_of_keto_is_told_nothing_of_it(
        transaction, monkeypatch, capsys):
    prefix, manifest, runtime, calls, _ = transaction
    _with_ory(runtime, monkeypatch)
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    assert "recreate" in dict(calls)
    assert not {"keto-remove-containers", "keto-remove-network"} & set(dict(calls))
    assert "keto" not in capsys.readouterr().out.lower()


def test_going_back_to_a_release_with_keto_brings_it_back(transaction, monkeypatch, capsys):
    prefix, manifest, runtime, calls, state = transaction
    _with_ory(runtime, monkeypatch, **KETO_SECRETS)
    give_keto(state["model"])
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    stages = [stage for stage, _ in calls]
    lifecycle = ["pull", "ory-provision", "ory-kratos-migrate", "ory-keto-migrate", "ory-ready",
                 "recreate"]
    assert [stage for stage in stages if stage in lifecycle] == lifecycle
    told = dict(calls)
    assert {"keto", "keto-migrate"} <= set(told["pull"])
    assert told["ory-ready"][-2:] == ["kratos", "keto"]
    assert not [stage for stage in stages if stage.startswith("keto-")]
    assert "ignored" not in capsys.readouterr().out


@pytest.mark.parametrize("left", [
    {}, {"ORY_KETO_DB_PASSWORD": "generated-unsafe/"},
    {**KETO_SECRETS, "ORY_KETO_DSN": "postgres://keto:generated@db:5432/nora?sslmode=disable"}])
def test_a_release_with_keto_is_refused_without_its_password_before_anything_is_replaced(
        transaction, tmp_path, monkeypatch, left):
    prefix, manifest, runtime, calls, state = transaction
    _with_ory(runtime, monkeypatch, **left)
    give_keto(state["model"])
    with pytest.raises(ValueError, match="malformed Ory"):
        komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    assert [stage for stage, _ in calls] == ["ory-release-config"]
    assert not (tmp_path / "release-attempt.json").exists()


def test_where_ory_is_off_what_an_earlier_release_left_of_keto_goes_too(transaction):
    prefix, manifest, runtime, calls, state = transaction
    state["keto"] = {"keto-network": "ory-transaction_keto-read"}
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    assert dict(calls)["keto-remove-network"][-1] == "ory-transaction_keto-read"
