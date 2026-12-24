"""Exercise the release overlay, wrapper and a database move on disposable Docker."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import aiohttp
import jwt
import pytest
import yaml

from nora.domain.authentication import App
from nora.infra.ory import HydraClient, KratosProviderClient
from nora.people.app.client_sign_in import is_app
from scripts import komodo_deploy
from scripts.ci_images import image_for_ci
from tests.integration.test_app_sign_in_ory import CHALLENGE, VERIFIER
from tests.unit.test_installed_ory import (
    ISSUER,
    ISSUER_SECRETS,
    ORY_SECRETS,
    ROOT,
    WITH_ISSUER,
    base_sha,
    compose,
    git,
    rendered,
    today_env,
    write_env,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("NORA_TEST_INSTALLED_ORY") != "1",
    reason="requires the explicit released Ory Docker acceptance lane",
)


def docker(*args, input=None, check=True):
    return subprocess.run(  # noqa: S603 -- disposable project's fixture-owned Docker commands
        ["docker", *args], input=input, text=True, capture_output=True,
                          check=check)


class InstalledOry:
    def __init__(self, directory: Path):
        self.directory = directory
        self.project = f"oryrelease{uuid4().hex[:12]}"
        self.runtime = directory / "runtime"
        self.runtime.mkdir()
        self.config = self.runtime / "config.toml"
        self.set_switch(False)
        self.values = today_env(git("show", f"{base_sha()}:docker-compose.yml"), self.runtime)
        self.values.update(ORY_SECRETS | ISSUER_SECRETS | {
            "NORA_ACCESS_READER_DB_PASSWORD": "generated"})
        self.env = write_env(self.runtime / ".env", self.values)
        source = (ROOT / "docker-compose.yml").read_text()
        self.tree = yaml.safe_load(source)
        for service in (
            self.tree["services"]["db"], *self.tree["x-nora-ory"]["services"].values(),
            *self.tree["x-nora-issuer"]["services"].values(),
        ):
            if "image" in service:
                service["image"] = image_for_ci(service["image"])
        release, self.manifest = rendered(
            directory / "release", yaml.safe_dump(self.tree), git("rev-parse", "HEAD"),
        )
        self.db_image = self.tree["services"]["db"]["image"]
        self.probe_image = self.tree["x-nora-ory"]["services"]["kratos"]["image"]
        self.db = f"{self.project}-postgres"
        self.restored = f"{self.project}-restored"
        self.shared = f"{self.project}_nora"
        self.network = f"{self.project}_ory"
        self.keto_read = f"{self.project}_keto-read"
        db_override = self.directory / "db.yaml"
        db_override.write_text(f"services:\n  db:\n    container_name: {self.db}\n"
                               "    ports: !reset []\n")
        self.base = [*compose(release, self.env, self.project), "-f", str(db_override)]
        self.overlay = komodo_deploy.ory_overlay(self.base, directory)
        # Ory cannot publish ports while attached only to an internal network.
        # Setup and migration containers stay on the production network alone.
        self.publish = self.write_overlay("publish", {
            "services": {
                "kratos": {"networks": ["test-publish"], "ports": ["127.0.0.1::4433",
                                                                 "127.0.0.1::4434"]},
                "keto": {"networks": ["test-publish"], "ports": ["127.0.0.1::4466",
                                                               "127.0.0.1::4467"]},
            },
            "networks": {"test-publish": {}},
        })
        self.active = [*self.base, *self.overlay, "-f", self.publish]
        # Stand-ins for the owned cohort run the exact production network merge
        # without downloading Nora's unrelated images or mounting runtime files.
        # The activation services, DB, configs and network are release definitions.
        consumers = {name: {"image": self.probe_image, "entrypoint": ["sleep", "infinity"],
                            "networks": ["nora"]}
                     for name in komodo_deploy.ORY_CONSUMERS}
        standins = self.write_overlay("consumers", {"services": consumers,
                                                   "networks": {"nora": {}}})
        self.consumers = [*compose(Path(standins), self.env, self.project)]

        self.issuer = [*self.base, *komodo_deploy.ory_overlay(
            self.base, directory, komodo_deploy.Issuer(ISSUER, ISSUER)),
                       "-f", self.publish, "-f", self.write_overlay("publish-issuer", {
                           "services": {"hydra": {"networks": ["test-publish"], "ports": [
                               "127.0.0.1::4444", "127.0.0.1::4445"]}}})]

    def set_switch(self, enabled: bool):
        self.config.write_text(f"[identity.managed]\ndeploy_ory = {str(enabled).lower()}\n")

    def write_overlay(self, name: str, overlay: dict) -> str:
        path = self.directory / (name + ".json")
        path.write_text(json.dumps(overlay))
        return str(path)

    def start_base(self):
        docker(*self.base[1:], "up", "-d", "--no-deps", "--wait", "db")
        self.sql("CREATE ROLE existing_reader LOGIN")
        assert self.endpoint(self.db, self.network) is None
        assert self.endpoint(self.db, self.shared) is not None

    def release_transaction(self, monkeypatch, *, enabled: bool):
        original = komodo_deploy.run

        def run(command, *, stage, output=False):
            if stage == "pull":
                # The real wrapper still selects the images. Only omit unrelated
                # owned pins from the disposable registry transactions.
                if enabled:
                    services = [name for name in command if name in {
                        *komodo_deploy.ORY_SERVICES, *komodo_deploy.ISSUER_SERVICES}]
                    return original([*self.active, "pull", *services],
                                    stage=stage, output=output)
                return ""
            if stage in {"config-validation", "credential-validation"}:
                return ""
            if stage == "ory-ready":
                up = command.index("up")
                command = [*command[:up], "-f", self.publish, *command[up:]]
            if stage == "recreate":
                options = ["up", "-d", "--no-deps", "--no-build", "--pull", "never"]
                assert command[command.index("up"):] == [*options, *self.manifest["services"]]
                consumer_prefix = self.consumers
                if enabled:
                    consumer_networks = json.loads(Path(self.overlay[1]).read_text())
                    # Use the production consumer-network entries verbatim.
                    network_override = self.write_overlay("consumer-ory", {
                        "services": {name: consumer_networks["services"][name]
                                     for name in komodo_deploy.ORY_CONSUMERS},
                        "networks": consumer_networks["networks"],
                    })
                    consumer_prefix = [*consumer_prefix, "-f", network_override]
                return original([*consumer_prefix, *options, *komodo_deploy.ORY_CONSUMERS],
                                stage=stage, output=output)
            if stage == "stamp-readback":
                return json.dumps(self.manifest)
            return original(command, stage=stage, output=output)

        self.set_switch(enabled)
        with monkeypatch.context() as patch:
            patch.setattr(komodo_deploy, "run", run)
            komodo_deploy.apply_release(self.base, self.manifest, self.runtime, self.project)

    def sql(self, statement, container=None, user="nora"):
        return docker("exec", container or self.db, "psql", "-XAtw", "-v", "ON_ERROR_STOP=1",
                      "-U", user, "-d", "postgres", "-c", statement).stdout.strip()

    def endpoint(self, container, network):
        data = docker("inspect", "--format", "{{json .NetworkSettings.Networks}}", container)
        return json.loads(data.stdout).get(network)

    def server(self, service):
        return docker(*self.active[1:], "ps", "-q", service).stdout.strip()

    def policy_and_clients(self, prefix):
        # The release binds the write listener to the Ory network alone, so a published port
        # does not reach it. The checks run on the host and need it opened.
        opened = self.write_overlay("write-opened", {
            "services": {"keto": {"environment": {"SERVE_WRITE_HOST": "0.0.0.0"}}}})
        prefix = [*prefix, "-f", opened]
        docker(*prefix[1:], "up", "-d", "--no-deps", "--wait", "--wait-timeout", "90", "keto")

        def url(service, port):
            return "http://" + docker(*prefix[1:], "port", service, port).stdout.strip()

        read, write, admin = url("keto", "4466"), url("keto", "4467"), url("kratos", "4434")
        for args in (
            ["scripts.check_ory_policy", "--read-url", read, "--write-url", write],
            ["scripts.check_ory_clients", "--kratos-url", admin, "--keto-read-url", read,
             "--keto-write-url", write],
        ):
            subprocess.run([sys.executable, "-m", *args], check=True)  # noqa: S603

    def reaches(self, network, service, port, own):
        """Whether a container on `network` alone gets to a port of a service's, by its address."""
        address = self.endpoint(docker(*self.issuer[1:], "ps", "-q", service).stdout.strip(),
                                own)["IPAddress"]
        return docker("run", "--rm", "--network", network, "--entrypoint", "nc",
                      self.probe_image, "-z", "-w", "2", address, port,
                      check=False).returncode == 0

    def clean(self):
        docker(*self.consumers[1:], "rm", "-fs", *komodo_deploy.ORY_CONSUMERS, check=False)
        docker(*self.issuer[1:], "down", "-v", "--remove-orphans", check=False)


