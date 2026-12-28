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
from scripts.instance import cli, model, queue
from scripts.instance.docker import StepError, docker
from scripts.instance.objects import Objects
from scripts.instance.postgres import (
    NORA_CONNECTIONS,
    PROCESSES,
    Postgres,
    homes_of,
    new_password,
    owner,
    reader,
)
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
    labels = {"com.docker.compose.project": home.project, "com.docker.compose.service": service,
              "com.docker.compose.oneoff": "False"}
    return (DockerContainer(image_for_ci(image)).with_kwargs(labels=labels, **more)
            .with_tmpfs_mount(*data).with_envs(**environment))


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Installation]:
    """The shared servers of an installation, with nothing in them but the first agent's."""
    root = tmp_path_factory.mktemp("host")
    made = Installation(root=root, project=f"apart{secrets.token_hex(4)}", compose=COMPOSE,
                        control=root / "control")
    redis = yaml.safe_load(COMPOSE.read_text())["services"]["redis"]
    # As Compose reads it once `.env` has the line.
    start = re.sub(rf"\$\{{{queue.SWITCH}:\+(.*?;) \}} &&\}}", r"\1 } &&", redis["entrypoint"][-1])
    assert start != redis["entrypoint"][-1]
    servers = [
        _server(made, "db", PG_IMAGE, ("/var/lib/postgresql", "size=1g"), {
            "POSTGRES_USER": "nora", "POSTGRES_DB": "nora", "POSTGRES_PASSWORD": "of-the-server"}),
        _server(made, "redis", redis["image"], ("/run/acl", "size=1m"), REDIS_ENV,
                entrypoint=["sh", "-c", start.replace("$$", "$")]),
        _server(made, "rustfs", RUSTFS_IMAGE, ("/data", "uid=10001,gid=10001"), {
            "RUSTFS_ROOT_USER": "rootuser", "RUSTFS_ROOT_PASSWORD": "rootpass1"}),
    ]
    try:
        for one in servers:
            one.start()
        _until(lambda: Postgres(made).run("SELECT 1", database="nora"))
        assert not Queue(made).shared()
        Queue(made).make_keeper()
        docker("restart", Queue(made).container, step="restart Redis")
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
    Postgres(home).make(agent, passwords)
    return passwords


@pytest.fixture(scope="module")
def pair(home: Installation) -> dict[str, tuple[Agent, dict[str, str]]]:
    Postgres(home).run("""
        CREATE DATABASE kratos; CREATE ROLE kratos LOGIN; CREATE ROLE monitor LOGIN PASSWORD
        'of-monitor'; CREATE ROLE nora_process; CREATE ROLE nora_main LOGIN IN ROLE nora_process;
    """)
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


def test_a_login_works_only_with_its_own_password_and_one_that_is_gone_not_at_all(home, pair):
    """PostgreSQL's image asks nobody on 127.0.0.1 for a password, so any would do there."""
    postgres = Postgres(home)
    assert postgres.takes("monitor", "of-monitor", "nora")
    assert not postgres.takes("monitor", "another", "nora")
    assert not postgres.takes("nobody", "of-nobody", "nora")
    assert not postgres.takes("monitor", "of-monitor", "nora_tim")
    with pytest.raises(StepError):  # a wrong password is no proof that a database is closed
        postgres.opens("monitor", "another", "nora_tim")


def test_the_setup_of_ory_gives_no_agent_the_first_ones_database(home, pair):
    """`ory-provision` runs with every release that has Ory, also while its database is open."""
    postgres = Postgres(home)
    _, passwords = pair["tim"]
    postgres.run("GRANT CONNECT ON DATABASE nora TO PUBLIC")
    postgres.run(_ory_provision())
    postgres.run("REVOKE CONNECT ON DATABASE nora FROM PUBLIC")
    assert not postgres.opens("nora_tim_owner", passwords["nora_tim_owner"], "nora")
    assert postgres.opens("monitor", "of-monitor", "nora")


def test_no_login_of_an_agent_is_more_than_a_login_and_its_databases_take_no_more_than_their_share(
    home, pair,
):
    postgres = Postgres(home)
    assert postgres.run("SELECT rolname FROM pg_roles WHERE starts_with(rolname, 'nora_tim') AND "
                        "(rolsuper OR rolbypassrls OR rolcreatedb OR rolreplication)") == ""
    # As the migrations of a superuser have it (nora/infra/sql/migrations_runner.py).
    assert postgres.run("SELECT has_parameter_privilege('nora_tim_owner', 'deadlock_timeout', "
                        "'SET')").strip() == "t"
    limits = dict(row.split("|") for row in postgres.run(
        "SELECT datname || '|' || datconnlimit FROM pg_database WHERE starts_with(datname, "
        "'nora_tim')").splitlines())
    assert limits["nora_tim"] == str(NORA_CONNECTIONS)
    assert limits["nora_tim_kratos"] == "10"


