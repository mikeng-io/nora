"""Release-shape and transaction contracts for the optional Ory installation."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from pydantic import ValidationError

from nora.config_identity import IdentityBackendConfig
from scripts import komodo_deploy, release_bundle, secret_delivery

ROOT = Path(__file__).resolve().parents[2]
ORY_SECRETS = {
    "ORY_KRATOS_DB_PASSWORD": "generated-kratos-db",
    "ORY_KETO_DB_PASSWORD": "generated-keto-db",
    "ORY_KRATOS_SECRET_DEFAULT": "d" * 32,
    "ORY_KRATOS_SECRET_COOKIE": "c" * 32,
    "ORY_KRATOS_SECRET_PAGINATION": "p" * 32,
    "ORY_KRATOS_SECRET_CIPHER": "s" * 32,
}
ORY_SERVICES = {"ory-provision", "kratos-migrate", "keto-migrate", "kratos", "keto"}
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


@pytest.fixture
def release(tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    source = (ROOT / "docker-compose.yml").read_text()
    old_source = git("show", f"{base_sha()}:docker-compose.yml")
    path, manifest = rendered(tmp_path / "new", source, git("rev-parse", "HEAD"))
    return path, manifest, runtime, today_env(old_source, runtime)


@DOCKER_CLI
def test_rendered_ory_config_uses_the_committed_schema_and_opl(release, tmp_path, monkeypatch):
    path, _, _, variables = release
    prefix = compose(path, write_env(tmp_path / "compose.env", variables | ORY_SECRETS),
                     "ory-release-model")
    control = tmp_path / "control"
    control.mkdir()
    monkeypatch.setattr(komodo_deploy, "__file__", str(control / "komodo_deploy.py"))
    overlay = komodo_deploy.ory_overlay(prefix, control)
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
        assert set(service["networks"]) == {"ory"} | ({"keto-read"} if name == "keto" else set())

    assert model["networks"]["ory"]["internal"] is True
    # The publisher of the bridges' access list reads the grants: it meets Keto on a network where
    # only the read listener answers, and gets the one database role that can only look.
    assert model["networks"]["keto-read"]["internal"] is True
    assert {name for name, service in model["services"].items()
            if "keto-read" in service.get("networks", {})} == {"keto", "bridge-projection"}
    assert model["services"]["keto"]["networks"]["ory"]["aliases"] == ["keto-write"]
    keto = yaml.safe_load(model["configs"]["ory-keto"]["content"])["serve"]
    assert (keto["read"]["host"], keto["write"]["host"]) == ("0.0.0.0", "keto-write")
    publisher = model["services"]["bridge-projection"]["environment"]
    assert publisher["NORA_ACCESS_DATABASE_URL"].startswith(
        "postgresql+asyncpg://nora_access_reader:")
    assert not {"DATABASE_URL", "POSTGRES_PASSWORD"} & set(publisher)
    assert {name for name, service in model["services"].items()
            if "ory" in service.get("networks", {})} == ORY_MEMBERS
    assert "ory" not in model["services"]["app"]["networks"]
    for identifier, source in (
        ("ory-identity-schema", "kratos/identity.schema.json"),
        ("ory-namespaces", "keto/namespaces.ts"),
    ):
        # Compose's JSON output escapes dollar characters for another parse.
        content = model["configs"][identifier]["content"].replace("$$", "$").encode()
        assert hashlib.sha256(content).digest() == hashlib.sha256(
            (ROOT / "deploy/ory" / source).read_bytes()).digest()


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
            [*prefix, *komodo_deploy.ory_overlay(prefix, control), "config", "--format", "json"],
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
    new_model, new_services = resolve(path, manifest)
    # Nine changes independent of Ory are allowed only forward, from a base that predates them.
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
        # The local page scraper: its services, its networks and the gateway's leg into them.
        for section in ("services", "networks", "volumes"):
            for name in [n for n in new_model.get(section, {}) if n.startswith("firecrawl")]:
                new_model[section].pop(name)
        for service in new_model["services"].values():
            for name in [n for n in service.get("networks") or {} if n.startswith("firecrawl")]:
                service["networks"].pop(name)
        new_services = [name for name in new_services if not name.startswith("firecrawl")]
    if "face-recogniser" not in old_model["networks"]:
        new_model["networks"].pop("face-recogniser")
        new_nora["networks"].pop("face-recogniser")
    for name in ("NORA_SOCIAL_WRITE_TOKEN", "NORA_SOCIAL_ACTION_SECRET"):
        if name not in old_nora["environment"]:
            assert new_nora["environment"].pop(name) == ""
    if "NORA_PRESENCE_DIRECTORY_KEY" not in old_model["services"]["presence"]["environment"]:
        assert new_model["services"]["presence"]["environment"].pop(
            "NORA_PRESENCE_DIRECTORY_KEY") == ""
    old_db, new_db = old_model["services"]["db"], new_model["services"]["db"]
    if not old_db.get("command"):
        assert new_db.pop("shm_size")
        new_db["command"] = old_db.get("command")
    old_check, new_check = (model["services"]["bridge-projection"]["healthcheck"]
                            for model in (old_model, new_model))
    if "/ready" not in " ".join(old_check["test"]):
        new_check["test"] = [part.replace("/ready", "/live") for part in new_check["test"]]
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
    komodo_deploy.validate_ory_secrets(ORY_SECRETS | {"ORY_KRATOS_DSN": dsn})
    for bad in (dsn.replace("?sslmode=require", ""), dsn.replace("5432", "private"),
                dsn.replace("/kratos?", "/nora?"), dsn.replace("postgres://", "sqlite://")):
        with pytest.raises(ValueError, match=r"^malformed Ory DSN$"):
            komodo_deploy.validate_ory_secrets(ORY_SECRETS | {"ORY_KRATOS_DSN": bad})


@pytest.fixture
def transaction(release, tmp_path, monkeypatch):
    path, manifest, runtime, variables = release
    config = runtime / "config.toml"
    config.write_text("[identity.managed]\ndeploy_ory = false\n")
    write_env(runtime / ".env", variables | ORY_SECRETS)
    monkeypatch.setattr(komodo_deploy, "__file__", str(tmp_path / "komodo_deploy.py"))
    (tmp_path / "verify-deploy.py").write_text(
        "def containers_for_services(*args): return []\n"
        "def verify_services(*args, **kwargs): pass\n"
    )
    project = "ory-transaction"
    model = {
        "name": project,
        "services": {s: {"image": i} for s, i in manifest["services"].items()},
        "x-nora-ory": json.loads(path.read_text())["x-nora-ory"],
    }
    model["services"]["nora"]["volumes"] = [
        {"target": "/app/config.toml", "source": str(config)},
    ]
    model["services"]["stt"].update(mem_limit=8 * 1024**3, memswap_limit=8 * 1024**3)
    calls = []
    state = {"network": None, "containers": (), "attached": False}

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
        if stage == "ory-create":
            state["network"] = f"{project}_ory"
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

    monkeypatch.setattr(komodo_deploy, "run", run)
    prefix = compose(path, runtime / ".env", project)
    return prefix, manifest, runtime, calls, state


def test_key_off_reconciles_the_base_up_argv(transaction, tmp_path):
    prefix, manifest, runtime, calls, _ = transaction
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    assert [cmd for stage, cmd in calls if stage == "recreate"] == [
        [*prefix, "up", "-d", "--no-deps", "--no-build", "--pull", "never",
         *manifest["services"]]
    ]
    assert not list(tmp_path.glob("**/ory-*.json"))


def test_key_on_pulls_attaches_provisions_migrates_and_waits_before_nora(transaction):
    prefix, manifest, runtime, calls, _ = transaction
    (runtime / "config.toml").write_text("[identity.managed]\ndeploy_ory = true\n")
    komodo_deploy.apply_release(prefix, manifest, runtime, "ory-transaction")
    lifecycle = {"pull", "ory-db-attach", "ory-provision", "ory-kratos-migrate",
                 "ory-keto-migrate", "ory-ready", "recreate"}
    assert [stage for stage, _ in calls if stage in lifecycle] == [
        "pull", "ory-db-attach", "ory-provision", "ory-kratos-migrate",
        "ory-keto-migrate", "ory-ready", "recreate",
    ]
    assert set(next(cmd for stage, cmd in calls if stage == "pull")) >= ORY_SERVICES
    assert "--wait" in next(cmd for stage, cmd in calls if stage == "ory-ready")


@pytest.mark.parametrize("key,bad", [
    ("ORY_KRATOS_DB_PASSWORD", None),
    ("ORY_KETO_DB_PASSWORD", "generated-unsafe/"),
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
