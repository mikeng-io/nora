"""Native Compose consumes scoped synthetic credential delivery."""

import json
from pathlib import Path

import pytest

from scripts.secret_delivery import prepare


@pytest.mark.parametrize("enabled", [None, False])
def test_disabled_scoped_mode_does_not_admit_an_implicit_overlay(tmp_path, enabled):
    config = "" if enabled is None else "[computer.scoped]\nenabled=false\n"
    (tmp_path / "config.toml").write_text(config)
    assert prepare(tmp_path, {"NORA_COMPUTER_REDIS_URL": "synthetic-unused"}) == []
    assert not (tmp_path / ".secret-delivery").exists()


@pytest.mark.parametrize("alias", [None, "NORA_COMPUTER_REDIS_URL", "CUSTOM_COMPUTER_REDIS"])
@pytest.mark.parametrize("credential_source", ["environment", "dotenv", "secret"])
def test_prepare_delivers_scoped_redis_reference(tmp_path, alias, credential_source):
    key = alias or "NORA_COMPUTER_REDIS_URL"
    config = "[computer.scoped]\nenabled=true\n"
    if alias is not None:
        config += f'redis_url_env="{alias}"\n'
    (tmp_path / "config.toml").write_text(config)
    value = "synthetic-redis-credential"
    environ = {"UNRELATED_PRIVATE_KEY": "synthetic-unrelated"}
    if credential_source == "environment":
        environ[key] = value
    elif credential_source == "dotenv":
        (tmp_path / ".env").write_text(f"{key}={value}\n")
    else:
        (tmp_path / "secret.toml").write_text(f'[credentials]\n{key}="{value}"\n')
    arguments = prepare(tmp_path, environ)
    assert arguments
    overlay = json.loads(Path(arguments[-1]).read_text())
    assert overlay["services"]["nora"]["environment"] == {key: value}
    assert all(not service["environment"] for name, service in overlay["services"].items()
               if name != "nora")
    assert "UNRELATED_PRIVATE_KEY" not in Path(arguments[1]).read_text()


@pytest.mark.parametrize("managed", [False, True])
@pytest.mark.parametrize("external_output", [False, True])
@pytest.mark.parametrize("dropin", [False, True])
def test_native_compose_consumes_projection_without_shared_secret_mount(
    tmp_path, external_output, dropin, managed,
):
    import os
    import shutil
    import subprocess

    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI unavailable")
    root = Path(__file__).resolve().parents[2]
    (tmp_path / "config.toml").write_text(
        '[providers.primary]\napi_key_env="CUSTOM_ENDPOINT_KEY"\n'
        '[otp]\napi_token_env="CUSTOM_OTP"\n'
        '[platforms.discord]\ntoken_env="CUSTOM_DISCORD"\n'
        '[presence]\nclient_credential_env="CUSTOM_LIFE360"\n'
        'geocode_api_key_env="CUSTOM_MAPS"\n')
    if managed:
        with (tmp_path / "config.toml").open("a") as config:
            config.write('[identity]\nbackend="managed"\n'
                         '[identity.authentication.portal]\nkey_env="CUSTOM_PORTAL"\n')
    if dropin:
        # An unrelated operator overlay: Nora layers it on without knowing its purpose.
        path = tmp_path / "compose.d/logging.yaml"
        path.parent.mkdir()
        path.write_text(
            "services:\n"
            + "".join(f"  {name}:\n    networks: [extra]\n    logging:\n"
                      f"      driver: journald\n      options:\n        tag: {name}\n"
                      for name in ("nora", "presence", "analytics"))
            + "networks:\n  extra:\n    name: extra-net\n")
    synthetic = dict.fromkeys([
        "SIGNAL_ACCOUNT", "NORA_BRIDGE_TOKEN", "POSTGRES_PASSWORD", "DISCORD_CLIENT_ID",
        "DISCORD_CLIENT_SECRET", "RUSTFS_ROOT_USER", "RUSTFS_ROOT_PASSWORD",
        "CUSTOM_ENDPOINT_KEY", "CUSTOM_OTP", "CUSTOM_DISCORD", "CUSTOM_LIFE360", "CUSTOM_MAPS",
    ], "synthetic-canary")
    # Every name compose refuses to interpolate without must be DELIVERED —
    # reading the set off the file keeps the proof honest as services grow.
    import re

    required = re.findall(
        r"\$\{([A-Z][A-Z0-9_]*):\?",
        (root / "docker-compose.yml").read_text(encoding="utf-8"))
    for name in required:
        synthetic.setdefault(name, "synthetic-canary")
    synthetic["CUSTOM_PORTAL"] = "synthetic-portal-signing-key-32-bytes"
    synthetic["CUSTOM_ENDPOINT_KEY"] = "synthetic-dollar$literal"
    (tmp_path / "secret.toml").write_text(
        '[credentials]\n' + ''.join(f'{k}={json.dumps(v)}\n' for k, v in synthetic.items()))
    control = tmp_path / "control"
    control.mkdir()
    options = {"output_directory": control / ".secret-delivery"} if external_output else {}
    arguments = prepare(tmp_path, {}, **options)
    result = subprocess.run(  # noqa: S603 -- fixed synthetic local Compose validation
        ["docker", "compose", "-f", str(root / "docker-compose.yml"), *arguments,
         "config", "--format", "json"], capture_output=True, check=True,
        env={"PATH": os.environ["PATH"]})
    services = json.loads(result.stdout)["services"]
    for service in ("nora", "presence", "analytics"):
        if dropin:
            assert "extra" in services[service]["networks"]
            assert "nora" in services[service]["networks"]
            assert services[service]["logging"]["driver"] == "journald"
            assert services[service]["logging"]["options"] == {"tag": service}
        else:
            assert "extra" not in services[service]["networks"]
    delivered = services["nora"]["environment"]["CUSTOM_ENDPOINT_KEY"].replace("$$", "$")
    assert delivered == synthetic["CUSTOM_ENDPOINT_KEY"]
    # An overlay that names a service no release describes makes Compose refuse the whole of it.
    overlay = json.loads(Path(next(a for a in arguments if a.endswith("compose.json"))).read_text())
    assert "app" not in overlay["services"]
    # Retired sign-in settings still bring their keys: an earlier release needs them on a way back.
    assert services["nora"]["environment"]["CUSTOM_OTP"] == synthetic["CUSTOM_OTP"]
    if managed:
        assert services["nora"]["environment"]["CUSTOM_PORTAL"] == synthetic["CUSTOM_PORTAL"]
    assert (services["voice-sidecar"]["environment"]["DISCORD_BOT_TOKEN"]
            == synthetic["CUSTOM_DISCORD"])
    assert "alert-bridge" not in services
    assert "CUSTOM_LIFE360" not in services["nora"]["environment"]
    assert services["presence"]["environment"]["CUSTOM_LIFE360"] == synthetic["CUSTOM_LIFE360"]
    holders = {name for name, service in services.items()
               if any(key.startswith("LIFE360") for key in service.get("environment") or {})}
    assert holders == {"presence"}  # only the collector signs in to the position provider
    assert "CUSTOM_MAPS" not in services["presence"]["environment"]
    assert services["nora"]["environment"]["CUSTOM_MAPS"] == synthetic["CUSTOM_MAPS"]
    assert "CUSTOM_ENDPOINT_KEY" not in services["presence"]["environment"]
    assert services["db"]["environment"]["POSTGRES_PASSWORD"] == synthetic["POSTGRES_PASSWORD"]
    assert not any("secret.toml" in str(volume) for service in services.values()
                   for volume in service.get("volumes", []))