def _guests(home: Installation) -> set[tuple[str, str]]:
    """Every login where it is not at home, by the server and without the program's own idea."""
    rows = Postgres(home).run("""
        SELECT rolname || '|' || datname FROM pg_roles, pg_database
         WHERE rolcanlogin AND NOT rolsuper AND datallowconn
           AND has_database_privilege(pg_roles.oid, pg_database.oid, 'CONNECT')
    """).split()
    ends = "|".join(("owner", "access", *PROCESSES))
    found = set()
    for login, database in (row.split("|") for row in rows):
        own = re.sub(f"_({ends})$", "", login)
        of_nobody = login == "monitor" and not database.startswith("nora_")
        if database != own and not of_nobody:
            found.add((login, database))
    return found


def _statements(sql: str) -> list[int]:
    """Where a stop can leave something: after each statement, but in a transaction only once."""
    cuts, within = [], False
    for end in re.finditer(r";|\\gexec", sql):
        last = sql[:end.start()].rsplit(";", 1)[-1].strip()
        within = last != "COMMIT" and (within or last == "BEGIN")
        if not within or last == "BEGIN" or "CREATE ROLE" in last:
            cuts.append(end.end())
    return cuts


class _StoppedError(Exception):
    pass


def _stopping(postgres: Postgres, after: int) -> list[str]:
    """Stop `postgres` for good after so many statements, as a kill does. Answers the last."""
    run, left, said = postgres.run, [after], [""]

    def stops(sql: str, **more: Any) -> str:
        cuts = _statements(sql)
        if left[0] <= len(cuts):
            said[0] = sql[:cuts[left[0] - 1]].rstrip(";").rsplit(";", 1)[-1].strip()
            run(sql[:cuts[left[0] - 1]], **more)
            raise _StoppedError
        left[0] -= len(cuts)
        return run(sql, **more)

    postgres.run = stops  # type: ignore[method-assign]
    return said


def _ory_provision() -> str:
    ory = yaml.safe_load(COMPOSE.read_text())["x-nora-ory"]["configs"]["ory-provision"]["content"]
    [grant] = re.findall(r"SELECT format\('GRANT CONNECT ON DATABASE nora TO.*?\\gexec", ory, re.S)
    return str(grant)


def test_wherever_adding_one_stops_no_login_ever_opens_what_is_not_its_own(home, pair):
    """After each stop comes what can come: a restore opens the first agent's database to
    everybody, its deployment provides for Ory, and the same command goes on."""
    postgres, seen = Postgres(home), []
    postgres.close_all()
    assert _guests(home) == set()
    for after in range(1, 200):
        agent = _agent(home, "half", 3)
        passwords = {login: new_password() for login in homes_of(agent.database)}
        stopped = Postgres(home)
        said = _stopping(stopped, after)
        try:
            stopped.make(agent, passwords)
        except _StoppedError:
            seen.append(said[0])
        else:
            pytest.fail("the third database was never made")
        postgres.run("GRANT CONNECT ON DATABASE nora TO PUBLIC")
        postgres.run(_ory_provision())
        postgres.run("REVOKE CONNECT ON DATABASE nora FROM PUBLIC")
        assert _guests(home) == set(), f"Ory's setup after {said[0]}"
        postgres.run("GRANT CONNECT ON DATABASE nora TO PUBLIC")
        postgres.close_all()
        assert _guests(home) == set(), f"closing after {said[0]}"
        agent = home.agent("half")
        if "_owner" in said[0] or 'DATABASE "nora_half"' in said[0]:  # the two it began with
            postgres.make(agent, passwords)
            assert _guests(home) == set(), f"going on after {said[0]}"
            assert postgres.opens("nora_half_owner", passwords["nora_half_owner"], "nora_half")
        postgres.drop(agent)
        assert not postgres.run("SELECT rolname FROM pg_roles WHERE rolname ~ '^nora_half' UNION "
                                "SELECT datname FROM pg_database WHERE datname ~ '^nora_half'")
        if "CREATE DATABASE" in said[0] and "nora_half_keto" in said[0]:
            break  # the third and the fourth are made as the second
    (home.folder("half") / "instance.json").unlink()
    # The two places where the first agent and the new one once got into each other.
    assert any("CREATE DATABASE" in one for one in seen)
    assert any("CREATE ROLE" in one and "_owner" in one for one in seen)


