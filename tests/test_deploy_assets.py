import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"


def _unit() -> str:
    return (DEPLOY / "nora.service").read_text()


def test_the_unit_runs_as_the_nora_user():
    assert "User=nora" in _unit()


def test_the_unit_restarts_always():
    assert "Restart=always" in _unit()
    assert "RestartSec=10" in _unit()


def test_the_unit_hardens_the_filesystem():
    unit = _unit()
    assert "ProtectSystem=strict" in unit
    assert "ProtectHome=" in unit
    assert "ReadWritePaths=" in unit
    assert "NoNewPrivileges=true" in unit
    assert "PrivateTmp=true" in unit


def test_the_unit_loads_the_secret_from_an_environment_file():
    unit = _unit()
    assert "EnvironmentFile=" in unit
    assert "OMNIROUTE_API_KEY=" not in unit     # the value is never in the unit


def test_the_unit_restricts_egress_to_localhost():
    unit = _unit()
    assert "IPAddressDeny=any" in unit
    assert "IPAddressAllow=localhost" in unit


def test_the_install_script_creates_a_shell_less_system_user():
    text = (DEPLOY / "install.sh").read_text()
    assert "useradd" in text
    assert "--system" in text
    assert "/usr/sbin/nologin" in text or "/bin/false" in text


def test_the_deploy_readme_documents_the_rollback():
    text = (DEPLOY / "README.md").read_text()
    assert "rollback" in text.lower()
    assert "PostgreSQL" in text
    assert "compatible with both schema and config" in text


def test_migrations_are_declared_as_package_data():
    """A versions/ directory has no __init__.py, so packages.find will not
    install it. Without this declaration the image ships without its
    migrations and Nora cannot create her own database."""
    text = (ROOT / "pyproject.toml").read_text()
    assert "infra/sql/migrations/*" in text
    assert "infra/sql/migrations/versions/*" in text


def test_the_dreamer_instructions_are_declared_as_package_data():
    """`nora/prompts/reflection/` is data, not a package, so `packages.find` skips it:
    without this line a wheel ships without the objectives and every adaptor
    fails at startup."""
    text = (ROOT / "pyproject.toml").read_text()
    assert "prompts/reflection/**/*.md" in text


def test_the_dreamer_tree_is_bind_mounted_read_only():
    """The hot-reload half of the same fact: the package data covers a WHEEL,
    the bind mount covers the running container. Without the mount an operator
    edits an objective on the host, sees nothing change, and concludes the
    reload does not work — when what actually happened is that the container is
    reading the copy baked into the image."""
    text = (ROOT / "docker-compose.yml").read_text()
    assert "./nora/prompts/reflection:/app/nora/prompts/reflection:ro" in text


def test_the_dreamer_tree_is_data_and_never_a_package():
    """The read-only prompt mount must never replace importable Python code."""
    assert not list((ROOT / "nora" / "prompts" / "reflection").rglob("*.py"))
    assert not (ROOT / "nora" / "prompts" / "reflection" / "__init__.py").exists()


def test_the_baseline_revision_is_on_disk_where_alembic_looks():
    from nora.infra.sql.migrations_runner import head_revision

    versions = ROOT / "nora" / "infra" / "sql" / "migrations" / "versions"
    assert list(versions.glob("*.py")), "no revision files"
    # Assert the Postgres-native baseline is on disk and that a head resolves —
    # without pinning a name a future migration would have to come back and edit.
    assert (versions / "0163_managed_history.py").exists(), "pg baseline revision missing"
    assert (versions / "0163_managed_history.sql").exists(), "pg baseline schema missing"
    assert (versions / "0165_cognitive_graph_cutover.sql").is_file()
    assert head_revision(), "no alembic head resolves"


def test_the_dockerfile_copies_alembic_ini():
    assert "alembic.ini" in (ROOT / "Dockerfile").read_text()


def test_compose_passes_every_search_backend_key_into_the_container():
    """DEC-157 claims flipping `[search] provider` is a CONFIG change and not a
    compose change. That is only true if BOTH backends' keys are passed.

    Compose does not inherit host `.env` values into a service: with
    `EXA_API_KEY` present in `.env`, named correctly by
    `[search.exa] api_key_env`, but never passed through compose, the container
    sees nothing — Nora logs «search enabled on provider exa but EXA_API_KEY is
    unset» once at startup and then answers `unavailable` to every `web_search`
    and `web_fetch`, forever, with a green test suite and a healthy container.

    The failure is invisible in exactly the way R-27 exists to make impossible:
    honest at the tool boundary («I couldn't check»), and silent everywhere a
    human would look.
    """
    compose = (ROOT / "docker-compose.yml").read_text()
    nora_service = compose[compose.index("\n  nora:"):]
    from nora.config.search import ExaBackendConfig, TavilyBackendConfig

    for backend in (TavilyBackendConfig(), ExaBackendConfig()):
        var = backend.api_key_env
        assert f"- {var}=${{{var}:-}}" in nora_service, (
            f"{var} is named by a [search.*] api_key_env but is not passed into "
            f"the nora service in docker-compose.yml. The key being in .env is "
            f"not enough — compose does not inherit host .env into a service, so "
            f"selecting that backend would answer `unavailable` on every call."
        )