@pytest.fixture
def installed(tmp_path, monkeypatch):
    control = tmp_path / "control"
    control.mkdir()
    monkeypatch.setattr(komodo_deploy, "__file__", str(control / "komodo_deploy.py"))
    (control / "verify-deploy.py").write_text(
        "def containers_for_services(*args): return []\n"
        "def verify_services(*args, **kwargs): pass\n"
    )
    stack = InstalledOry(tmp_path)
    try:
        stack.start_base()
        yield stack
    finally:
        stack.clean()


def test_released_ory_activates_and_tears_down_the_existing_db(installed, monkeypatch):
    stack = installed
    # Seed the partial activation state that has membership but lacks the alias.
    docker(*stack.active[1:], "pull", *komodo_deploy.ORY_SERVICES)
    docker(*stack.active[1:], "create", "--no-build", "--pull", "never", "ory-provision")
    docker("network", "connect", stack.network, stack.db)
    assert "db" not in (stack.endpoint(stack.db, stack.network)["Aliases"] or [])
    db_id = docker("inspect", "--format", "{{.Id}}", stack.db).stdout.strip()
    stack.release_transaction(monkeypatch, enabled=True)

    assert "db" in stack.endpoint(stack.db, stack.network)["Aliases"]
    assert docker("inspect", "--format", "{{.Id}}", stack.db).stdout.strip() == db_id
    for service, file, source in (
        ("kratos", "/etc/kratos/identity.schema.json", "kratos/identity.schema.json"),
        ("keto", "/etc/keto/namespaces.ts", "keto/namespaces.ts"),
    ):
        container = stack.server(service)
        assert docker("inspect", "--format", "{{.State.Health.Status}}",
                      container).stdout.strip() == "healthy"
        content = docker("exec", container, "cat", file).stdout.encode()
        assert content == (ROOT / "deploy/ory" / source).read_bytes()

    for service, port in (("kratos", "4434"), ("keto", "4467")):
        address = stack.endpoint(stack.server(service), stack.network)["IPAddress"]
        # Same destination and TCP tool on either side. The shared-network
        # container must not reach the IP even after DNS has been bypassed.
        results = [
            docker("run", "--rm", "--network", network, "--entrypoint", "nc",
                   stack.probe_image, "-z", "-w", "2", address, port, check=False).returncode
            for network in (stack.network, stack.shared)
        ]
        assert results == [0, 1]

    # The bridges' publisher joins `keto-read`: it can ask Keto, and neither write a grant nor
    # reach Kratos, whichever address of theirs it tries.
    def from_the_publisher(service, network, port):
        address = stack.endpoint(stack.server(service), network)["IPAddress"]
        return docker("run", "--rm", "--network", stack.keto_read, "--entrypoint", "nc",
                      stack.probe_image, "-z", "-w", "2", address, port, check=False).returncode

    assert from_the_publisher("keto", stack.keto_read, "4466") == 0
    for service, network, port in (("keto", stack.keto_read, "4467"),
                                   ("keto", stack.network, "4467"),
                                   ("kratos", stack.network, "4434")):
        assert from_the_publisher(service, network, port) == 1, (service, network, port)

    # An ordinary deployment leaves a Keto whose definition did not change running.
    keto = stack.server("keto")
    stack.release_transaction(monkeypatch, enabled=True)
    assert stack.server("keto") == keto

    missing = docker(*stack.active[1:], "run", "--rm", "--no-deps", "-T",
                     "-e", "SECRETS_PAGINATION=", "kratos", check=False)
    assert missing.returncode == 1 and "Kratos requires default, cookie" in missing.stderr
    stack.policy_and_clients(stack.active)

    # Interrupt teardown at the already-detached state. The complete key-off
    # transaction must converge, including the owned consumers, on this retry.
    docker("network", "disconnect", stack.network, stack.db)
    stack.release_transaction(monkeypatch, enabled=False)
    assert docker("ps", "-aq", "--filter", f"label=com.docker.compose.project={stack.project}",
                  "--filter", "label=io.nora.release.ory=true").stdout == ""
    assert docker("network", "inspect", stack.network, check=False).returncode == 1
    for service in komodo_deploy.ORY_CONSUMERS:
        container = docker(*stack.consumers[1:], "ps", "-q", service).stdout.strip()
        assert set(json.loads(docker(
            "inspect", "--format", "{{json .NetworkSettings.Networks}}",
            container).stdout)) == {stack.shared}
    assert docker("inspect", "--format", "{{.Id}}", stack.db).stdout.strip() == db_id
    assert stack.endpoint(stack.db, stack.shared) is not None
    assert stack.sql("SELECT 1") == "1"
    stack.release_transaction(monkeypatch, enabled=False)


