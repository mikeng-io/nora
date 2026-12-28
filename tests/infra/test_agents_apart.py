"""Two agents beside the first on one PostgreSQL, one Redis and one object store, each server as
`docker-compose.yml` starts it: what one agent holds opens for its own logins and for nobody
else's, and deleting one takes nothing of another
(docs/adr/0053-an-agent-is-an-instance-with-a-database-of-its-own.md)."""

from __future__ import annotations

import re
import secrets
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from testcontainers.core.container import DockerContainer

from scripts.ci_images import image_for_ci
from scripts.instance import model, queue
from scripts.instance.docker import StepError, docker
from scripts.instance.objects import Objects
from scripts.instance.postgres import NORA_CONNECTIONS, Postgres, new_password, owner, reader
from scripts.instance.queue import ROLES, Queue
from scripts.instance.record import Agent, Installation, RefusedError
from tests.conftest import PG_IMAGE, RUSTFS_IMAGE

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"
REDIS_ENV = {f"NORA_REDIS_{role.upper()}_PASSWORD": f"of-the-first-{role}" for role in ROLES}


def _agent(home: Installation, name: str, number: int = 0) -> Agent:
    made = Agent(home=home, name=name, address=f"https://{name}.example", port=1, metrics_port=2,
                 subnet=f"10.213.{number}.0/24")
    made.save()
    return made


def _server(home: Installation, service: str, image: str, data: tuple[str, str],
            environment: dict[str, str], **more: Any) -> DockerContainer:
    labels = {"com.docker.compose.project": home.project, "com.docker.compose.service": service}
    return (DockerContainer(image_for_ci(image)).with_kwargs(labels=labels, **more)
            .with_tmpfs_mount(*data).with_envs(**environment))


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Installation]:
    """The shared servers of an installation, with nothing in them but the first agent's."""
    root = tmp_path_factory.mktemp("host")
    made = Installation(root=root, project=f"apart{secrets.token_hex(4)}", compose=COMPOSE,
                        control=root / "control")
    redis = yaml.safe_load(COMPOSE.read_text())["services"]["redis"]
    queue.write_gather(made)
    [_, _, start] = queue.shared_part(made, redis)["services"]["redis"]["entrypoint"]
    servers = [
        _server(made, "db", PG_IMAGE, ("/var/lib/postgresql", "size=1g"), {
            "POSTGRES_USER": "nora", "POSTGRES_DB": "nora", "POSTGRES_PASSWORD": "of-the-server"}),
        _server(made, "redis", redis["image"], ("/run/acl", "size=1m"), REDIS_ENV,
                entrypoint=["sh", "-c", start.replace("$$", "$")]).with_volume_mapping(
                    str(queue.users_folder(made)), "/agents", "ro"),
        _server(made, "rustfs", RUSTFS_IMAGE, ("/data", "uid=10001,gid=10001"), {
            "RUSTFS_ROOT_USER": "rootuser", "RUSTFS_ROOT_PASSWORD": "rootpass1"}),
    ]
    try:
        for one in servers:
            one.start()
        _until(lambda: Postgres(made).run("SELECT 1", database="nora"))
        _until(lambda: Queue(made).shared() and Queue(made).opens(
            "nq-inspector", REDIS_ENV["NORA_REDIS_INSPECTOR_PASSWORD"], "nq:probe"))
        _until(lambda: Objects(made).there("nora-media") in (True, False))
        yield made
    finally:
        for one in servers:
            one.stop()


def _until(ready: Any) -> None:
    for _ in range(60):
        try:
            if ready():
                time.sleep(0.5)  # PostgreSQL's image answers once before its last start
                return
        except StepError:
            pass
        time.sleep(0.5)
    raise TimeoutError("a server did not start")


# --- PostgreSQL ---


def _databases(home: Installation, agent: Agent) -> dict[str, str]:
    names = [owner(agent), reader(agent), *(f"{agent.database}_{ory}" for ory in
                                            ("kratos", "keto", "hydra"))]
    passwords = {name: new_password() for name in names}
    postgres = Postgres(home)
    postgres.close_all()
    postgres.make(agent, passwords)
    return passwords


@pytest.fixture(scope="module")
def pair(home: Installation) -> dict[str, tuple[Agent, dict[str, str]]]:
    Postgres(home).run("CREATE DATABASE kratos; CREATE ROLE monitor LOGIN PASSWORD 'of-monitor'")
    agents = [_agent(home, "tim", 0), _agent(home, "tim-two", 1)]
    return {agent.name: (agent, _databases(home, agent)) for agent in agents}