def test_the_subagent_doctrine_is_data_declared_as_package_data():
    """`nora/subagent/` has no `__init__.py` (data, not a package), so a wheel ships its
    doctrine only if pyproject declares it; the image gets it from `COPY nora/`."""
    assert "subagent/doctrine/*.md" in (ROOT / "pyproject.toml").read_text()
    assert (ROOT / "nora" / "subagent" / "doctrine" / "subagent.md").is_file()
    assert not list((ROOT / "nora" / "subagent").rglob("*.py"))
    assert not (ROOT / "nora" / "subagent" / "__init__.py").exists()


@pytest.mark.parametrize("path", ("docker-compose.yml", "deploy/telegram-bridge/compose.yaml"))
def test_compose_demands_nothing_of_a_platform_that_is_not_used(path):
    """`:?` refuses every compose command in the project, so none may name a platform's own
    variable (docs/design/platform/README.md «Without an account»)."""
    demanded = re.findall(r"\$\{([A-Z0-9_]+):?\?", (ROOT / path).read_text(encoding="utf-8"))
    assert demanded, "the infrastructure's own secrets are still demanded"
    assert not [name for name in demanded
                if name.startswith(("SIGNAL_", "DISCORD_", "WHATSAPP_", "INSTAGRAM_", "TELEGRAM_"))]


def test_signal_cli_runs_as_the_account_the_deployment_states_in_env():
    """The account is the deployment's own number: it comes from `.env`
    (`SIGNAL_ACCOUNT`), never a literal in git. A committed literal would be
    scrubbed to a pseudonym and signal-cli would come up unregistered.

    The standalone bridge owns the daemon now (`deploy/signal-bridge`), so the
    assertion lands on its service: the same env-fed account, the same
    bind-mounted registration store, the same GPG-verified signal-cli on a
    Java 25 runtime, still uid 1000 so the mounted store stays writable."""
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    service = compose["services"]["signal-bridge"]
    env = {e.split("=", 1)[0]: e.split("=", 1)[1] for e in service["environment"]}
    assert env["SIGNAL_ACCOUNT"] == "${SIGNAL_ACCOUNT:-}"
    assert "./state/signal-cli:/data/signal-cli" in service["volumes"]

    dockerfile = (DEPLOY / "signal-bridge" / "Dockerfile").read_text(encoding="utf-8")
    assert "eclipse-temurin:25-jre-noble" in dockerfile
    assert "gpg --batch --verify" in dockerfile
    assert "USER 1000:1000" in dockerfile




def test_stt_cpu_index_does_not_shadow_general_python_packages():
    import tomllib

    config = tomllib.loads((DEPLOY / 'stt/pyproject.toml').read_text())
    cpu = next(index for index in config['tool']['uv']['index']
               if index['name'] == 'pytorch-cpu')
    assert cpu.get('explicit') is True


def test_audio_controller_reads_the_existing_config_read_only():
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    assert "./config.toml:/app/config.toml:ro" in compose["services"]["voice-sidecar"]["volumes"]


def test_a_profiled_service_is_not_reported_missing_by_the_release_monitor():
    """Discovery includes inactive profiles, so an install that starts none would look unhealthy."""
    import tomllib

    import yaml

    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    resources = tomllib.loads((DEPLOY / "komodo/resources.example.toml").read_text())
    profiled = {name for name, service in services.items() if service.get("profiles")}
    assert profiled <= set(resources["stack"][0]["config"]["ignore_services"])


def test_the_scraper_reaches_the_web_only_through_the_egress_gateway():
    """A model-chosen URL is loaded by these containers, so no network of theirs may
    reach anything but each other and the gateway."""
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    services, networks = compose["services"], compose["networks"]
    scraper = {name for name in services if name.startswith("firecrawl-")}
    # A page scrape needs no queue, so the API role runs without the queue services.
    assert scraper == {f"firecrawl-{part}" for part in ("relay", "api", "playwright", "redis")}
    assert services["firecrawl-api"]["command"] == ["node", "dist/src/main.js", "api"]
    assert networks["firecrawl"]["internal"] is True
    assert networks["firecrawl"]["driver_opts"] == {
        "com.docker.network.bridge.gateway_mode_ipv4": "isolated"
    }
    assert networks["firecrawl-front"]["internal"] is True
    members = {
        network: {n for n, s in services.items() if network in s.get("networks", [])}
        for network in ("firecrawl", "firecrawl-front")
    }
    assert members["firecrawl"] == scraper | {"http-egress"}
    assert members["firecrawl-front"] == {"nora", "firecrawl-relay"}
    for name in scraper:
        service = services[name]
        expected = {"firecrawl"} | ({"firecrawl-front"} if name == "firecrawl-relay" else set())
        assert set(service["networks"]) == expected, name
        assert "ports" not in service and "network_mode" not in service, name
        assert "@sha256:" in service["image"], name
        assert service["profiles"] == ["firecrawl"], name
        assert "no-new-privileges:true" in service["security_opt"], name
        assert service["mem_limit"] and service["pids_limit"], name
    for name in ("firecrawl-api", "firecrawl-playwright"):
        assert "PROXY_SERVER=http://http-egress:4750" in services[name]["environment"], name
    assert "USE_DB_AUTHENTICATION=false" in services["firecrawl-api"]["environment"]