def test_two_names_of_which_one_begins_the_other_are_two_agents_in_either_order(home, pair):
    postgres, agents = Postgres(home), [_agent(home, "ann-lee", 4), _agent(home, "ann", 5)]
    for agent in agents:
        _databases(home, agent)
    assert _guests(home) == set()
    postgres.drop(agents[1])
    assert postgres.sizes(agents[0]).keys() == set(homes_of("nora_ann_lee").values())
    postgres.drop(agents[0])
    for agent in agents:
        (agent.folder / "instance.json").unlink()


def test_a_database_that_somebody_made_and_opened_lets_in_its_own_agent_alone(home, pair):
    postgres = Postgres(home)
    agent = _agent(home, "late", 4)
    agent.will_make("database nora_late")  # noted by an `add` that was stopped
    postgres.run("CREATE DATABASE nora_late; GRANT CONNECT ON DATABASE nora_late TO nora_main, "
                 "nora_process, nora_tim_owner; GRANT CONNECT ON DATABASE nora TO nora_tim_owner")
    assert ("nora_main", "nora_late") in _guests(home)
    with pytest.raises(StepError, match="nora_main opens the database nora_late"):
        postgres.refuse_guests()
    _databases(home, agent)
    assert _guests(home) == set()
    postgres.refuse_guests()
    postgres.drop(agent)
    (agent.folder / "instance.json").unlink()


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
    gone.will_make("database nora_tim_two", "database nora", "login nora", "login nora_main",
                   "login nora_tim_two_owner", "login monitor")
    postgres.drop(gone)
    (gone.folder / "instance.json").unlink()
    left = postgres.run("SELECT datname FROM pg_database UNION ALL SELECT rolname FROM pg_roles")
    assert not re.findall(r"^nora_gone.*", left, re.M)
    assert {"nora_tim_two", "nora", "nora_tim", "nora_tim_two_kratos"} <= set(left.split())
    assert {"nora_main", "nora_tim_two_owner", "monitor"} <= set(left.split())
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


def test_whoever_erases_a_unit_gets_a_login_and_loses_it_while_redis_runs_on(
    home, pair, capsys, monkeypatch,
):
    """It reaches the arrivals of every agent and nothing else, also after an agent was added."""
    shared, agent = Queue(home), pair["tim"][0]
    users = _allow(home, agent)
    since = docker("inspect", "-f", "{{.State.StartedAt}}", shared.container, step="ask")

    def switch(to: str) -> str:
        assert cli.main(["--project", home.project, "instance", "eraser", to]) == 0
        return capsys.readouterr().out.strip()

    def ask(password: str, *said: str) -> str:
        return docker("exec", "-e", "REDISCLI_AUTH", shared.container, "redis-cli", "--user",
                      "nq-eraser", "--no-auth-warning", *said, step="ask as the eraser",
                      env={"REDISCLI_AUTH": password})

    before, password = switch("on"), switch("on")
    assert re.fullmatch(r"[0-9a-f]{64}", password) and before != password
    assert "NOPERM" not in (told := ask(before, "PING")) and "PONG" not in told
    shared.allow(agent, {**users, "producer": "another"}, home.compose.read_text())
    for prefix in ("nq", agent.queue):
        assert ask(password, "XDEL", f"{prefix}:in:signal:one", "0-0").strip().endswith("0")
        assert "NOPERM" in ask(password, "XRANGE", f"{prefix}:dedupe:x", "-", "+")
    assert "NOPERM" in ask(password, "GET", "nq:in:signal:one")

    assert switch("off") == ""
    assert "PONG" not in ask(password, "PING")
    assert shared.opens("nq-inspector", REDIS_ENV["NORA_REDIS_INSPECTOR_PASSWORD"], "nq:probe")
    assert docker("inspect", "-f", "{{.State.StartedAt}}", shared.container, step="ask") == since

    monkeypatch.setattr(Queue, "shared", lambda _: False)
    assert cli.main(["--project", home.project, "instance", "eraser", "on"]) == 1
    assert "NORA_ADDED_AGENTS=1" in capsys.readouterr().err
    assert switch("off") == ""
    _allow(home, agent)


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


def test_users_that_redis_refuses_are_gone_at_once_and_it_starts_again_with_the_rest(home, pair):
    shared, tim, bad = Queue(home), pair["tim"][0], _agent(home, "bad", 3)
    passwords = _allow(home, tim)
    try:
        with pytest.raises(StepError, match="did not take"):
            shared._load(bad.name, "user nq-bad-producer on +nosuchcommand\n")
        docker("restart", shared.container, step="restart Redis")
        _until(shared.shared)
        assert shared.opens(f"{tim.queue}-producer", passwords["producer"], f"{tim.queue}:probe")
        assert "bad" not in docker("exec", shared.container, "ls", "/data/agents", step="look")
    finally:
        (bad.folder / "instance.json").unlink()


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