def test_an_agents_logins_open_its_own_databases_and_no_other(home, pair):
    postgres = Postgres(home)
    everything = set(postgres.run("SELECT datname FROM pg_database WHERE datallowconn").split())
    assert {"nora", "kratos", "postgres", "template1", "nora_tim", "nora_tim_two"} <= everything
    for agent, passwords in pair.values():
        opened = {(login, database) for login, password in passwords.items()
                  for database in everything if postgres.opens(login, password, database)}
        assert opened == {
            (owner(agent), agent.database), (reader(agent), agent.database),
            *((name, name) for name in passwords if not name.endswith(("_owner", "_access")))}


def test_a_login_that_was_there_before_keeps_what_it_had_and_gets_nothing_of_an_agent(home, pair):
    postgres = Postgres(home)
    assert postgres.opens("monitor", "of-monitor", "nora")
    for agent, _ in pair.values():
        assert not postgres.opens("monitor", "of-monitor", agent.database)


def test_a_restored_database_lets_in_everybody_until_it_is_closed_and_then_no_agent(home, pair):
    postgres = Postgres(home)
    _, passwords = pair["tim"]
    postgres.run("CREATE DATABASE restored")
    assert postgres.opens("nora_tim_owner", passwords["nora_tim_owner"], "restored")
    postgres.close_all()
    assert not postgres.opens("nora_tim_owner", passwords["nora_tim_owner"], "restored")
    assert postgres.opens("monitor", "of-monitor", "restored")


def test_the_setup_of_ory_gives_no_agent_the_first_ones_database(home, pair):
    """`ory-provision` runs with every release that has Ory, also while its database is open."""
    ory = yaml.safe_load(COMPOSE.read_text())["x-nora-ory"]["configs"]["ory-provision"]["content"]
    [grant] = re.findall(r"SELECT format\('GRANT CONNECT ON DATABASE nora TO.*?\\gexec", ory, re.S)
    postgres = Postgres(home)
    _, passwords = pair["tim"]
    postgres.run("GRANT CONNECT ON DATABASE nora TO PUBLIC")
    postgres.run(grant)
    postgres.run("REVOKE CONNECT ON DATABASE nora FROM PUBLIC")
    assert not postgres.opens("nora_tim_owner", passwords["nora_tim_owner"], "nora")
    assert postgres.opens("monitor", "of-monitor", "nora")


def test_no_login_of_an_agent_is_more_than_a_login_and_its_databases_take_no_more_than_their_share(
    home, pair,
):
    postgres = Postgres(home)
    assert postgres.run("SELECT rolname FROM pg_roles WHERE starts_with(rolname, 'nora_tim') AND "
                        "(rolsuper OR rolbypassrls OR rolcreatedb OR rolreplication)") == ""
    limits = dict(row.split("|") for row in postgres.run(
        "SELECT datname || '|' || datconnlimit FROM pg_database WHERE starts_with(datname, "
        "'nora_tim')").splitlines())
    assert limits["nora_tim"] == str(NORA_CONNECTIONS)
    assert limits["nora_tim_kratos"] == "10"


def test_what_is_somebody_elses_by_that_name_stops_the_making(home):
    postgres = Postgres(home)
    postgres.run("CREATE DATABASE nora_mine")
    agent = _agent(home, "mine")
    try:
        with pytest.raises(RefusedError, match="database nora_mine"):
            postgres.make(agent, {})
        assert agent.made == []
        postgres.drop(agent)
        assert postgres.run("SELECT 1 FROM pg_database WHERE datname = 'nora_mine'").strip() == "1"
    finally:
        (agent.folder / "instance.json").unlink()


def test_deleting_one_takes_what_its_record_names_and_carries_its_name(home, pair):
    postgres = Postgres(home)
    gone = _agent(home, "gone", 2)
    _databases(home, gone)
    # A record that names more than was made for it deletes none of that.
    gone.will_make("database nora_tim_two", "database nora", "login nora")
    postgres.drop(gone)
    (gone.folder / "instance.json").unlink()
    left = postgres.run("SELECT datname FROM pg_database UNION ALL SELECT rolname FROM pg_roles")
    assert not re.findall(r"^nora_gone.*", left, re.M)
    assert {"nora_tim_two", "nora", "nora_tim", "nora_tim_two_kratos"} <= set(left.split())
    assert postgres.opens(owner(pair["tim-two"][0]), pair["tim-two"][1]["nora_tim_two_owner"],
                          "nora_tim_two")