def test_the_released_kratos_sends_the_browser_to_discord_with_the_shipped_file(
    installed, monkeypatch,
):
    stack = installed
    (stack.runtime / "compose.d").mkdir()
    shipped = shutil.copy(ROOT / "deploy/ory/sign-in-discord.compose.yaml",
                          stack.runtime / "compose.d")
    stack.active = [*stack.base, "-f", str(shipped), *stack.overlay, "-f", stack.publish]
    stack.release_transaction(monkeypatch, enabled=True)

    async def begin():
        address = docker(*stack.active[1:], "port", "kratos", "4433").stdout.strip()
        async with aiohttp.ClientSession() as http:
            client = KratosProviderClient(http, f"http://{address}", "http://127.0.0.1:9")
            return await client.begin("discord")

    _, flow = asyncio.run(begin())
    assert flow is not None
    asked = parse_qs(urlsplit(flow.url).query)
    assert urlsplit(flow.url).hostname == "discord.com"
    assert (asked["code_challenge_method"], asked["client_id"]) == (["S256"], ["generated"])
    assert asked["redirect_uri"] == [
        "https://portal.example/self-service/methods/oidc/callback"]


def test_the_publishers_role_reads_the_account_bindings_and_nothing_else(installed, monkeypatch):
    stack = installed
    role, readable = "nora_access_reader", (
        "managed_person", "managed_alias", "managed_identity_hold", "managed_account",
        "managed_identifier", "managed_authority_block")

    def tables(*names):
        docker("exec", stack.db, "psql", "-Xqw", "-v", "ON_ERROR_STOP=1", "-U", "nora",
               "-d", "nora", "-c", "".join(f"CREATE TABLE {name} (id int);" for name in names))

    def ask(statement):
        # The publisher reaches Postgres over the network it already shares with it.
        return docker("run", "--rm", "--network", stack.shared, "-e",
                      f"PGPASSWORD={stack.values['NORA_ACCESS_READER_DB_PASSWORD']}",
                      stack.db_image, "psql", "-XAtw", "-h", "db", "-U", role, "-d", "nora",
                      "-c", statement, check=False)

    # A fresh installation is provisioned before Nora has made her tables; the next one grants.
    stack.release_transaction(monkeypatch, enabled=True)
    assert ask("SELECT current_user").stdout.strip() == role
    tables(*readable, "messages")
    assert "permission denied" in ask("SELECT count(*) FROM managed_person").stderr
    stack.release_transaction(monkeypatch, enabled=True)
    for name in readable:
        assert ask(f"SELECT count(*) FROM {name}").stdout.strip() == "0", name  # noqa: S608 -- fixed names
        assert "permission denied" in ask(f"INSERT INTO {name} VALUES (1)").stderr, name  # noqa: S608
    assert "permission denied" in ask("SELECT count(*) FROM messages").stderr
    assert stack.sql("SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles "
                     "WHERE rolname = 'nora_access_reader'") == "f|f|f"