def test_a_host_that_kept_the_retired_sign_in_settings_deploys_without_the_key(tmp_path):
    (tmp_path / "config.toml").write_text(
        '[identity]\nbackend="managed"\n'
        '[identity.authentication.portal]\nkey_env="PORTAL_KEY"\n')
    assert prepare(tmp_path, {})
    assert (tmp_path / ".secret-delivery/compose.json").exists()


def test_only_files_in_compose_d_are_layered(tmp_path):
    (tmp_path / "compose.d/stray.yaml").mkdir(parents=True)
    assert prepare(tmp_path, {}) == []
    (tmp_path / "compose.d/real.yaml").write_text("services: {}\n")
    arguments = prepare(tmp_path, {})
    assert [Path(a).name for a in arguments if a.endswith(".yaml")] == ["real.yaml"]


def test_google_cloud_sa_key_file_and_multiline_json_round_trip(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from nora.infra.google.cloud_auth import CLOUD_PLATFORM_SCOPE, GoogleCloudCredentials

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    sa_dict = {
        "type": "service_account",
        "project_id": "example-proj",
        "client_email": "nora-cloud@example.org",
        "private_key": pem,
    }
    sa_file = tmp_path / "host-sa.json"
    sa_file.write_text(json.dumps(sa_dict, indent=2), encoding="utf-8")

    # 1) Host .json key file path is canonicalized inline for the container.
    rt_file = tmp_path / "rt-file"
    rt_file.mkdir()
    (rt_file / "config.toml").write_text('[image_gen]\nprovider = "vertex"\n')
    (rt_file / "secret.toml").write_text(
        f'[credentials]\nGOOGLE_CLOUD_SERVICE_ACCOUNT_JSON = {json.dumps(str(sa_file))}\n'
    )
    args = prepare(rt_file, {})
    projected = json.loads(Path(args[-1]).read_text())["services"]["nora"]["environment"]
    creds = GoogleCloudCredentials.from_env_value(projected["GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON"])
    assert creds.project_id == "example-proj"
    assert creds._sign_assertion(CLOUD_PLATFORM_SCOPE).count(".") == 2

    # 2) Multiline pretty-printed JSON in secret.toml is canonicalized into single-line JSON.
    rt_multi = tmp_path / "rt-multi"
    rt_multi.mkdir()
    (rt_multi / "config.toml").write_text('[google_cloud]\nproject_id = "example-proj"\n')
    pretty = json.dumps(sa_dict, indent=2)
    (rt_multi / "secret.toml").write_text(
        f'[credentials]\nGOOGLE_CLOUD_SERVICE_ACCOUNT_JSON = {json.dumps(pretty)}\n'
    )
    args_m = prepare(rt_multi, {})
    projected_m = json.loads(Path(args_m[-1]).read_text())["services"]["nora"]["environment"]
    creds_m = GoogleCloudCredentials.from_env_value(
        projected_m["GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON"],
    )
    assert creds_m._sign_assertion(CLOUD_PLATFORM_SCOPE).count(".") == 2

    # 3) Container-visible path absent on host passes through unchanged.
    rt_ctr = tmp_path / "rt-ctr"
    rt_ctr.mkdir()
    (rt_ctr / "config.toml").write_text('[google_cloud]\nproject_id = "example-proj"\n')
    (rt_ctr / "secret.toml").write_text(
        '[credentials]\nGOOGLE_CLOUD_SERVICE_ACCOUNT_JSON = "/app/state/service-account.json"\n'
    )
    args_c = prepare(rt_ctr, {})
    projected_c = json.loads(Path(args_c[-1]).read_text())["services"]["nora"]["environment"]
    assert projected_c["GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON"] == "/app/state/service-account.json"