# --- Redis ---


def _allow(home: Installation, agent: Agent) -> dict[str, str]:
    passwords = {role: new_password() for role in ROLES}
    start = yaml.safe_load(COMPOSE.read_text())["services"]["redis"]["entrypoint"][-1]
    Queue(home).allow(agent, passwords, start)
    return passwords


def test_an_agents_users_reach_the_keys_of_its_own_queue_and_no_other(home, pair):
    shared = Queue(home)
    users = {"nq": {role: REDIS_ENV[f"NORA_REDIS_{role.upper()}_PASSWORD"] for role in ROLES},
             **{agent.queue: _allow(home, agent) for agent, _ in pair.values()}}
    for mine, passwords in users.items():
        reached = {(role, theirs) for role, password in passwords.items() for theirs in users
                   if shared.opens(f"{mine}-{role}", password, f"{theirs}:probe")}
        assert reached == {("producer", mine), ("inspector", mine)}, mine  # a consumer has no GET


def test_forgetting_one_queue_leaves_every_other_and_shuts_its_users_out(home, pair):
    shared = Queue(home)
    [gone, kept] = [_agent(home, "gone", 2), pair["tim"][0]]
    passwords, _ = _allow(home, gone), _allow(home, kept)

    def put(prefix: str, user: str, password: str) -> None:
        docker("exec", "-e", "REDISCLI_AUTH", shared.container, "redis-cli", "--user", user,
               "--no-auth-warning", "SET", f"{prefix}:src:x", "1", step="write",
               env={"REDISCLI_AUTH": password})

    put("nq", "nq-producer", REDIS_ENV["NORA_REDIS_PRODUCER_PASSWORD"])
    put(gone.queue, f"{gone.queue}-producer", passwords["producer"])
    assert shared.count(gone) == 1
    shared.forget(gone)
    (gone.folder / "instance.json").unlink()
    assert shared.count(gone) == 0
    assert not shared.opens(f"{gone.queue}-producer", passwords["producer"], f"{gone.queue}:src:x")
    said = docker("exec", "-e", "REDISCLI_AUTH", shared.container, "redis-cli", "--user",
                  "nq-producer", "--no-auth-warning", "GET", "nq:src:x", step="read",
                  env={"REDISCLI_AUTH": REDIS_ENV["NORA_REDIS_PRODUCER_PASSWORD"]})
    assert said.strip() == "1"


# --- the object store ---


def test_a_user_of_the_object_store_opens_its_own_bucket_and_no_other(home, pair):
    objects = Objects(home)
    objects.make("nora-media", "nora-media", "of-the-first-1")
    users = {"nora-media": "of-the-first-1"}
    for agent, _ in pair.values():
        users[agent.bucket] = new_password()
        objects.make_for(agent, users[agent.bucket])
    for mine, password in users.items():
        assert {b for b in users if objects.opens(mine, password, b)} == {mine}
        assert objects._ask("PUT", f"/made-by-{mine}", user=(mine, password)) == "403"
        assert objects._ask("GET", "/rustfs/admin/v3/list-users", user=(mine, password)) == "403"


def test_a_bucket_that_was_there_is_not_taken_and_one_agents_goes_alone(home, pair):
    objects = Objects(home)
    objects._done(objects._ask("PUT", "/nora-mine-media"))
    mine, gone = _agent(home, "mine"), _agent(home, "gone", 2)
    try:
        with pytest.raises(RefusedError, match="nora-mine-media"):
            objects.make_for(mine, new_password())
        objects.forget(mine)
        assert objects.there("nora-mine-media")
        objects.make_for(gone, new_password())
        objects.forget(gone)
        assert not objects.there(gone.bucket)
        assert objects.there("nora-mine-media")
    finally:
        for one in (mine, gone):
            (one.folder / "instance.json").unlink()


def test_the_networks_of_one_agent_overlap_no_network_that_is_there(home):
    assert model.free_subnet(["10.213.0.0/24", "10.213.2.0/24"]) not in (
        "10.213.0.0/24", "10.213.2.0/24")