def test_ory_roles_converge_and_the_two_databases_restore_elsewhere(installed, monkeypatch):
    stack = installed
    stack.release_transaction(monkeypatch, enabled=True)
    roles = ("kratos", "keto")
    snapshots = """
        SELECT rolname, rolsuper, rolcreatedb, rolcreaterole,
               rolpassword LIKE 'SCRAM-SHA-256%', md5(rolpassword)
          FROM pg_authid WHERE rolname IN ('kratos', 'keto') ORDER BY rolname;
    """
    before = stack.sql(snapshots)
    assert [row.rsplit("|", 1)[0] for row in before.splitlines()] == [
        "keto|f|f|f|t", "kratos|f|f|f|t"]
    inventory = """
        SELECT datname, pg_get_userbyid(datdba), datacl
          FROM pg_database WHERE datname IN ('nora', 'kratos', 'keto') ORDER BY datname;
    """
    before_inventory = stack.sql(inventory)
    assert [row.split("|")[:2] for row in before_inventory.splitlines()] == [
        ["keto", "keto"], ["kratos", "kratos"], ["nora", "nora"]]
    docker(*stack.active[1:], "run", "--rm", "--no-deps", "-T", "ory-provision")
    assert stack.sql(snapshots) == before
    assert stack.sql(inventory) == before_inventory
    assert stack.sql("SELECT has_database_privilege('existing_reader','nora','CONNECT')") == "t"
    assert docker("exec", stack.db, "psql", "-XAtw", "-U", "existing_reader", "-d", "nora",
                  "-c", "SELECT current_user").stdout.strip() == "existing_reader"

    def connect(role, db, password):
        # This process joins only the internal network. A successful login is
        # the positive control for DNS, transport and each role's credential.
        return docker("run", "--rm", "--network", stack.network, "-e", f"PGPASSWORD={password}",
                      stack.db_image, "psql", "-XAtw", "-h", "db", "-U", role, "-d", db,
                      "-c", "SELECT current_database()", check=False)

    for role, peer in (roles, roles[::-1]):
        password = stack.values[f"ORY_{role.upper()}_DB_PASSWORD"]
        assert connect(role, role, password).stdout.strip() == role
        for db in ("nora", peer):
            denied = connect(role, db, password)
            assert denied.returncode and "permission denied for database" in denied.stderr

    old = stack.values["ORY_KRATOS_DB_PASSWORD"]
    stack.values["ORY_KRATOS_DB_PASSWORD"] = uuid4().hex
    write_env(stack.env, stack.values)
    docker(*stack.active[1:], "run", "--rm", "--no-deps", "-T", "ory-provision")
    assert connect("kratos", "kratos", old).returncode
    assert connect("kratos", "kratos", stack.values["ORY_KRATOS_DB_PASSWORD"]).returncode == 0

    destination = stack.write_overlay("restore-db", {
        "services": {"restore-db": {
            "image": stack.db_image, "networks": ["ory"], "container_name": stack.restored,
            "environment": {"POSTGRES_USER": "restore_owner", "POSTGRES_PASSWORD": "generated",
                            "POSTGRES_DB": "postgres"},
            "healthcheck": {"test": ["CMD", "pg_isready", "-h", "127.0.0.1", "-U",
                                     "restore_owner"], "interval": "1s", "retries": 30},
        }},
    })
    restored_prefix = [*stack.active, "-f", destination]
    try:
        docker(*restored_prefix[1:], "up", "-d", "--wait", "restore-db")
        globals_dump = docker("exec", stack.db, "pg_dumpall", "-U", "nora",
                              "--globals-only").stdout
        restore = ["exec", "-i", stack.restored, "psql", "-Xw", "-v", "ON_ERROR_STOP=1",
                   "-U", "restore_owner", "-d", "postgres"]
        docker(*restore, input=globals_dump)
        for role in roles:
            dump = docker("exec", stack.db, "pg_dump", "-U", "nora", "--create", role).stdout
            docker(*restore, input=dump)
        for role in roles:
            password = stack.values[f"ORY_{role.upper()}_DB_PASSWORD"]
            stack.values[f"ORY_{role.upper()}_DSN"] = (
                f"postgres://{role}:{password}@restore-db:5432/{role}?sslmode=disable")
        write_env(stack.env, stack.values)
        docker(*restored_prefix[1:], "up", "-d", "--no-deps", "--wait",
               "--wait-timeout", "90", *roles)
        connected = stack.sql(
            "SELECT DISTINCT datname FROM pg_stat_activity "
            "WHERE datname IN ('keto', 'kratos') ORDER BY datname",
            container=stack.restored, user="restore_owner")
        assert connected.splitlines() == ["keto", "kratos"]
        stack.policy_and_clients(restored_prefix)
    finally:
        docker(*restored_prefix[1:], "rm", "-fsv", "restore-db", check=False)


async def _enter_an_app(public: str, admin: str) -> dict:
    """An app's whole sign-in at the released issuer, with Nora's own client answering for her."""
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as http:
        issuer, cookies = HydraClient(http, admin), {}

        async def follow(url: str) -> dict[str, str]:
            # The browser asks at the portal's origin over https, which a tunnel in front ends.
            asked = url.replace(ISSUER, public)
            async with http.get(asked, allow_redirects=False, headers={
                    "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}) as resp:
                assert resp.status in (302, 303), await resp.text()
                for name, cookie in resp.cookies.items():
                    assert cookie["secure"] and cookie["httponly"] and cookie["samesite"] == "Lax"
                    cookies[name] = cookie.value
                where = urlsplit(resp.headers["Location"])
            return {"to": where._replace(query="").geturl(),
                    **{name: values[0] for name, values in parse_qs(where.query).items()}}

        asked = {"client_id": "example-game", "response_type": "code", "scope": "openid",
                 "redirect_uri": "https://game.example/enter/back", "state": "generated-state",
                 "nonce": "generated-n", "code_challenge": CHALLENGE,
                 "code_challenge_method": "S256"}

        async def to_consent(asked: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
            login = await follow(f"{ISSUER}/oauth2/auth?{urlencode(asked)}")
            _, onward = await issuer.accept_login(
                challenge=login["login_challenge"], subject="person_alpha")
            return login, await follow(onward)

        login, consent = await to_consent(asked)
        assert (login["to"], consent["to"]) == (
            f"{ISSUER}/sign-in/issuer/login", f"{ISSUER}/sign-in/issuer/consent")
        _, waiting = await issuer.consent_request(challenge=consent["consent_challenge"])
        assert is_app(waiting, App("example-game", "Example Game", "https://game.example/enter",
                                   "https://game.example/enter/back"))
        _, onward = await issuer.accept_app(challenge=consent["consent_challenge"], name="Alpha")
        back = await follow(onward)
        # Without a proof key it gives no code, even where Nora's own check had let that through.
        _, unproven = await to_consent(
            {name: value for name, value in asked.items() if "challenge" not in name})
        _, onward = await issuer.accept_app(challenge=unproven["consent_challenge"], name="Alpha")
        refused = await follow(onward)
        assert (refused["error"], "code" in refused) == ("invalid_request", False)
        lost = await follow(f"{ISSUER}/oauth2/auth?client_id=example-nobody&response_type=code")
        assert lost["to"] == f"{ISSUER}/sign-in/issuer/error"
        async with http.post(f"{public}/oauth2/token", data={
                "grant_type": "authorization_code", "code": back["code"],
                "redirect_uri": "https://game.example/enter/back", "client_id": "example-game",
                "code_verifier": VERIFIER}) as resp:
            got = await resp.json()
        async with http.get(f"{public}/.well-known/openid-configuration") as resp:
            said = await resp.json()
        async with http.get(f"{public}/.well-known/jwks.json") as resp:
            keys = jwt.PyJWKSet.from_dict(await resp.json())
        async with http.post(f"{public}/oauth2/register", json={"client_name": "x"}) as resp:
            assert resp.status == 404  # nobody but the operator registers a client
    assert (said["issuer"], said["token_endpoint"], said["authorization_endpoint"]) == (
        ISSUER, f"{ISSUER}/oauth2/token", f"{ISSUER}/oauth2/auth")
    key = keys[jwt.get_unverified_header(got["id_token"])["kid"]]
    claims: dict = jwt.decode(got["id_token"], key, algorithms=["RS256"],
                              audience="example-game", issuer=ISSUER, leeway=5)
    return claims


def test_the_released_issuer_tells_an_app_who_somebody_is_and_keeps_to_itself(installed):
    """The issuer's part alone, beside the database: no more than three containers at a time."""
    stack, own = installed, f"{installed.project}_ory-issuer"
    docker(*stack.issuer[1:], "pull", *komodo_deploy.ISSUER_SERVICES)
    komodo_deploy.activate_issuer(stack.issuer, stack.project)
    hydra = docker(*stack.issuer[1:], "ps", "-q", "hydra").stdout.strip()
    assert docker("inspect", "--format", "{{.State.Health.Status}}",
                  hydra).stdout.strip() == "healthy"
    # Its admin side is reached on its own network, and not from Nora's ordinary one.
    assert [stack.reaches(network, "hydra", "4445", own) for network in (own, stack.shared)] == [
        True, False]

    # What docs/operations/ory.md has the operator run.
    docker(*stack.issuer[1:], "exec", "-T", "hydra", "hydra", "create", "oauth2-client",
           "--endpoint", "http://127.0.0.1:4445", "--id", "example-game", "--name", "Example Game",
           "--redirect-uri", "https://game.example/enter/back",
           "--grant-type", "authorization_code", "--response-type", "code", "--scope", "openid",
           "--subject-type", "pairwise", "--token-endpoint-auth-method", "none")
    public, admin = ("http://" + docker(*stack.issuer[1:], "port", "hydra", port).stdout.strip()
                     for port in ("4444", "4445"))
    claims = asyncio.run(_enter_an_app(public, admin))
    # The number rests on the salt that the secret gives, not on one a default would.
    assert claims["name"] == "Alpha" and claims["sub"] == hashlib.sha256(
        b"game.example" + b"person_alpha" + ISSUER_SECRETS["ORY_HYDRA_PAIRWISE_SALT"].encode()
    ).hexdigest()

    # A role and a database of its own, which a second run leaves as they are.
    verifier = "SELECT md5(rolpassword) FROM pg_authid WHERE rolname = 'hydra'"
    before = stack.sql(verifier)
    docker(*stack.issuer[1:], "run", "--rm", "--no-deps", "-T", "hydra-provision")
    assert before and stack.sql(verifier) == before
    assert stack.sql("SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles "
                     "WHERE rolname = 'hydra'") == "f|f|f"
    assert stack.sql("SELECT pg_get_userbyid(datdba) FROM pg_database "
                     "WHERE datname = 'hydra'") == "hydra"

    komodo_deploy.teardown_issuer(stack.project)
    assert docker("network", "inspect", own, check=False).returncode == 1
    assert stack.sql("SELECT count(*) FROM pg_database WHERE datname = 'hydra'") == "1"


def test_the_issuer_joins_and_leaves_an_installation_whose_ory_goes_on(installed, monkeypatch):
    stack, own = installed, f"{installed.project}_ory-issuer"
    stack.release_transaction(monkeypatch, enabled=True)
    kratos = stack.server("kratos")
    ory_only, stack.active = stack.active, stack.issuer
    monkeypatch.setattr(stack, "set_switch",
                        lambda enabled: stack.config.write_text(WITH_ISSUER))
    stack.release_transaction(monkeypatch, enabled=True)
    assert stack.server("kratos") == kratos
    # Kratos trusts whoever reaches it, and so does the issuer: neither is on the other's network.
    assert not stack.reaches(own, "kratos", "4434", stack.network)
    assert not stack.reaches(stack.network, "hydra", "4445", own)
    for database in ("nora", "kratos", "keto"):
        assert stack.sql(f"SELECT has_database_privilege('hydra','{database}','CONNECT')") == "f"
    assert stack.sql("SELECT has_database_privilege('kratos','hydra','CONNECT')") == "f"

    monkeypatch.undo()
    stack.active = ory_only
    monkeypatch.setattr(komodo_deploy, "__file__",
                        str(stack.directory / "control" / "komodo_deploy.py"))
    stack.release_transaction(monkeypatch, enabled=True)
    assert docker("network", "inspect", own, check=False).returncode == 1
    assert stack.server("kratos") == kratos
